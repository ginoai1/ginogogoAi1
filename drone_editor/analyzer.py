"""步驟一：空拍機影片技術分析模組（FFprobe + OpenCV）。

不產生任何大型中間檔，僅抽樣分析清晰度、曝光品質與運鏡平穩度，
自動過濾起飛/降落/急轉晃動片段，並產出候選精華片段與輕量縮圖供 AI 評分。
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".mkv"}


@dataclass
class VideoMetadata:
    path: str
    duration: float
    width: int
    height: int
    fps: float
    codec: str
    pix_fmt: str
    color_transfer: str
    detected_profile: str


@dataclass
class ClipCandidate:
    clip_id: str
    source_path: str
    start_sec: float
    end_sec: float
    duration_sec: float
    sharpness_score: float
    exposure_score: float
    smoothness_score: float
    tech_score: float
    avg_luma: float
    detected_profile: str
    crop_x_ratio: float = 0.5
    thumbnail_path: Optional[str] = None
    # 以下欄位由 ai_curator 填入
    ai_score: Optional[float] = None
    shot_type: str = "general"
    ai_note: str = ""
    final_score: float = 0.0
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


def detect_dji_color_profile(pix_fmt: str, color_transfer: str, filename: str = "") -> str:
    """根據編碼資訊推測 DJI Air 3 色彩模式（hlg / dlog_m / normal）。"""
    ct = (color_transfer or "").lower()
    pf = (pix_fmt or "").lower()
    name = filename.lower()

    if "arib-std-b67" in ct or "hlg" in ct or "hlg" in name:
        return "hlg"
    if "dlog" in name or "d-log" in name:
        return "dlog_m"
    # DJI Air 3 的 10-bit 非 HLG 檔案大多為 D-Log M（yuv420p10le / p010le）
    if "10" in pf:
        return "dlog_m"
    return "normal"


def probe_video(video_path: Path) -> VideoMetadata:
    """使用 ffprobe 讀取原始空拍機檔案的解析度、幀率、編碼與色彩格式。"""
    cmd = [
        "ffprobe",
        "-v", "quiet",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        str(video_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    data = json.loads(res.stdout)

    vstream = next(
        (s for s in data.get("streams", []) if s.get("codec_type") == "video"),
        None,
    )
    if vstream is None:
        raise ValueError(f"找不到視訊軌：{video_path}")

    fps_raw = vstream.get("avg_frame_rate") or vstream.get("r_frame_rate") or "30/1"
    num, den = fps_raw.split("/") if "/" in fps_raw else (fps_raw, "1")
    fps = float(num) / float(den) if float(den) else 30.0

    duration = float(
        vstream.get("duration") or data.get("format", {}).get("duration") or 0.0
    )
    pix_fmt = vstream.get("pix_fmt", "yuv420p")
    color_transfer = vstream.get("color_transfer", "")
    detected = detect_dji_color_profile(pix_fmt, color_transfer, video_path.name)

    return VideoMetadata(
        path=str(video_path),
        duration=duration,
        width=int(vstream.get("width", 3840)),
        height=int(vstream.get("height", 2160)),
        fps=round(fps, 3),
        codec=vstream.get("codec_name", "hevc"),
        pix_fmt=pix_fmt,
        color_transfer=color_transfer,
        detected_profile=detected,
    )


def discover_videos(input_path: Path) -> List[Path]:
    """掃描單一檔案或整個資料夾內的空拍機影片（忽略 macOS ._ 隱藏檔）。"""
    if input_path.is_file():
        return [input_path] if input_path.suffix.lower() in VIDEO_EXTENSIONS else []

    files = [
        p for p in sorted(input_path.rglob("*"))
        if p.is_file()
        and not p.name.startswith("._")
        and p.suffix.lower() in VIDEO_EXTENSIONS
    ]
    return files


def _score_exposure(gray_frame) -> Tuple[float, float]:
    """評估單幀曝光品質（0~10）與平均亮度（0~255）。"""
    import numpy as np

    mean_luma = float(np.mean(gray_frame))
    clipped_hi = float(np.mean(gray_frame >= 248))
    clipped_lo = float(np.mean(gray_frame <= 8))

    # 理想平均亮度落在 95 ~ 165（D-Log M 畫面偏灰，落在中間帶屬正常）
    center_penalty = abs(mean_luma - 128.0) / 128.0 * 4.5
    clip_penalty = (clipped_hi + clipped_lo) * 18.0
    score = max(0.0, min(10.0, 10.0 - center_penalty - clip_penalty))
    return score, mean_luma


def analyze_video_segments(
    video_path: Path,
    thumb_dir: Path,
    sample_fps: float = 1.0,
    min_clip_sec: float = 3.0,
    max_clip_sec: float = 7.0,
    trim_head_sec: float = 2.0,
    trim_tail_sec: float = 2.0,
) -> Tuple[VideoMetadata, List[ClipCandidate]]:
    """分析單支空拍機影片，切出高品質候選片段並存下縮圖。"""
    import cv2
    import numpy as np

    meta = probe_video(video_path)
    usable_start = min(trim_head_sec, max(0.0, meta.duration * 0.1))
    usable_end = max(usable_start, meta.duration - trim_tail_sec)
    if usable_end - usable_start < min_clip_sec:
        # 影片太短時不強行掐頭去尾
        usable_start = 0.0
        usable_end = meta.duration
        if usable_end < 1.5:
            return meta, []

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"OpenCV 無法開啟影片：{video_path}")

    step_sec = 1.0 / max(sample_fps, 0.25)
    timestamps: List[float] = []
    sharp_vals: List[float] = []
    exp_vals: List[float] = []
    luma_vals: List[float] = []
    motion_vals: List[float] = []
    focus_x_vals: List[float] = []
    prev_small = None

    t = usable_start
    while t <= usable_end:
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
        ok, frame = cap.read()
        if not ok or frame is None:
            break

        # 縮到 480px 寬做運算，速度極快且不佔記憶體
        h, w = frame.shape[:2]
        scale = 480.0 / max(w, 1)
        small = cv2.resize(frame, (480, max(1, int(h * scale))))
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)

        # 1. 清晰度（Laplacian 變異數）
        lap_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
        sharp_score = min(10.0, lap_var / 60.0)

        # 2. 曝光與平均亮度
        exp_score, mean_luma = _score_exposure(gray)

        # 3. 運鏡流暢度（透過相鄰幀的畫面差異 / 移動量估計）
        if prev_small is not None:
            diff = float(np.mean(cv2.absdiff(gray, prev_small)))
        else:
            diff = 4.0
        prev_small = gray

        # 4. 水平視覺重心（用於 9:16 / 4:5 智慧構圖裁切）
        gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
        mag = np.sqrt(gx * gx + gy * gy)
        col_energy = np.mean(mag, axis=0)
        total_energy = float(np.sum(col_energy))
        if total_energy > 1e-3:
            xs = np.linspace(0.0, 1.0, len(col_energy))
            raw_cx = float(np.sum(col_energy * xs) / total_energy)
            # 向中心溫和阻尼，避免裁切過度貼邊
            focus_x = 0.5 + (raw_cx - 0.5) * 0.7
            focus_x = max(0.15, min(0.85, focus_x))
        else:
            focus_x = 0.5

        timestamps.append(t)
        sharp_vals.append(sharp_score)
        exp_vals.append(exp_score)
        luma_vals.append(mean_luma)
        motion_vals.append(diff)
        focus_x_vals.append(focus_x)
        t += step_sec

    if len(timestamps) < 2:
        cap.release()
        return meta, []

    # 以滑動視窗切出互不重疊的最佳候選片段
    window_sec = min(max_clip_sec, max(min_clip_sec, 5.0))
    window_n = max(2, int(round(window_sec / step_sec)))

    scored_windows = []
    for i in range(0, max(1, len(timestamps) - window_n + 1)):
        j = min(len(timestamps), i + window_n)
        seg_start = timestamps[i]
        seg_end = min(usable_end, timestamps[j - 1] + step_sec)
        dur = seg_end - seg_start
        if dur < min_clip_sec * 0.9:
            continue

        s_sharp = float(np.mean(sharp_vals[i:j]))
        s_exp = float(np.mean(exp_vals[i:j]))
        s_luma = float(np.mean(luma_vals[i:j]))
        s_focus_x = float(np.mean(focus_x_vals[i:j]))

        m_slice = motion_vals[i:j]
        m_mean = float(np.mean(m_slice))
        m_std = float(np.std(m_slice))

        # 空拍運鏡理想狀態：畫面有柔和位移（m_mean 2~14）且抖動低（m_std 小）
        if m_mean < 0.8:
            smooth = 5.5  # 幾乎靜止，稍降分
        elif m_mean > 22.0:
            smooth = max(1.0, 8.0 - (m_mean - 22.0) * 0.25)  # 急轉或高速晃動
        else:
            smooth = max(2.0, min(10.0, 9.5 - m_std * 0.5))

        tech = round(s_sharp * 0.35 + s_exp * 0.30 + smooth * 0.35, 3)
        scored_windows.append((tech, seg_start, seg_end, s_sharp, s_exp, smooth, s_luma, s_focus_x))

    # 貪婪挑選不重疊的高分片段
    scored_windows.sort(key=lambda x: x[0], reverse=True)
    chosen: List[ClipCandidate] = []
    thumb_dir.mkdir(parents=True, exist_ok=True)

    for idx, (tech, s_start, s_end, s_sharp, s_exp, smooth, s_luma, s_focus_x) in enumerate(scored_windows):
        if any(not (s_end <= c.start_sec or s_start >= c.end_sec) for c in chosen):
            continue

        mid_t = (s_start + s_end) / 2.0
        cap.set(cv2.CAP_PROP_POS_MSEC, mid_t * 1000.0)
        ok, frame = cap.read()
        thumb_path = None
        if ok and frame is not None:
            h, w = frame.shape[:2]
            tw = 768
            th = max(1, int(h * (tw / max(w, 1))))
            resized = cv2.resize(frame, (tw, th))
            clip_id = f"{video_path.stem}_s{int(s_start):04d}"
            t_file = thumb_dir / f"{clip_id}.jpg"
            cv2.imwrite(str(t_file), resized, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
            thumb_path = str(t_file)
        else:
            clip_id = f"{video_path.stem}_s{int(s_start):04d}"

        chosen.append(
            ClipCandidate(
                clip_id=clip_id,
                source_path=str(video_path),
                start_sec=round(s_start, 2),
                end_sec=round(s_end, 2),
                duration_sec=round(s_end - s_start, 2),
                sharpness_score=round(s_sharp, 2),
                exposure_score=round(s_exp, 2),
                smoothness_score=round(smooth, 2),
                tech_score=tech,
                avg_luma=round(s_luma, 1),
                detected_profile=meta.detected_profile,
                crop_x_ratio=round(s_focus_x, 3),
                thumbnail_path=thumb_path,
                final_score=tech,
            )
        )

    cap.release()
    chosen.sort(key=lambda c: c.start_sec)
    return meta, chosen
