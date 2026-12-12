"""DJI Air 3 自動剪輯與調色管線的單元測試（無需 FFmpeg / MLX 即可驗證核心邏輯）。"""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

from drone_editor.ai_curator import _parse_ai_json, select_and_order_clips
from drone_editor.analyzer import ClipCandidate, detect_dji_color_profile
from drone_editor.color_grader import build_color_filter_chain
from drone_editor.music_sync import align_clips_to_beats
from drone_editor.renderer import (
    build_render_command,
    build_title_overlay_filters,
    select_video_encoder,
)
from drone_editor.social_copy import generate_social_copy


def _make_clip(
    clip_id: str,
    start: float = 2.0,
    dur: float = 5.0,
    score: float = 8.0,
    shot_type: str = "general",
    avg_luma: float = 128.0,
) -> ClipCandidate:
    return ClipCandidate(
        clip_id=clip_id,
        source_path=f"/tmp/{clip_id}.MP4",
        start_sec=start,
        end_sec=start + dur,
        duration_sec=dur,
        sharpness_score=8.0,
        exposure_score=8.0,
        smoothness_score=8.0,
        tech_score=score,
        avg_luma=avg_luma,
        detected_profile="dlog_m",
        shot_type=shot_type,
        final_score=score,
    )


class TestDroneEditor(unittest.TestCase):
    def test_detect_dji_color_profile(self):
        self.assertEqual(detect_dji_color_profile("yuv420p10le", "arib-std-b67"), "hlg")
        self.assertEqual(detect_dji_color_profile("yuv420p10le", "bt709"), "dlog_m")
        self.assertEqual(detect_dji_color_profile("yuv420p", "bt709"), "normal")

    def test_parse_ai_json(self):
        raw = '結果如下：{"score": 9.2, "shot_type": "establishing", "note": "海岸夕陽構圖極佳"}'
        score, stype, note = _parse_ai_json(raw)
        self.assertAlmostEqual(score, 9.2)
        self.assertEqual(stype, "establishing")
        self.assertIn("海岸夕陽", note)

    def test_select_and_order_clips(self):
        clips = [
            _make_clip("c1", score=9.0, shot_type="reveal"),
            _make_clip("c2", score=9.5, shot_type="discard"),
            _make_clip("c3", score=8.5, shot_type="establishing"),
            _make_clip("c4", score=8.0, shot_type="tracking"),
        ]
        ordered = select_and_order_clips(clips, target_duration_sec=12.0)
        ids = [c.clip_id for c in ordered]
        self.assertNotIn("c2", ids)
        self.assertEqual(ids[0], "c3")  # establishing 排最前
        self.assertEqual(ids[-1], "c1")  # reveal 排最後

    def test_align_clips_to_beats(self):
        clips = [_make_clip("a", start=1.0, dur=5.0), _make_clip("b", start=2.0, dur=5.0)]
        beats = [0.0, 2.0, 4.2, 6.4, 8.6, 10.8]
        aligned = align_clips_to_beats(clips, beats, min_clip_sec=2.5, max_clip_sec=7.0)
        self.assertAlmostEqual(aligned[0].duration_sec, 4.2)
        self.assertAlmostEqual(aligned[1].duration_sec, 4.4)

    def test_color_filter_chain_dlog_fallback(self):
        chain = build_color_filter_chain(
            color_profile="dlog_m",
            style_preset="cinematic",
            dlog_lut_path=None,
            avg_luma=90.0,
            auto_exposure=True,
            sharpen_amount=0.35,
        )
        joined = ",".join(chain)
        self.assertIn("curves=master", joined)
        self.assertIn("colorbalance=", joined)
        self.assertIn("eq=brightness=", joined)
        self.assertIn("unsharp=", joined)

    def test_macos_videotoolbox_encoder(self):
        with patch("drone_editor.renderer.platform.system", return_value="Darwin"):
            enc = select_video_encoder(prefer_hardware=True, ten_bit=True)
            self.assertIn("hevc_videotoolbox", enc)
            self.assertIn("main10", enc)
            self.assertIn("hvc1", enc)

    def test_build_render_command_xfade(self):
        clips = [_make_clip("a", dur=5.0), _make_clip("b", dur=5.0)]
        with patch("drone_editor.renderer.platform.system", return_value="Darwin"):
            cmd = build_render_command(
                clips=clips,
                output_path=Path("/tmp/out.mp4"),
                color_profile="dlog_m",
                style_preset="golden_hour",
                transition="fade",
                transition_sec=0.4,
            )
        joined = " ".join(cmd)
        self.assertIn("xfade=transition=fade", joined)
        self.assertIn("hevc_videotoolbox", joined)
        self.assertIn("/tmp/out.mp4", joined)

    def test_hook_short_pacing_mode(self):
        clips = [
            _make_clip("low", dur=6.0, score=7.0, shot_type="establishing"),
            _make_clip("best", dur=6.0, score=9.8, shot_type="reveal"),
            _make_clip("mid", dur=6.0, score=8.2, shot_type="tracking"),
        ]
        ordered = select_and_order_clips(clips, target_duration_sec=12.0, pacing_mode="hook_short")
        self.assertEqual(ordered[0].clip_id, "best")
        self.assertAlmostEqual(ordered[0].duration_sec, 2.2)
        self.assertLessEqual(ordered[1].duration_sec, 3.2)

    def test_smart_9x16_framing_filter(self):
        chain = build_color_filter_chain(
            color_profile="dlog_m",
            style_preset="cinematic",
            aspect_ratio="9:16",
            crop_x_ratio=0.72,
        )
        joined = ",".join(chain)
        self.assertIn("crop='min(iw,ih*9/16)':'ih':'(iw-min(iw,ih*9/16))*0.720':0", joined)
        self.assertIn("scale=1080:1920:flags=lanczos", joined)

    def test_title_overlay_filters(self):
        filters = build_title_overlay_filters(
            title_text="花蓮・清水斷崖",
            subtitle_text="DJI AIR 3 : 2026",
            aspect_ratio="9:16",
        )
        self.assertEqual(len(filters), 2)
        self.assertIn("花蓮・清水斷崖", filters[0])
        self.assertIn("DJI AIR 3 \\: 2026", filters[1])

    def test_generate_social_copy(self):
        c = _make_clip("a", dur=3.0, score=9.5)
        c.ai_note = "碧藍海岸線與懸崖俯拍"
        copy_pack = generate_social_copy(
            clips=[c],
            title_text="花蓮・清水斷崖",
            subtitle_text="DJI AIR 3",
            style_preset="cinematic",
            aspect_ratio="9:16",
            pacing_mode="hook_short",
        )
        self.assertEqual(len(copy_pack["titles"]), 3)
        self.assertIn("花蓮・清水斷崖", copy_pack["full_post"])
        self.assertIn("#DJIAir3", copy_pack["hashtags"])
        self.assertIn("#Reels", copy_pack["hashtags"])


if __name__ == "__main__":
    unittest.main()
