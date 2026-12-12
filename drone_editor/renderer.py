"""步驟五：Apple Silicon 硬體加速渲染模組（FFmpeg + hevc_videotoolbox）。

直接從原始 DJI Air 3 檔案裁切精華片段並同步套色，不產生任何大型 ProRes 中間檔，
保護 Mac Studio 1TB SSD；支援交叉淡化（xfade）或音樂卡點硬切、以及前後對比預覽圖。
"""

from __future__ import annotations

import platform
import subprocess
from pathlib import Path
from typing import List, Optional

from .analyzer import ClipCandidate
from .color_grader import build_color_filter_chain


def select_video_encoder(prefer_hardware: bool = True, ten_bit: bool = True) -> List[str]:
    """依作業系統回傳最佳 FFmpeg 視訊編碼參數（macOS 優先使用 VideoToolbox）。"""
    is_macos = platform.system() == "Darwin"
    if prefer_hardware and is_macos:
        if ten_bit:
            return [
                "-c:v", "hevc_videotoolbox",
                "-profile:v", "main10",
                "-pix_fmt", "p010le",
                "-tag:v", "hvc1",
            ]
        return [
            "-c:v", "hevc_videotoolbox",
            "-profile:v", "main",
            "-pix_fmt", "yuv420p",
            "-tag:v", "hvc1",
        ]

    # Linux / Windows 退回軟體 HEVC 編碼
    pix = "yuv420p10le" if ten_bit else "yuv420p"
    return [
        "-c:v", "libx265",
        "-preset", "medium",
        "-pix_fmt", pix,
        "-tag:v", "hvc1",
    ]


MACOS_CJK_FONTS = [
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
]


def _find_cjk_font() -> Optional[str]:
    for font_path in MACOS_CJK_FONTS:
        if Path(font_path).is_file():
            return font_path
    return None


def _escape_drawtext(text: str) -> str:
    """跳脫 FFmpeg drawtext 特殊字元。"""
    return (
        text.replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("'", "\\'")
        .replace("%", "\\%")
    )


def build_title_overlay_filters(
    title_text: str = "",
    subtitle_text: str = "",
    aspect_ratio: str = "16:9",
) -> List[str]:
    """建立片頭極簡電影標題字卡（0.3s 淡入 -> 2.8s 淡出）。"""
    title = (title_text or "").strip()
    subtitle = (subtitle_text or "").strip()
    if not title and not subtitle:
        return []

    font = _find_cjk_font()
    font_opt = f"fontfile='{font}':" if font else ""
    alpha_expr = (
        "if(lt(t,0.3),0,"
        "if(lt(t,0.9),(t-0.3)/0.6,"
        "if(lt(t,2.6),1,"
        "if(lt(t,3.3),(3.3-t)/0.7,0))))"
    )
    is_vertical = aspect_ratio in ("9:16", "4:5")
    title_size = "h/22" if is_vertical else "h/16"
    sub_size = "h/42" if is_vertical else "h/34"
    title_y = "(h-text_h)/2-24" if subtitle else "(h-text_h)/2"

    filters: List[str] = []
    if title:
        filters.append(
            f"drawtext={font_opt}text='{_escape_drawtext(title)}':"
            f"fontcolor=white:fontsize={title_size}:"
            f"x=(w-text_w)/2:y={title_y}:"
            f"shadowcolor=black@0.65:shadowx=2:shadowy=2:"
            f"alpha='{alpha_expr}'"
        )
    if subtitle:
        filters.append(
            f"drawtext={font_opt}text='{_escape_drawtext(subtitle)}':"
            f"fontcolor=white@0.88:fontsize={sub_size}:"
            f"x=(w-text_w)/2:y=(h-text_h)/2+36:"
            f"shadowcolor=black@0.65:shadowx=1:shadowy=1:"
            f"alpha='{alpha_expr}'"
        )
    return filters


def build_render_command(
    clips: List[ClipCandidate],
    output_path: Path,
    color_profile: str = "dlog_m",
    style_preset: str = "cinematic",
    dlog_lut_path: Optional[Path] = None,
    creative_lut_path: Optional[Path] = None,
    music_path: Optional[Path] = None,
    music_volume: float = 0.85,
    music_fade_in: float = 1.5,
    music_fade_out: float = 2.5,
    resolution: str = "source",
    target_fps: int = 0,
    prefer_hardware: bool = True,
    ten_bit: bool = True,
    bitrate_mbps: int = 45,
    transition: str = "fade",
    transition_sec: float = 0.4,
    sharpen_amount: float = 0.35,
    auto_exposure: bool = True,
    aspect_ratio: str = "16:9",
    title_text: str = "",
    subtitle_text: str = "",
) -> List[str]:
    """組合單次 FFmpeg filter_complex 渲染指令（零中間檔）。"""
    if not clips:
        raise ValueError("沒有可渲染的影片片段。")

    cmd: List[str] = ["ffmpeg", "-y"]

    # 1. 每個精華片段使用快速輸入端 -ss / -t 直接從原檔讀取
    for clip in clips:
        cmd.extend([
            "-ss", f"{clip.start_sec:.3f}",
            "-t", f"{clip.duration_sec:.3f}",
            "-i", clip.source_path,
        ])

    has_music = music_path is not None and music_path.is_file()
    music_input_idx = len(clips)
    if has_music:
        cmd.extend(["-i", str(music_path)])

    # 2. 為每段建立調色、智慧畫幅裁切與時間基準濾鏡
    fc_parts: List[str] = []
    for idx, clip in enumerate(clips):
        effective_profile = (
            clip.detected_profile if color_profile == "auto" else color_profile
        )
        chain = build_color_filter_chain(
            color_profile=effective_profile,
            style_preset=style_preset,
            dlog_lut_path=dlog_lut_path,
            creative_lut_path=creative_lut_path,
            avg_luma=clip.avg_luma,
            auto_exposure=auto_exposure,
            sharpen_amount=sharpen_amount,
            resolution=resolution,
            target_fps=target_fps,
            aspect_ratio=aspect_ratio,
            crop_x_ratio=clip.crop_x_ratio,
        )
        chain.append("setpts=PTS-STARTPTS")
        fc_parts.append(f"[{idx}:v]{','.join(chain)}[v{idx}]")

    # 3. 串接方式：單段 / 硬切 concat / 交叉淡化 xfade
    total_duration = sum(c.duration_sec for c in clips)
    if len(clips) == 1:
        final_v = "[v0]"
    elif transition == "fade" and transition_sec > 0:
        cur_label = "v0"
        offset = max(0.1, clips[0].duration_sec - transition_sec)
        for i in range(1, len(clips)):
            next_label = f"xf{i}"
            fc_parts.append(
                f"[{cur_label}][v{i}]xfade=transition=fade:"
                f"duration={transition_sec:.3f}:offset={offset:.3f}[{next_label}]"
            )
            cur_label = next_label
            if i < len(clips) - 1:
                offset += max(0.1, clips[i].duration_sec - transition_sec)
        final_v = f"[{cur_label}]"
        total_duration = max(1.0, total_duration - transition_sec * (len(clips) - 1))
    else:
        concat_inputs = "".join(f"[v{i}]" for i in range(len(clips)))
        fc_parts.append(f"{concat_inputs}concat=n={len(clips)}:v=1:a=0[vout]")
        final_v = "[vout]"

    # 3.5 片頭極簡電影標題字卡（若有填寫主/副標題）
    title_filters = build_title_overlay_filters(
        title_text=title_text,
        subtitle_text=subtitle_text,
        aspect_ratio=aspect_ratio,
    )
    if title_filters:
        fc_parts.append(f"{final_v}{','.join(title_filters)}[vtitle]")
        final_v = "[vtitle]"

    # 4. 音軌處理（空拍機原音多為螺旋槳風切聲，預設靜音並改配背景音樂）
    audio_map: List[str] = []
    if has_music:
        fade_out_start = max(0.0, total_duration - music_fade_out)
        fc_parts.append(
            f"[{music_input_idx}:a]"
            f"atrim=0:{total_duration:.3f},asetpts=PTS-STARTPTS,"
            f"volume={music_volume:.2f},"
            f"afade=t=in:st=0:d={music_fade_in:.2f},"
            f"afade=t=out:st={fade_out_start:.3f}:d={music_fade_out:.2f}[aout]"
        )
        audio_map = ["-map", "[aout]", "-c:a", "aac", "-b:a", "256k"]

    cmd.extend(["-filter_complex", ";".join(fc_parts)])
    cmd.extend(["-map", final_v])
    cmd.extend(audio_map)

    # 5. 硬體編碼與碼率參數
    cmd.extend(select_video_encoder(prefer_hardware=prefer_hardware, ten_bit=ten_bit))
    cmd.extend([
        "-b:v", f"{bitrate_mbps}M",
        "-movflags", "+faststart",
        str(output_path),
    ])
    return cmd


def render_split_preview(
    clip: ClipCandidate,
    output_image: Path,
    color_profile: str = "dlog_m",
    style_preset: str = "cinematic",
    dlog_lut_path: Optional[Path] = None,
    creative_lut_path: Optional[Path] = None,
    sharpen_amount: float = 0.35,
    auto_exposure: bool = True,
) -> Path:
    """輸出單張「左原片 / 右調色後」的對比預覽圖，方便渲染整支片前快速確認色調。"""
    mid_t = (clip.start_sec + clip.end_sec) / 2.0
    effective_profile = (
        clip.detected_profile if color_profile == "auto" else color_profile
    )
    chain = build_color_filter_chain(
        color_profile=effective_profile,
        style_preset=style_preset,
        dlog_lut_path=dlog_lut_path,
        creative_lut_path=creative_lut_path,
        avg_luma=clip.avg_luma,
        auto_exposure=auto_exposure,
        sharpen_amount=sharpen_amount,
    )
    # 將畫面拆成左右兩半：左半保留原片、右半套用調色濾鏡
    fc = (
        f"[0:v]scale=1920:-1,split=2[orig][for_grade];"
        f"[orig]crop=iw/2:ih:0:0[left];"
        f"[for_grade]{','.join(chain)},crop=iw/2:ih:iw/2:0[right];"
        f"[left][right]hstack=inputs=2[out]"
    )
    cmd = [
        "ffmpeg", "-y",
        "-ss", f"{mid_t:.3f}",
        "-i", clip.source_path,
        "-filter_complex", fc,
        "-map", "[out]",
        "-frames:v", "1",
        "-q:v", "2",
        str(output_image),
    ]
    subprocess.run(cmd, check=True)
    return output_image


def execute_render(cmd: List[str]) -> None:
    """執行 FFmpeg 渲染命令。"""
    print("[渲染] 開始硬體加速輸出...")
    subprocess.run(cmd, check=True)
    print("[渲染] 完成！")
