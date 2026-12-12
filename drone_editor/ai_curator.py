"""步驟二：本機 AI 視覺挑片模組（Apple Silicon MLX-VLM）。

在 Mac Studio M4 (64GB) 上使用本地 Qwen2.5-VL 視覺模型，
為每個候選空拍鏡頭評分（構圖、光線、視覺震撼度）、分類鏡頭角色，
並依「開場大景 → 中段推進/特寫 → 高潮揭露 → 收尾」排好剪輯順序。
若本機未安裝 mlx-vlm（或指定 --no-ai），會自動平滑退回技術分挑片。
"""

from __future__ import annotations

import json
import re
from typing import List, Tuple

from .analyzer import ClipCandidate

CURATOR_PROMPT = """你是一位專業的空拍機電影剪輯師。請評估這張 DJI Air 3 空拍畫面，並**僅回傳 JSON**（不要有多餘文字）：
{
  "score": 1到10的數字（構圖、光線、視覺吸引力綜合評分）,
  "shot_type": "establishing" | "reveal" | "tracking" | "detail" | "discard",
  "note": "15字以內繁體中文簡評（例如：海岸夕陽大景、構圖對稱）"
}
說明：
- establishing：適合開場的大全景
- reveal：適合中後段高潮的拉遠/抬頭揭露鏡頭
- tracking：適合中段流暢推進或跟拍
- detail：適合穿插的局部特寫（如 3x 中長焦鏡頭）
- discard：雜亂、過曝、起飛降落、無主體的廢片
"""

SHOT_ARC_PRIORITY = {
    "establishing": 0,
    "tracking": 1,
    "detail": 2,
    "reveal": 3,
    "general": 1,
}


def _parse_ai_json(raw_text: str) -> Tuple[float, str, str]:
    """從 VLM 回覆中安全解析 JSON。"""
    match = re.search(r"\{.*?\}", raw_text, re.DOTALL)
    if not match:
        return 6.0, "general", "AI 回覆格式異常，採用預設分"
    try:
        obj = json.loads(match.group(0))
        score = float(obj.get("score", 6.0))
        score = max(1.0, min(10.0, score))
        shot_type = str(obj.get("shot_type", "general")).strip().lower()
        if shot_type not in {"establishing", "reveal", "tracking", "detail", "discard"}:
            shot_type = "general"
        note = str(obj.get("note", "")).strip()[:40]
        return score, shot_type, note
    except (ValueError, TypeError, json.JSONDecodeError):
        return 6.0, "general", "JSON 解析失敗，採用預設分"


def curate_with_mlx(
    candidates: List[ClipCandidate],
    model_name: str = "mlx-community/Qwen2.5-VL-7B-Instruct-4bit",
    max_tokens: int = 256,
    enabled: bool = True,
) -> List[ClipCandidate]:
    """呼叫本機 mlx-vlm 對候選片段縮圖進行審美評分。"""
    if not candidates:
        return []

    if not enabled:
        print("[AI 挑片] 已關閉 AI 評分，改以 OpenCV 技術分數排序。")
        for c in candidates:
            c.final_score = c.tech_score
        return candidates

    try:
        from mlx_vlm import generate, load
        from mlx_vlm.prompt_utils import apply_chat_template
        from mlx_vlm.utils import load_config
    except ImportError:
        print(
            "[AI 挑片] 未偵測到 mlx-vlm（僅支援 Apple Silicon Mac），"
            "自動退回純技術分數挑片。Mac 上可執行 `pip install mlx-vlm` 啟用。"
        )
        for c in candidates:
            c.final_score = c.tech_score
        return candidates

    print(f"[AI 挑片] 載入本機視覺模型：{model_name} ...")
    model, processor = load(model_name)
    config = load_config(model_name)

    for idx, clip in enumerate(candidates, start=1):
        if not clip.thumbnail_path:
            clip.final_score = clip.tech_score
            continue

        formatted = apply_chat_template(
            processor, config, CURATOR_PROMPT, num_images=1
        )
        output = generate(
            model,
            processor,
            formatted,
            image=[clip.thumbnail_path],
            max_tokens=max_tokens,
            temp=0.1,
            verbose=False,
        )
        text = output.text if hasattr(output, "text") else str(output)
        ai_score, shot_type, note = _parse_ai_json(text)

        clip.ai_score = round(ai_score, 2)
        clip.shot_type = shot_type
        clip.ai_note = note
        # 結合 AI 審美分（65%）與技術平穩清晰分（35%）
        clip.final_score = round(ai_score * 0.65 + clip.tech_score * 0.35, 3)
        print(
            f"  ({idx}/{len(candidates)}) {clip.clip_id} -> "
            f"AI={clip.ai_score} 技術={clip.tech_score} 類型={clip.shot_type} | {clip.ai_note}"
        )

    return candidates


def select_and_order_clips(
    candidates: List[ClipCandidate],
    target_duration_sec: float = 45.0,
    pacing_mode: str = "cinematic",
) -> List[ClipCandidate]:
    """篩掉 discard 廢片，依剪輯節奏模式挑選與排序精華片段。

    pacing_mode:
      - "hook_short": 短影音爆款模式（前 2.2 秒放全片最高分最震撼鏡頭當 Hook，其餘快節奏 2.2~3.5 秒）
      - "cinematic": 電影氛圍模式（依 開場大景 -> 中段推進/特寫 -> 高潮揭露 排序）
    """
    valid = [c for c in candidates if c.shot_type != "discard"]
    if not valid:
        valid = list(candidates)

    valid.sort(key=lambda c: c.final_score, reverse=True)

    if pacing_mode == "hook_short":
        selected: List[ClipCandidate] = []
        acc_dur = 0.0
        for idx, clip in enumerate(valid):
            if acc_dur >= target_duration_sec and selected:
                break
            # 第一顆鏡頭（全片最高分）裁成緊湊的 2.2 秒黃金鉤子 Hook
            max_seg = 2.2 if idx == 0 else 3.2
            if clip.duration_sec > max_seg:
                # 取該段中段最穩的部分
                trim_pad = (clip.duration_sec - max_seg) / 2.0
                clip.start_sec = round(clip.start_sec + trim_pad, 2)
                clip.end_sec = round(clip.start_sec + max_seg, 2)
                clip.duration_sec = round(max_seg, 2)
            selected.append(clip)
            acc_dur += clip.duration_sec

        # Hook 鎖定在最前面，其餘依敘事弧線順接
        if len(selected) > 2:
            hook = selected[0]
            rest = sorted(
                selected[1:],
                key=lambda c: (
                    SHOT_ARC_PRIORITY.get(c.shot_type, 1),
                    c.source_path,
                    c.start_sec,
                ),
            )
            return [hook, *rest]
        return selected

    selected = []
    acc_dur = 0.0
    for clip in valid:
        if acc_dur >= target_duration_sec and selected:
            break
        selected.append(clip)
        acc_dur += clip.duration_sec

    # 敘事排序：開場大景(establishing) -> 中段推進/特寫 -> 高潮揭露(reveal)
    # 同一類型內依原檔名與時間序排列，避免畫面來回跳躍
    selected.sort(
        key=lambda c: (
            SHOT_ARC_PRIORITY.get(c.shot_type, 1),
            c.source_path,
            c.start_sec,
        )
    )
    return selected
