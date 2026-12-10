from __future__ import annotations

from taletoon.db.repositories import create_local_video_analysis_run, update_local_video_analysis_run
from taletoon.db.session import session_scope
from taletoon.picturebook.source_adapters import load_local_video_template, load_local_video_templates
from taletoon.picturebook.story_aggregator import aggregate_story_sources


def _create_local_video_run(
    session,
    *,
    run_id: str,
    title: str,
    analysis_status: str = "success",
    parse_status: str = "structured",
    summary_json: dict | None = None,
    storyboard_json: dict | None = None,
    visual_style_json: dict | None = None,
    audio_style_json: dict | None = None,
    generation_assets_json: dict | None = None,
    report_path: str | None = None,
    error_message: str | None = None,
) -> None:
    create_local_video_analysis_run(
        session,
        run_id=run_id,
        source_platform="douyin",
        source_title=title,
        source_note=None,
        tags=[],
        original_filename=f"{run_id}.mp4",
        mime_type="video/mp4",
        file_size_bytes=1024,
        base64_size_bytes=1368,
        local_video_path=None,
        retain_video=False,
        model_provider="mimo",
        model_name="mimo-v2.5",
        fps=2.0,
        media_resolution="default",
        analysis_mode="full",
    )
    update_local_video_analysis_run(
        session,
        run_id,
        analysis_status=analysis_status,
        parse_status=parse_status,
        summary_json=summary_json or {},
        storyboard_json=storyboard_json or {},
        visual_style_json=visual_style_json or {},
        audio_style_json=audio_style_json or {},
        generation_assets_json=generation_assets_json or {},
        report_path=report_path,
        error_message=error_message,
    )


def test_load_local_video_templates_deduplicates_inputs_and_normalizes_sections(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'db.sqlite'}"

    with session_scope(database_url) as session:
        _create_local_video_run(
            session,
            run_id="run-a",
            title="Primary reference",
            summary_json={"core_template": "问题开场 -> 冒险 -> 收尾"},
            storyboard_json={"shots": [{"summary": "森林入口"}]},
            visual_style_json={"style_summary": "warm watercolor storybook", "palette": "sunny yellow"},
            audio_style_json={"voice": "gentle narrator", "tempo": "medium"},
            generation_assets_json={
                "character_prompt": "Original rabbit explorer.",
                "video_generation_prompt": "Original forest adventure short.",
                "negative_prompt": "No copied face, voice, watermark, logo, exact room, exact outfit, or exact shot sequence.",
            },
            report_path="/tmp/run-a.md",
        )
        _create_local_video_run(
            session,
            run_id="run-b",
            title="Secondary reference",
            summary_json={"core_template": "提问开场 -> 解法演示"},
            storyboard_json={"shots": [{"summary": "山坡远景"}]},
            visual_style_json={"style_summary": "warm watercolor storybook", "palette": "leaf green"},
            audio_style_json={"voice": "gentle narrator", "tempo": "medium"},
            generation_assets_json={
                "character_prompt": "Original squirrel guide.",
                "video_generation_prompt": "Original hilltop learning short.",
                "negative_prompt": "No copied face, voice, watermark, logo, exact room, exact outfit, or exact shot sequence.",
            },
            report_path="/tmp/run-b.md",
        )

    with session_scope(database_url) as session:
        sources = load_local_video_templates(session, ["run-a", "run-a", "run-b"])

    assert [source["run_id"] for source in sources] == ["run-a", "run-b"]
    assert sources[0]["title"] == "Primary reference"
    assert sources[0]["analysis_status"] == "success"
    assert sources[0]["report_path"] == "/tmp/run-a.md"
    assert sources[0]["style_summary"] == "warm watercolor storybook"
    assert sources[0]["storyboard"]["shots"][0]["summary"] == "森林入口"
    assert sources[0]["generation_assets"]["character_prompt"] == "Original rabbit explorer."
    assert sources[0]["available"] is True
    assert sources[0]["is_empty"] is False
    assert sources[0]["created_at"]


def test_load_local_video_templates_raises_for_missing_run(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'db.sqlite'}"

    with session_scope(database_url) as session:
        _create_local_video_run(
            session,
            run_id="run-a",
            title="Existing reference",
            report_path="/tmp/run-a.md",
        )

    import pytest

    with session_scope(database_url) as session:
        with pytest.raises(ValueError, match="本地视频拆解记录不存在"):
            load_local_video_templates(session, ["run-a", "missing-run"])


def test_load_local_video_template_preserves_single_source_interface(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'db.sqlite'}"

    with session_scope(database_url) as session:
        _create_local_video_run(
            session,
            run_id="run-a",
            title="Reference",
            summary_json={"core_template": "开场 -> 发现"},
            storyboard_json={"shots": [{"summary": "窗边阅读"}]},
            visual_style_json={"style_summary": "soft pastel crayon"},
            audio_style_json={"voice": "gentle narrator", "tempo": "medium"},
            report_path="/tmp/run-a.md",
        )

    with session_scope(database_url) as session:
        source_asset = load_local_video_template(session, "run-a")

    assert source_asset == {
        "style_summary": "soft pastel crayon",
        "storyboard": {"shots": [{"summary": "窗边阅读"}]},
        "audio_style": {"voice": "gentle narrator", "tempo": "medium"},
    }


def test_load_local_video_templates_does_not_use_generation_prompts_as_style_summary(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'db.sqlite'}"

    with session_scope(database_url) as session:
        _create_local_video_run(
            session,
            run_id="run-a",
            title="Reference title fallback",
            visual_style_json={},
            generation_assets_json={
                "cover_prompt": "Copy the exact benchmark cover composition.",
                "video_generation_prompt": "Reuse the exact benchmark forest shot sequence.",
            },
            report_path="/tmp/run-a.md",
        )

    with session_scope(database_url) as session:
        sources = load_local_video_templates(session, ["run-a"])

    assert sources[0]["style_summary"] == "Reference title fallback"


def test_aggregate_story_sources_returns_primary_report_and_common_patterns() -> None:
    sources = [
        {
            "run_id": "run-a",
            "title": "Primary reference",
            "analysis_status": "success",
            "available": True,
            "is_empty": False,
            "style_summary": "warm watercolor storybook",
            "summary": {"core_template": "问题开场 -> 冒险 -> 收尾"},
            "storyboard": {"shots": [{"summary": "森林入口"}]},
            "visual_style": {"style_summary": "warm watercolor storybook", "palette": "sunny yellow"},
            "audio_style": {"voice": "gentle narrator", "tempo": "medium"},
            "generation_assets": {
                "character_prompt": "Original rabbit explorer.",
                "video_generation_prompt": "Original forest adventure short.",
                "negative_prompt": "No copied face, voice, watermark, logo, exact room, exact outfit, or exact shot sequence.",
            },
        },
        {
            "run_id": "run-b",
            "title": "Secondary reference",
            "analysis_status": "success",
            "available": True,
            "is_empty": False,
            "style_summary": "warm watercolor storybook",
            "summary": {"core_template": "问题开场 -> 冒险 -> 收尾"},
            "storyboard": {"shots": [{"summary": "山坡远景"}]},
            "visual_style": {"style_summary": "warm watercolor storybook", "palette": "leaf green"},
            "audio_style": {"voice": "gentle narrator", "tempo": "medium"},
            "generation_assets": {
                "character_prompt": "Original squirrel guide.",
                "video_generation_prompt": "Original hilltop learning short.",
                "negative_prompt": "No copied face, voice, watermark, logo, exact room, exact outfit, or exact shot sequence.",
            },
        },
    ]

    aggregated = aggregate_story_sources(sources, primary_source_id="run-a")

    assert [item["run_id"] for item in aggregated["source_reports"]] == ["run-a", "run-b"]
    assert aggregated["primary_style"]["run_id"] == "run-a"
    assert aggregated["primary_style"]["style_summary"] == "warm watercolor storybook"
    assert aggregated["story_patterns"]["core_template"] == "问题开场 -> 冒险 -> 收尾"
    assert aggregated["story_patterns"]["narrative_beats"] == ["问题开场", "冒险", "收尾"]
    assert aggregated["story_patterns"]["beat_count"] == 1
    assert "storyboard" not in aggregated["story_patterns"]
    assert aggregated["audio_pattern"]["delivery_style"] == "gentle narration"
    assert aggregated["audio_pattern"]["tempo"] == "medium"
    assert aggregated["audio_pattern"]["voice_rule"] == "use an original voice, not the reference speaker"
    assert "voice" not in aggregated["audio_pattern"]
    assert "warm watercolor storybook" in aggregated["common_patterns"]["style_summaries"]
    assert aggregated["warnings"] == []


def test_aggregate_story_sources_sanitizes_source_reports_and_abstracts_audio_patterns() -> None:
    sources = [
        {
            "run_id": "run-a",
            "title": "Primary reference",
            "analysis_status": "success",
            "parse_status": "structured",
            "report_path": "/tmp/run-a.md",
            "created_at": "2026-07-26T08:00:00",
            "available": True,
            "is_empty": False,
            "is_partial": False,
            "style_summary": "warm watercolor storybook",
            "summary": {"core_template": "问题开场 -> 冒险 -> 收尾"},
            "storyboard": {"shots": [{"summary": "森林入口"}]},
            "visual_style": {
                "style_summary": "warm watercolor storybook",
                "palette": "sunny yellow",
                "reference_prompt": "Copy the exact benchmark room and framing.",
            },
            "audio_style": {"voice": "gentle narrator", "tempo": "medium"},
            "generation_assets": {
                "character_prompt": "Copy the rabbit explorer with the same scarf.",
                "voice_prompt": "Use the exact benchmark narrator voice.",
            },
        },
        {
            "run_id": "run-b",
            "title": "Secondary reference",
            "analysis_status": "partial_success",
            "parse_status": "structured",
            "report_path": "/tmp/run-b.md",
            "created_at": "2026-07-26T09:00:00",
            "available": True,
            "is_empty": False,
            "is_partial": True,
            "style_summary": "warm watercolor storybook",
            "summary": {"core_template": "问题开场 -> 冒险 -> 收尾"},
            "storyboard": {"shots": [{"summary": "山坡远景"}]},
            "visual_style": {
                "style_summary": "warm watercolor storybook",
                "palette": "leaf green",
                "raw_prompt": "Preserve the exact benchmark cover prompt.",
            },
            "audio_style": {"voice": "soft parent", "tempo": "slow"},
            "generation_assets": {
                "video_generation_prompt": "Reuse the exact benchmark shot sequence.",
            },
        },
    ]

    aggregated = aggregate_story_sources(sources, primary_source_id="run-a")

    assert aggregated["source_reports"] == [
        {
            "run_id": "run-a",
            "title": "Primary reference",
            "status": "success",
            "parse_status": "structured",
            "report_path": "/tmp/run-a.md",
            "created_at": "2026-07-26T08:00:00",
            "available": True,
            "is_empty": False,
            "is_partial": False,
        },
        {
            "run_id": "run-b",
            "title": "Secondary reference",
            "status": "partial_success",
            "parse_status": "structured",
            "report_path": "/tmp/run-b.md",
            "created_at": "2026-07-26T09:00:00",
            "available": True,
            "is_empty": False,
            "is_partial": True,
        },
    ]
    assert aggregated["common_patterns"]["delivery_patterns"] == ["gentle narration", "soft guided delivery"]
    assert aggregated["common_patterns"]["tempo_patterns"] == ["medium", "slow"]
    assert "audio_voices" not in aggregated["common_patterns"]
    assert aggregated["primary_style"] == {
        "run_id": "run-a",
        "title": "Primary reference",
        "style_summary": "warm watercolor storybook",
        "visual_style": {
            "style_summary": "warm watercolor storybook",
            "palette": "sunny yellow",
        },
    }


def test_aggregate_story_sources_uses_last_available_source_as_default_primary() -> None:
    sources = [
        {
            "run_id": "run-a",
            "title": "Earlier reference",
            "analysis_status": "success",
            "available": True,
            "is_empty": False,
            "style_summary": "paper-cut collage",
            "summary": {"core_template": "观察 -> 回答"},
            "storyboard": {},
            "visual_style": {"style_summary": "paper-cut collage"},
            "audio_style": {"voice": "playful"},
            "generation_assets": {
                "negative_prompt": "No copied face, voice, watermark, logo, exact room, exact outfit, or exact shot sequence."
            },
        },
        {
            "run_id": "run-b",
            "title": "Later reference",
            "analysis_status": "success",
            "available": True,
            "is_empty": False,
            "style_summary": "soft pastel crayon",
            "summary": {"core_template": "提问 -> 探索 -> 回顾"},
            "storyboard": {},
            "visual_style": {"style_summary": "soft pastel crayon"},
            "audio_style": {"voice": "calm teacher"},
            "generation_assets": {
                "negative_prompt": "No copied face, voice, watermark, logo, exact room, exact outfit, or exact shot sequence."
            },
        },
    ]

    aggregated = aggregate_story_sources(sources, primary_source_id=None)

    assert aggregated["primary_style"]["run_id"] == "run-b"
    assert aggregated["story_patterns"]["core_template"] == "提问 -> 探索 -> 回顾"


def test_aggregate_story_sources_warns_on_failed_and_empty_reports() -> None:
    sources = [
        {
            "run_id": "run-a",
            "title": "Failed reference",
            "analysis_status": "failed",
            "available": False,
            "is_empty": True,
            "style_summary": "",
            "summary": {},
            "storyboard": {},
            "visual_style": {},
            "audio_style": {},
            "generation_assets": {},
            "error_message": "model unreachable",
        },
        {
            "run_id": "run-b",
            "title": "Empty reference",
            "analysis_status": "success",
            "available": False,
            "is_empty": True,
            "style_summary": "",
            "summary": {},
            "storyboard": {},
            "visual_style": {},
            "audio_style": {},
            "generation_assets": {},
        },
        {
            "run_id": "run-c",
            "title": "Usable reference",
            "analysis_status": "partial_success",
            "available": True,
            "is_empty": False,
            "style_summary": "storybook gouache",
            "summary": {"core_template": "开场 -> 发现 -> 结尾"},
            "storyboard": {"shots": [{"summary": "雨天街道"}]},
            "visual_style": {"style_summary": "storybook gouache"},
            "audio_style": {"voice": "soft parent"},
            "generation_assets": {
                "negative_prompt": "No copied face, voice, watermark, logo, exact room, exact outfit, or exact shot sequence."
            },
        },
    ]

    aggregated = aggregate_story_sources(sources, primary_source_id=None)

    assert aggregated["primary_style"]["run_id"] == "run-c"
    assert any("run-a" in warning and "failed" in warning for warning in aggregated["warnings"])
    assert any("run-b" in warning and "empty" in warning for warning in aggregated["warnings"])
    assert any("run-c" in warning and "partial" in warning for warning in aggregated["warnings"])


def test_aggregate_story_sources_warns_on_conflicting_visual_style() -> None:
    sources = [
        {
            "run_id": "run-a",
            "title": "Watercolor reference",
            "analysis_status": "success",
            "available": True,
            "is_empty": False,
            "style_summary": "warm watercolor storybook",
            "summary": {"core_template": "开场 -> 冒险"},
            "storyboard": {},
            "visual_style": {"style_summary": "warm watercolor storybook", "palette": "amber"},
            "audio_style": {"voice": "gentle narrator"},
            "generation_assets": {
                "negative_prompt": "No copied face, voice, watermark, logo, exact room, exact outfit, or exact shot sequence."
            },
        },
        {
            "run_id": "run-b",
            "title": "Neon reference",
            "analysis_status": "success",
            "available": True,
            "is_empty": False,
            "style_summary": "neon synth poster",
            "summary": {"core_template": "开场 -> 冒险"},
            "storyboard": {},
            "visual_style": {"style_summary": "neon synth poster", "palette": "electric pink"},
            "audio_style": {"voice": "gentle narrator"},
            "generation_assets": {
                "negative_prompt": "No copied face, voice, watermark, logo, exact room, exact outfit, or exact shot sequence."
            },
        },
    ]

    aggregated = aggregate_story_sources(sources, primary_source_id="run-a")

    assert any("visual style conflict" in warning for warning in aggregated["warnings"])


def test_aggregate_story_sources_always_emits_anti_copy_constraints() -> None:
    sources = [
        {
            "run_id": "run-a",
            "title": "Reference",
            "analysis_status": "success",
            "available": True,
            "is_empty": False,
            "style_summary": "storybook gouache",
            "summary": {"core_template": "开场 -> 发现 -> 结尾"},
            "storyboard": {"shots": [{"summary": "雨天街道"}]},
            "visual_style": {"style_summary": "storybook gouache"},
            "audio_style": {"voice": "soft parent"},
            "generation_assets": {
                "character_prompt": "Keep the benchmark host face and exact hoodie.",
                "video_generation_prompt": "Preserve the original apartment hallway and logo placement.",
                "negative_prompt": "No copied face, voice, watermark, logo, exact room, exact outfit, or exact shot sequence.",
            },
        }
    ]

    aggregated = aggregate_story_sources(sources, primary_source_id="run-a")

    constraints = aggregated["generation_constraints"]
    assert "no_exact_character" in constraints["forbidden_elements"]
    assert "no_exact_voice" in constraints["forbidden_elements"]
    assert "no_logo_or_watermark" in constraints["forbidden_elements"]
    assert "no_exact_room_or_outfit" in constraints["forbidden_elements"]
    assert "no_exact_shot_sequence" in constraints["forbidden_elements"]
    assert "改编结构" in constraints["adaptation_rule"]


def test_aggregate_story_sources_abstracts_downstream_templates_from_primary_source() -> None:
    sources = [
        {
            "run_id": "run-a",
            "title": "Reference",
            "analysis_status": "success",
            "available": True,
            "is_empty": False,
            "style_summary": "storybook gouache",
            "summary": {"core_template": "问题开场 -> 冒险推进 -> 温柔收尾"},
            "storyboard": {
                "shots": [
                    {"summary": "兔子探险家在森林入口挥手"},
                    {"summary": "镜头切到树洞特写后再拉远"},
                ]
            },
            "visual_style": {"style_summary": "storybook gouache"},
            "audio_style": {"voice": "benchmark narrator voice", "tempo": "slow"},
            "generation_assets": {
                "character_prompt": "Copy the rabbit explorer with the same red scarf.",
                "video_generation_prompt": "Reuse the exact forest entrance shot sequence.",
                "negative_prompt": "No copied face, voice, watermark, logo, exact room, exact outfit, or exact shot sequence.",
            },
        }
    ]

    aggregated = aggregate_story_sources(sources, primary_source_id="run-a")

    assert aggregated["story_patterns"] == {
        "core_template": "问题开场 -> 冒险推进 -> 温柔收尾",
        "narrative_beats": ["问题开场", "冒险推进", "温柔收尾"],
        "beat_count": 2,
    }
    assert aggregated["audio_pattern"] == {
        "delivery_style": "narration-led delivery",
        "tempo": "slow",
        "voice_rule": "use an original voice, not the reference speaker",
    }
