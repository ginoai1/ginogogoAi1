"""步驟六：短影音貼文文案與 Hashtag 自動生成模組。

根據使用者輸入的地點/片頭標題、調色風格與 AI 挑片簡評，
自動產出可直接複製發佈到 IG Reels / TikTok / YouTube Shorts 的標題、文案與 Hashtag。
"""

from __future__ import annotations

from typing import Dict, List

from .analyzer import ClipCandidate

STYLE_MOOD_MAP = {
    "cinematic": ("電影感冷暖光影", ["#電影感空拍", "#CinematicDrone"]),
    "natural_vivid": ("澄澈通透的真實色彩", ["#自然風景", "#高清空拍"]),
    "golden_hour": ("日落黃金時刻的暖色溫", ["#夕陽空拍", "#GoldenHour"]),
    "none": ("原汁原味的空拍視角", ["#空拍紀錄"]),
}


def generate_social_copy(
    clips: List[ClipCandidate],
    title_text: str = "",
    subtitle_text: str = "",
    style_preset: str = "cinematic",
    aspect_ratio: str = "9:16",
    pacing_mode: str = "hook_short",
) -> Dict[str, object]:
    """產出短影音標題候選、貼文內文與精選 Hashtag。"""
    location = title_text.strip() or "高空視角"
    mood_desc, style_tags = STYLE_MOOD_MAP.get(
        style_preset, ("高空電影感視角", ["#空拍視角"])
    )

    # 擷取 AI 挑片寫出的畫面亮點簡評
    ai_notes = [c.ai_note for c in clips if c.ai_note and "預設分" not in c.ai_note]
    highlights = "、".join(ai_notes[:3]) if ai_notes else "壯闊地景與流暢運鏡"

    total_sec = round(sum(c.duration_sec for c in clips), 1)
    hook_titles = [
        f"飛上高空才知道，{location}原來這麼震撼！",
        f"用 DJI Air 3 帶你 {int(round(total_sec))} 秒飛越{location}",
        f"{location}｜把這片風景收進{mood_desc}裡",
    ]

    pace_line = (
        "前 3 秒直接鎖定最炸的一幕，建議開聲音配著節奏看到最後！"
        if pacing_mode == "hook_short"
        else "放慢呼吸，跟著鏡頭從雲端俯瞰這片寧靜的風景。"
    )

    caption_lines = [
        f"📍 {location}" + (f"｜{subtitle_text.strip()}" if subtitle_text.strip() else ""),
        "",
        f"今天帶 DJI Air 3 起飛，記錄下{highlights}。",
        f"搭配{mood_desc}重新調色，{pace_line}",
        "",
        "你最喜歡哪一秒的畫面？留言告訴我 👇",
    ]
    caption = "\n".join(caption_lines)

    base_tags = [
        "#DJIAir3",
        "#空拍",
        "#空拍機視角",
        "#台灣風景",
        "#旅拍",
        "#短影音",
        "#DronePhotography",
        "#AerialView",
    ]
    if aspect_ratio in ("9:16", "both"):
        base_tags.extend(["#Reels", "#Shorts"])
    if title_text.strip():
        clean_loc = title_text.strip().replace(" ", "").replace("・", "")
        if len(clean_loc) <= 12:
            base_tags.insert(0, f"#{clean_loc}")

    all_tags: List[str] = []
    for tag in [*base_tags, *style_tags]:
        if tag not in all_tags:
            all_tags.append(tag)

    hashtags_str = " ".join(all_tags)
    full_post = f"{caption}\n\n{hashtags_str}"

    return {
        "titles": hook_titles,
        "caption": caption,
        "hashtags": all_tags,
        "hashtags_text": hashtags_str,
        "full_post": full_post,
    }
