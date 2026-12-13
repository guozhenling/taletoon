from __future__ import annotations

from io import BytesIO
from pathlib import Path
import wave

from taletoon.db.models import PicturebookProject
from taletoon.picturebook.fairy_tale_intro_package import (
    ChannelIntroPackage,
    append_channel_outro,
    build_channel_intro_text,
    build_channel_outro_text,
    channel_intro_matches_voice,
    english_story_title,
    persist_channel_intro_audio,
    persist_channel_outro_audio,
    prefix_timeline_with_channel_intro,
    trim_long_silence,
)
from taletoon.picturebook.schemas import AudioBytesResult


def test_channel_intro_text_uses_story_context_and_language_brand() -> None:
    assert build_channel_intro_text("小红帽", story_summary="一个小女孩带着篮子去看望生病的外婆。") == (
        "欢迎回到小狮子英语！\n今天要讲的故事是：《小红帽》。\n一个小女孩带着篮子去看望生病的外婆。"
    )


def test_english_channel_intro_uses_little_lion_bedtime_and_story_context() -> None:
    assert build_channel_intro_text(
        "Little Red Riding Hood",
        story_summary="A girl carries a basket through the forest to visit her grandmother.",
        language="en",
    ) == (
        "Welcome back to Little Lion Bedtime!\n"
        "Today's story is Little Red Riding Hood.\n"
        "A girl carries a basket through the forest to visit her grandmother."
    )


def test_generated_hook_and_title_replace_the_stock_opening() -> None:
    intro = {
        "title_en": "Ali Cogia and the Jar of Olives",
        "hook_en": "In Baghdad, a merchant trusts his friend with a jar of olives hiding a thousand gold coins.",
        "hook_zh": "巴格达的商人阿里，把藏着一千枚金币的橄榄罐托付给了朋友。",
    }
    en = build_channel_intro_text("商人阿里·科吉亚", story_summary="Ali Cogia dreams.", language="en", intro=intro)
    zh = build_channel_intro_text("商人阿里·科吉亚", story_summary="Ali Cogia dreams.", language="zh", intro=intro)
    assert en.splitlines() == [
        "Welcome back to Little Lion Bedtime!",
        "Today's story is Ali Cogia and the Jar of Olives.",
        intro["hook_en"],
    ]
    assert zh.splitlines()[-1] == intro["hook_zh"]
    for text in (en, zh):
        assert "faraway" not in text and "遥远的国度" not in text


def test_without_a_hook_no_story_gets_the_stock_long_ago_line() -> None:
    zh = build_channel_intro_text("商人阿里·科吉亚", story_summary="Ali Cogia, a merchant in Baghdad, dreams.")
    assert zh.splitlines()[-1] == "我们一起来听听，接下来会发生什么吧！"
    assert "很久以前" not in zh
    assert build_channel_intro_text("Ali", language="en").splitlines()[-1] == "Let's find out what happens!"


def test_odyssey_channel_intro_uses_chapter_fact_instead_of_generic_story_copy() -> None:
    intro = build_channel_intro_text("奥德赛", chapter_key="odyssey-04")

    assert "第04章" in intro
    assert "独眼巨人" in intro
    assert "generic castle" not in intro


def test_odyssey_channel_intro_uses_selected_chapter_beat_when_available() -> None:
    intro = build_channel_intro_text(
        "奥德赛",
        chapter_key="odyssey-04",
        chapter_beats=[{"chapter_key": "odyssey-04", "order": 1, "summary": "独眼巨人在洞穴里挡住船队。"}],
    )

    assert "独眼巨人在洞穴里挡住船队" in intro


def test_legacy_chinese_story_title_gets_canonical_english_title() -> None:
    assert english_story_title("皇帝的新装") == "The Emperor's New Clothes"
    assert "Today's story is The Emperor's New Clothes." in build_channel_intro_text("皇帝的新装", language="en")


def test_prefix_timeline_inserts_chinese_intro_and_shifts_body_by_measured_duration() -> None:
    package = ChannelIntroPackage(
        asset_id="intro-audio",
        audio_path="intro.wav",
        duration_ms=8640,
        landscape_transition_path="intro.mp4",
        music_asset_id=None,
        subtitle_zh=build_channel_intro_text("皇帝的新装"),
    )
    timeline = prefix_timeline_with_channel_intro(
        [
            {
                "segment_id": "body-1",
                "start_ms": 0,
                "end_ms": 1200,
                "subtitle_en": "The emperor smiled.",
                "subtitle_zh": "皇帝笑了。",
            }
        ],
        package,
    )

    assert timeline[0]["kind"] == "intro"
    assert timeline[0]["start_ms"] == 0
    assert timeline[0]["end_ms"] == 8640
    assert "欢迎回到小狮子英语！" in str(timeline[0]["subtitle_zh"])
    assert timeline[1]["start_ms"] == 8640
    assert timeline[1]["end_ms"] == 9840


def test_intro_package_accepts_complete_narration_longer_than_nine_seconds() -> None:
    package = ChannelIntroPackage(
        asset_id="intro-audio",
        audio_path="intro.wav",
        duration_ms=12_400,
        landscape_transition_path="intro.mp4",
        music_asset_id=None,
    )
    assert package.duration_ms == 12_400


def test_intro_audio_removes_only_abnormally_long_internal_silence() -> None:
    stream = BytesIO()
    with wave.open(stream, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(24_000)
        tone = b"\x10\x10" * 24_000
        wav.writeframes(tone)
        wav.writeframes(b"\x00\x00" * 48_000)
        wav.writeframes(tone)
    source = AudioBytesResult(audio_bytes=stream.getvalue(), duration_ms=5_000, mime_type="audio/wav", extension=".wav")

    trimmed = trim_long_silence(source)

    assert 2_000 < trimmed.duration_ms < 4_500


def test_intro_reuse_requires_matching_voice_speed_and_narration_prompt() -> None:
    metadata = {
        "voice": "bingtang",
        "speed": 1.0,
        "narration_prompt": "温柔亲切的成年女声，为小学儿童讲童话。",
    }

    assert channel_intro_matches_voice(
        metadata,
        voice="bingtang",
        speed=1.0,
        narration_prompt="温柔亲切的成年女声，为小学儿童讲童话。",
    )
    assert not channel_intro_matches_voice(
        metadata,
        voice="bingtang",
        speed=1.0,
        narration_prompt="中文童话讲述。",
    )


def test_outro_appends_after_body_and_has_fixed_language_copy() -> None:
    package = ChannelIntroPackage(
        asset_id="outro-audio",
        audio_path="outro.wav",
        duration_ms=3200,
        landscape_transition_path="outro.png",
        language="en",
        subtitle_en=build_channel_outro_text("en"),
    )

    timeline = append_channel_outro(
        [{"segment_id": "body-1", "start_ms": 0, "end_ms": 1200, "duration_ms": 1200}],
        package,
    )

    assert timeline[-1]["kind"] == "outro"
    assert timeline[-1]["start_ms"] == 1200
    assert timeline[-1]["end_ms"] == 4400
    assert "Little Lion Bedtime" in timeline[-1]["subtitle_en"]


def test_intro_audio_paths_are_isolated_by_role_and_language(db_session, tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    db_session.add(
        PicturebookProject(project_id="project", title="小红帽", target_word="", generation_mode="fairy_tale_comic_v2")
    )
    audio = AudioBytesResult(audio_bytes=b"RIFF-zh-or-en", duration_ms=1200, mime_type="audio/wav", extension=".wav")

    zh = persist_channel_intro_audio(
        db_session,
        project_id="project",
        episode_id="episode",
        visual_version_id="visual",
        audio=audio,
        landscape_transition_path="cover.png",
        voice="zh",
        speed=1.0,
        language="zh",
        subtitle_zh="中文片头",
    )
    en = persist_channel_intro_audio(
        db_session,
        project_id="project",
        episode_id="episode",
        visual_version_id="visual",
        audio=audio,
        landscape_transition_path="cover.png",
        voice="en",
        speed=1.0,
        language="en",
        subtitle_en="English intro",
    )

    assert Path(zh.audio_path) != Path(en.audio_path)
    assert Path(zh.audio_path).name == "intro-zh.wav"
    assert Path(en.audio_path).name == "intro-en.wav"

    outro = persist_channel_outro_audio(
        db_session,
        project_id="project",
        episode_id="episode",
        visual_version_id="visual",
        audio=audio,
        landscape_transition_path="cover.png",
        voice="zh",
        speed=1.0,
        language="zh",
        subtitle_zh="中文片尾",
    )
    assert Path(outro.audio_path).name == "outro-zh.wav"
    assert Path(outro.audio_path) not in {Path(zh.audio_path), Path(en.audio_path)}
