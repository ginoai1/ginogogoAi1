"""步驟四：DJI Air 3 專屬調色濾鏡建構模組（FFmpeg Filtergraph）。

支援：
1. 技術還原層：
   - dlog_m：優先套用 DJI Air 3 官方 D-Log M -> Rec.709 .cube LUT；
     若尚未放入官方 LUT，自動使用校準過的曲線與飽和度近似還原並提示。
   - hlg：使用 zscale + tonemap (hable) 將 10-bit HLG 平滑映射至 Rec.709。
   - normal：輕度高光保護與反差優化。
2. 自動曝光微調層：根據每個片段實測平均亮度做安全範圍內的曝光補償。
3. 風格調色層：支援自訂 .cube LUT 或內建電影感風格（cinematic / natural_vivid / golden_hour）。
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional

# 內建風格濾鏡預設（專為空拍機天空/海面/山景調校，避免過度失真）
STYLE_PRESETS = {
    "cinematic": [
        # 電影感冷暖分離：暗部微帶青藍、亮部微帶暖金，適度對比
        "colorbalance=rs=-0.03:gs=0.00:bs=0.05:rm=0.02:gm=0.00:bm=-0.02:rh=0.04:gh=0.01:bh=-0.03",
        "eq=contrast=1.06:saturation=1.08",
    ],
    "natural_vivid": [
        # 自然通透鮮明：適合晴天海岸與山景
        "eq=contrast=1.04:saturation=1.14:gamma=1.02",
        "colorbalance=rs=0.01:gs=0.01:bs=0.02",
    ],
    "golden_hour": [
        # 夕陽暖金氛圍：強化日出日落暖色層次
        "colorbalance=rs=0.05:gs=0.01:bs=-0.04:rm=0.06:gm=0.02:bm=-0.04:rh=0.05:gh=0.02:bh=-0.03",
        "eq=contrast=1.05:saturation=1.10",
    ],
    "none": [],
}


def _escape_ffmpeg_path(path: Path) -> str:
    """跳脫 FFmpeg lut3d 濾鏡路徑中的特殊字元。"""
    s = str(path.resolve())
    return s.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def resolve_lut_path(raw_path: str, base_dir: Path) -> Optional[Path]:
    """解析設定檔中的 LUT 路徑，若存在則回傳 Path。"""
    if not raw_path:
        return None
    p = Path(raw_path)
    if not p.is_absolute():
        p = base_dir / p
    return p if p.is_file() else None


def build_color_filter_chain(
    color_profile: str = "dlog_m",
    style_preset: str = "cinematic",
    dlog_lut_path: Optional[Path] = None,
    creative_lut_path: Optional[Path] = None,
    avg_luma: Optional[float] = None,
    auto_exposure: bool = True,
    sharpen_amount: float = 0.35,
    resolution: str = "source",
    target_fps: int = 0,
    aspect_ratio: str = "16:9",
    crop_x_ratio: float = 0.5,
) -> List[str]:
    """組合單一片段的完整 FFmpeg 視訊調色、智慧畫幅裁切與輸出濾鏡列表。"""
    filters: List[str] = []

    # 1. 智慧畫幅裁切與解析度統一（支援 9:16 短影音豎屏 / 4:5 IG / 16:9 橫屏）
    cx = max(0.0, min(1.0, float(crop_x_ratio)))
    if aspect_ratio == "9:16":
        # 以水平視覺重心 cx 智慧裁切 9:16，輸出 1080x1920（Reels / Shorts / TikTok 原生最佳規格）
        filters.append(
            f"crop='min(iw,ih*9/16)':'ih':'(iw-min(iw,ih*9/16))*{cx:.3f}':0"
        )
        filters.append("scale=1080:1920:flags=lanczos")
    elif aspect_ratio == "4:5":
        filters.append(
            f"crop='min(iw,ih*4/5)':'ih':'(iw-min(iw,ih*4/5))*{cx:.3f}':0"
        )
        filters.append("scale=1080:1350:flags=lanczos")
    elif resolution and resolution != "source" and "x" in resolution:
        w, h = resolution.lower().split("x", 1)
        filters.append(f"scale={w}:{h}:flags=lanczos")

    if target_fps and target_fps > 0:
        filters.append(f"fps={target_fps}")

    # 2. 技術色彩空間還原（DJI Air 3 專用）
    profile = (color_profile or "normal").lower()
    if profile == "dlog_m":
        if dlog_lut_path is not None and dlog_lut_path.is_file():
            filters.append(f"lut3d=file='{_escape_ffmpeg_path(dlog_lut_path)}':interp=tetrahedral")
        else:
            # 尚未放置 DJI 官方 .cube LUT 時的近似 D-Log M -> Rec.709 還原曲線
            filters.append(
                "curves=master='0/0 0.12/0.05 0.30/0.24 0.55/0.56 0.80/0.86 1/1'"
            )
            filters.append("eq=contrast=1.18:saturation=1.32:gamma=0.96")
    elif profile == "hlg":
        filters.append(
            "zscale=t=linear:npl=100,format=gbrpf32le,"
            "zscale=p=bt709,tonemap=tonemap=hable:desat=0,"
            "zscale=t=bt709:m=bt709:r=tv,format=yuv420p10le"
        )
    else:
        # Normal 8-bit：微幅保護高光並增加通透感
        filters.append("curves=master='0/0 0.15/0.13 0.5/0.51 0.85/0.88 1/0.98'")

    # 3. 安全範圍內的自動曝光補償（避免某個鏡頭偏暗或偏亮造成跳色）
    if auto_exposure and avg_luma is not None:
        # 目標中心亮度約 125，限制補償幅度在 [-0.08, +0.08]
        delta = (125.0 - avg_luma) / 255.0 * 0.35
        brightness = max(-0.08, min(0.08, round(delta, 3)))
        if abs(brightness) >= 0.015:
            filters.append(f"eq=brightness={brightness}")

    # 4. 風格調色（優先使用自訂創意 .cube LUT，否則套用內建風格預設）
    if creative_lut_path is not None and creative_lut_path.is_file():
        filters.append(
            f"lut3d=file='{_escape_ffmpeg_path(creative_lut_path)}':interp=tetrahedral"
        )
    else:
        preset_filters = STYLE_PRESETS.get(style_preset, [])
        filters.extend(preset_filters)

    # 5. 輕微電影感銳化（Air 3 在 D-Log M 下預設銳化較低，補一點微反差更立體）
    if sharpen_amount and sharpen_amount > 0:
        amt = min(1.0, max(0.0, round(float(sharpen_amount), 2)))
        filters.append(f"unsharp=5:5:{amt}:5:5:0.0")

    return filters
