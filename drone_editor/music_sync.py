"""步驟三：音樂節拍卡點模組（librosa）。

分析背景音樂的鼓點時間戳（Beat timestamps），將每個空拍精華片段的長度
微調對齊到音樂小節 / 拍點上，讓畫面切換更有電影節奏感。
"""

from __future__ import annotations

from pathlib import Path
from typing import List

from .analyzer import ClipCandidate


def detect_beats(music_path: Path) -> List[float]:
    """回傳背景音樂的拍點時間列表（秒）。若未安裝 librosa 則回傳空列表。"""
    try:
        import librosa
    except ImportError:
        print("[音樂卡點] 未安裝 librosa，略過自動對拍（仍會混入背景音樂）。")
        return []

    y, sr = librosa.load(str(music_path), sr=22050, mono=True)
    tempo, beat_frames = librosa.beat.beat_track(y=y, sr=sr)
    beat_times = librosa.frames_to_time(beat_frames, sr=sr)
    bpm = float(tempo[0]) if hasattr(tempo, "__len__") else float(tempo)
    print(f"[音樂卡點] 偵測到音樂節奏約 {bpm:.1f} BPM，共 {len(beat_times)} 個拍點。")
    return [round(float(t), 3) for t in beat_times]


def align_clips_to_beats(
    clips: List[ClipCandidate],
    beat_times: List[float],
    min_clip_sec: float = 2.5,
    max_clip_sec: float = 7.5,
) -> List[ClipCandidate]:
    """依照拍點微調每段精華的結尾時間，讓轉場精準落在節拍上。"""
    if not clips or len(beat_times) < 2:
        return clips

    cursor = 0.0
    aligned: List[ClipCandidate] = []

    for clip in clips:
        desired_end_on_timeline = cursor + clip.duration_sec
        # 找出距離理想切點最近、且符合 min/max 長度的拍點
        valid_beats = [
            b for b in beat_times
            if (cursor + min_clip_sec) <= b <= (cursor + max_clip_sec)
        ]
        if valid_beats:
            best_beat = min(valid_beats, key=lambda b: abs(b - desired_end_on_timeline))
            new_dur = round(best_beat - cursor, 3)
            # 確保不超過原素材可用長度（最多微調縮短，避免超界）
            if new_dur <= clip.duration_sec:
                clip.end_sec = round(clip.start_sec + new_dur, 3)
                clip.duration_sec = new_dur
                cursor = best_beat
            else:
                cursor += clip.duration_sec
        else:
            cursor += clip.duration_sec

        aligned.append(clip)

    return aligned
