#!/usr/bin/env python3
"""DJI Air 3 全自動剪輯與重新調色主程式（路線 A：FFmpeg + OpenCV + MLX-VLM）。

使用範例：
  # 1. 標準一鍵出片（D-Log M + 電影感調色 + AI 挑片）
  python3 -m drone_editor.pipeline \\
    --input ~/Movies/Air3_Raw \\
    --output ~/Movies/Air3_Final.mp4

  # 2. 加入背景音樂自動卡點 + 匯出前後調色對比圖
  python3 -m drone_editor.pipeline \\
    --input ~/Movies/Air3_Raw \\
    --output ~/Movies/Air3_Final.mp4 \\
    --music ~/Music/bgm.mp3 \\
    --preview-lut

  # 3. 僅分析挑片（產出 edit_plan.json，不渲染）
  python3 -m drone_editor.pipeline \\
    --input ~/Movies/Air3_Raw \\
    --output ~/Movies/Air3_Final.mp4 \\
    --dry-run
"""

from __future__ import annotations

import argparse
import json
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List

import yaml

from .ai_curator import curate_with_mlx, select_and_order_clips
from .analyzer import ClipCandidate, analyze_video_segments, discover_videos
from .color_grader import resolve_lut_path
from .music_sync import align_clips_to_beats, detect_beats
from .renderer import build_render_command, execute_render, render_split_preview
from .social_copy import generate_social_copy

PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG = PACKAGE_DIR / "config.yaml"


def load_config(config_path: Path) -> Dict[str, Any]:
    with open(config_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def parse_args(argv: List[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="DJI Air 3 全自動挑片剪輯與重新調色工具（Mac Studio M4 最佳化）"
    )
    parser.add_argument("--input", "-i", required=True, help="原始影片檔或資料夾路徑")
    parser.add_argument("--output", "-o", required=True, help="成片輸出路徑（.mp4）")
    parser.add_argument("--config", "-c", default=str(DEFAULT_CONFIG), help="YAML 設定檔路徑")
    parser.add_argument(
        "--profile",
        choices=["auto", "dlog_m", "hlg", "normal"],
        default=None,
        help="覆蓋色彩模式（預設讀 config.yaml）",
    )
    parser.add_argument(
        "--style",
        choices=["cinematic", "natural_vivid", "golden_hour", "none"],
        default=None,
        help="覆蓋調色風格（預設讀 config.yaml）",
    )
    parser.add_argument(
        "--aspect",
        choices=["9:16", "16:9", "4:5", "both"],
        default=None,
        help="輸出畫幅比例（9:16 豎屏 / 16:9 橫屏 / 4:5 IG / both 同時輸出 16:9 與 9:16）",
    )
    parser.add_argument(
        "--pacing",
        choices=["hook_short", "cinematic"],
        default=None,
        help="剪輯節奏（hook_short 黃金 3 秒快節奏 / cinematic 電影氛圍）",
    )
    parser.add_argument("--title", default="", help="選配：片頭電影主標題（例如：花蓮・清水斷崖）")
    parser.add_argument("--subtitle", default="", help="選配：片頭副標題（例如：DJI AIR 3 · 2026）")
    parser.add_argument("--music", "-m", default=None, help="選配：背景音樂檔案（.mp3 / .wav）")
    parser.add_argument("--target-duration", type=float, default=None, help="成片目標總秒數")
    parser.add_argument("--no-ai", action="store_true", help="停用 MLX-VLM，僅用 OpenCV 技術分挑片")
    parser.add_argument("--dry-run", action="store_true", help="僅產出剪輯計畫 JSON，不執行最終渲染")
    parser.add_argument("--preview-lut", action="store_true", help="額外輸出一張調色前後對比預覽圖")
    return parser.parse_args(argv)


def main(argv: List[str] | None = None) -> int:
    args = parse_args(argv)
    cfg = load_config(Path(args.config))

    input_path = Path(args.input).expanduser().resolve()
    output_path = Path(args.output).expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    color_profile = args.profile or cfg.get("color_profile", "dlog_m")
    style_preset = args.style or cfg.get("style_preset", "cinematic")

    analysis_cfg = cfg.get("analysis", {})
    ai_cfg = cfg.get("ai_curator", {})
    music_cfg = cfg.get("music", {})
    render_cfg = cfg.get("render", {})
    luts_cfg = cfg.get("luts", {})

    aspect_ratio = args.aspect or str(render_cfg.get("aspect_ratio", "16:9"))
    pacing_mode = args.pacing or str(render_cfg.get("pacing_mode", "cinematic"))
    target_dur = args.target_duration or float(analysis_cfg.get("target_duration_sec", 45))

    # 檢查 LUT 檔案
    dlog_lut = resolve_lut_path(luts_cfg.get("dlog_m_to_rec709", ""), PACKAGE_DIR)
    creative_lut = resolve_lut_path(luts_cfg.get("creative_lut", ""), PACKAGE_DIR)
    if color_profile == "dlog_m" and dlog_lut is None:
        print(
            "[提示] 尚未偵測到 DJI 官方 D-Log M LUT（drone_editor/luts/DJI_Air3_DLogM_to_Rec709.cube），\n"
            "       將自動改用內建近似還原曲線。建議至 DJI 官網下載官方 .cube 檔可獲得最準確色彩。"
        )

    videos = discover_videos(input_path)
    if not videos:
        print(f"[錯誤] 在 {input_path} 找不到任何影片檔案。")
        return 1

    print(
        f"[掃描] 找到 {len(videos)} 支空拍機影片 | 畫幅={aspect_ratio} | 節奏={pacing_mode}，開始技術分析..."
    )

    tmp_dir = Path(tempfile.mkdtemp(prefix="air3_thumbs_"))
    try:
        all_candidates: List[ClipCandidate] = []
        for vp in videos:
            print(f"  分析：{vp.name}")
            meta, clips = analyze_video_segments(
                vp,
                thumb_dir=tmp_dir,
                sample_fps=float(analysis_cfg.get("sample_fps", 1.0)),
                min_clip_sec=float(analysis_cfg.get("min_clip_sec", 3.0)),
                max_clip_sec=float(analysis_cfg.get("max_clip_sec", 7.0)),
                trim_head_sec=float(analysis_cfg.get("trim_head_sec", 2.0)),
                trim_tail_sec=float(analysis_cfg.get("trim_tail_sec", 2.0)),
            )
            print(
                f"    -> {meta.width}x{meta.height} @ {meta.fps}fps | "
                f"偵測格式={meta.detected_profile} | 切出 {len(clips)} 段候選"
            )
            all_candidates.extend(clips)

        if not all_candidates:
            print("[錯誤] 沒有分析出任何可用片段。")
            return 1

        # 取技術分前 N 段送 AI 視覺評分
        max_cand = int(analysis_cfg.get("max_candidates", 24))
        all_candidates.sort(key=lambda c: c.tech_score, reverse=True)
        top_candidates = all_candidates[:max_cand]

        ai_enabled = bool(ai_cfg.get("enabled", True)) and not args.no_ai
        curated = curate_with_mlx(
            top_candidates,
            model_name=ai_cfg.get("model", "mlx-community/Qwen2.5-VL-7B-Instruct-4bit"),
            max_tokens=int(ai_cfg.get("max_tokens", 256)),
            enabled=ai_enabled,
        )

        selected = select_and_order_clips(
            curated,
            target_duration_sec=target_dur,
            pacing_mode=pacing_mode,
        )

        # 音樂卡點對齊
        music_path = Path(args.music).expanduser().resolve() if args.music else None
        transition_mode = render_cfg.get("transition", "fade")
        if pacing_mode == "hook_short":
            # 短影音爆款模式預設俐落硬切，節奏感最強
            transition_mode = "none"
        if music_path and music_path.is_file() and music_cfg.get("beat_sync", True):
            beats = detect_beats(music_path)
            if beats:
                selected = align_clips_to_beats(
                    selected,
                    beats,
                    min_clip_sec=2.0 if pacing_mode == "hook_short" else float(analysis_cfg.get("min_clip_sec", 3.0)),
                    max_clip_sec=3.6 if pacing_mode == "hook_short" else float(analysis_cfg.get("max_clip_sec", 7.0)),
                )
                transition_mode = "none"

        # 輸出剪輯計畫 JSON 與 AI 社群貼文文案 JSON
        plan_path = output_path.with_suffix(".plan.json")
        social_path = output_path.with_suffix(".social.json")
        social_copy = generate_social_copy(
            clips=selected,
            title_text=args.title,
            subtitle_text=args.subtitle,
            style_preset=style_preset,
            aspect_ratio=aspect_ratio,
            pacing_mode=pacing_mode,
        )
        with open(social_path, "w", encoding="utf-8") as sf:
            json.dump(social_copy, sf, ensure_ascii=False, indent=2)
        print(f"[文案] 已自動生成短影音標題、貼文與 Hashtag：{social_path}")

        plan_data = {
            "color_profile": color_profile,
            "style_preset": style_preset,
            "aspect_ratio": aspect_ratio,
            "pacing_mode": pacing_mode,
            "title": args.title,
            "subtitle": args.subtitle,
            "dlog_lut": str(dlog_lut) if dlog_lut else None,
            "creative_lut": str(creative_lut) if creative_lut else None,
            "music": str(music_path) if music_path else None,
            "total_clips": len(selected),
            "estimated_duration_sec": round(sum(c.duration_sec for c in selected), 2),
            "clips": [c.to_dict() for c in selected],
        }
        with open(plan_path, "w", encoding="utf-8") as f:
            json.dump(plan_data, f, ensure_ascii=False, indent=2)
        print(
            f"[計畫] 已挑選 {len(selected)} 段精華（約 {plan_data['estimated_duration_sec']} 秒），"
            f"剪輯表已存至：{plan_path}"
        )

        # 選配：輸出調色前後對比圖
        if args.preview_lut and selected:
            preview_img = output_path.with_name(f"{output_path.stem}_color_preview.jpg")
            render_split_preview(
                selected[0],
                output_image=preview_img,
                color_profile=color_profile,
                style_preset=style_preset,
                dlog_lut_path=dlog_lut,
                creative_lut_path=creative_lut,
                sharpen_amount=float(render_cfg.get("sharpen_amount", 0.35)),
                auto_exposure=bool(render_cfg.get("auto_exposure_balance", True)),
            )
            print(f"[預覽] 調色前後對比圖已存至：{preview_img}")

        # 決定要輸出的畫幅清單（both 會同時輸出 16:9 主檔與 _9x16.mp4 豎屏版）
        render_targets = (
            [
                ("16:9", output_path),
                ("9:16", output_path.with_name(f"{output_path.stem}_9x16.mp4")),
            ]
            if aspect_ratio == "both"
            else [(aspect_ratio, output_path)]
        )

        for target_ar, target_out in render_targets:
            cmd = build_render_command(
                clips=selected,
                output_path=target_out,
                color_profile=color_profile,
                style_preset=style_preset,
                dlog_lut_path=dlog_lut,
                creative_lut_path=creative_lut,
                music_path=music_path,
                music_volume=float(music_cfg.get("volume", 0.85)),
                music_fade_in=float(music_cfg.get("fade_in_sec", 1.5)),
                music_fade_out=float(music_cfg.get("fade_out_sec", 2.5)),
                resolution=str(render_cfg.get("resolution", "source")),
                target_fps=int(render_cfg.get("fps", 0)),
                prefer_hardware=bool(render_cfg.get("prefer_hardware_encoder", True)),
                ten_bit=bool(render_cfg.get("ten_bit", True)),
                bitrate_mbps=int(render_cfg.get("bitrate_mbps", 45)),
                transition=transition_mode,
                transition_sec=float(render_cfg.get("transition_sec", 0.4)),
                sharpen_amount=float(render_cfg.get("sharpen_amount", 0.35)),
                auto_exposure=bool(render_cfg.get("auto_exposure_balance", True)),
                aspect_ratio=target_ar,
                title_text=args.title,
                subtitle_text=args.subtitle,
            )

            if args.dry_run:
                print(
                    f"[Dry-Run] ({target_ar}) 僅輸出計畫檔，略過渲染。預計 FFmpeg 指令長度：",
                    len(cmd),
                    "個參數。",
                )
                continue

            print(f"[渲染] 開始輸出 {target_ar} 版本 -> {target_out.name}")
            execute_render(cmd)

        if not args.dry_run:
            print(f"[完成] 成片已輸出至：{output_path}")
        return 0
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
