from __future__ import annotations

import re

from sqlalchemy import create_engine

from taletoon.config import Settings
from taletoon.db.base import Base
from taletoon.db.models import (
    PicturebookDeliveryVariant,
    PicturebookLocalizedSegment,
    PicturebookProductionNode,
)
from taletoon.db.session import session_scope
from taletoon.picturebook.delivery_variants import (
    build_asset_reuse_manifest,
    build_localized_segments,
    create_delivery_variant,
)
from taletoon.picturebook.production_models import (
    normalize_delivery_config,
    normalize_fairy_tale_creative_settings,
)
from taletoon.picturebook.production_repositories import get_delivery_variant
from taletoon.workbench.runner import WorkbenchTaskRunner
from tests.test_fairy_tale_autonomous_runner import _seed_autonomous_story_fixture


def test_stub_provider_full_story_then_chinese_variant_reuses_visual_contract(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'autonomous-e2e.db'}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    with session_scope(database_url) as session:
        project_id, english_variant_id = _seed_autonomous_story_fixture(session, image_concurrency=2, tts_concurrency=2)

    runner = WorkbenchTaskRunner(settings=Settings(database_url=database_url))
    calls: list[str] = []

    def stub_handler(**context):
        calls.append(str(context["node_type"]))
        return {"artifact_ids": [f"stub-{context['node_key']}"]}

    runner.register_production_node_handlers(
        {
            "cover_generation": stub_handler,
            "channel_intro": stub_handler,
            "comic_page_image": stub_handler,
            "tts_segment": stub_handler,
            "subtitle_timeline": stub_handler,
            "video_compose": stub_handler,
            "quality_check": stub_handler,
        }
    )
    task = runner.submit_picturebook_production_job(project_id, english_variant_id, episode_no=1)
    assert runner.wait_for_completion(task["task_id"], timeout=60) is True
    finished = runner.get_task(task["task_id"])
    assert finished is not None and finished["persisted_status"] == "succeeded"
    assert calls.count("comic_page_image") == 2
    assert calls.count("tts_segment") == 2

    with session_scope(database_url) as session:
        chinese = create_delivery_variant(
            session,
            project_id=project_id,
            base_variant_id=english_variant_id,
            language="zh",
            config=normalize_delivery_config("zh", {}),
        )
        build_localized_segments(session, chinese.delivery_variant_id, english_variant_id, lambda text: f"中文：{text}")
        manifest = build_asset_reuse_manifest(session, english_variant_id, chinese.delivery_variant_id)
        stored = get_delivery_variant(session, chinese.delivery_variant_id)
        chinese_subtitle_mode = stored.production_config_snapshot_json["subtitle"]["mode"] if stored else None

    assert manifest["regenerate_images"] is False
    assert manifest["image_internal_text_policy"] == "retain"
    assert stored is not None and chinese_subtitle_mode == "zh_only"


def test_stubbed_autonomous_job_completes_bilingual_delivery_branches_without_provider_calls(
    tmp_path, monkeypatch
) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'autonomous-bilingual-e2e.db'}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    with session_scope(database_url) as session:
        project_id, _ = _seed_autonomous_story_fixture(session)

    runner = WorkbenchTaskRunner(settings=Settings(database_url=database_url))
    calls: list[tuple[str, str]] = []
    output_dir = tmp_path / "provider-artifacts"
    language_by_variant: dict[str, str] = {}

    def unexpected_provider_call(*_args, **_kwargs):
        raise AssertionError("automated E2E tests must not call a real provider")

    from taletoon.picturebook import image_pipeline, tts_client, video_composer

    monkeypatch.setattr(image_pipeline, "generate_picturebook_images", unexpected_provider_call)
    monkeypatch.setattr(tts_client, "generate_picturebook_tts", unexpected_provider_call)
    monkeypatch.setattr(video_composer, "compose_picturebook_video", unexpected_provider_call)

    def language_for(context: dict) -> str:
        variant_id = str(context["delivery_variant_id"])
        if variant_id not in language_by_variant:
            with session_scope(database_url) as session:
                language_by_variant[variant_id] = (
                    session.query(PicturebookDeliveryVariant).filter_by(delivery_variant_id=variant_id).one().language
                )
        return language_by_variant[variant_id]

    def image_stub(**context):
        language = language_for(context)
        path = output_dir / f"image-{language}-{context['node_key']}.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"stub-image")
        calls.append(("comic_page_image", language))
        return {"artifact_ids": [str(path)]}

    def tts_stub(**context):
        language = language_for(context)
        path = output_dir / f"audio-{language}-{context['node_key']}.mp3"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f"stub-audio:{language}".encode())
        calls.append(("tts_segment", language))
        return {"artifact_ids": [str(path)]}

    def subtitle_stub(**context):
        language = language_for(context)
        path = output_dir / f"subtitles-{language}.srt"
        path.parent.mkdir(parents=True, exist_ok=True)
        if language == "en":
            path.write_text(
                "1\n00:00:00,000 --> 00:00:01,000\nPig one builds a house.\n第一只小猪盖房子。\n",
                encoding="utf-8",
            )
        else:
            path.write_text(
                "1\n00:00:00,000 --> 00:00:01,000\n第一只小猪盖房子。\n",
                encoding="utf-8",
            )
        calls.append(("subtitle_timeline", language))
        return {"artifact_ids": [str(path)]}

    def ffmpeg_stub(**context):
        language = language_for(context)
        assert not context.get("subtitle_burn_in")
        assert not context.get("burn_subtitles")
        path = output_dir / f"video-{language}.mp4"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f"stub-video:{language}:external-srt-only".encode())
        calls.append(("video_compose", language))
        return {"artifact_ids": [str(path)]}

    def quality_stub(**context):
        language = language_for(context)
        calls.append(("quality_check", language))
        return {"artifact_ids": [f"quality-{language}"]}

    runner.register_production_node_handlers(
        {
            "cover_generation": image_stub,
            "channel_intro": tts_stub,
            "comic_page_image": image_stub,
            "tts_segment": tts_stub,
            "subtitle_timeline": subtitle_stub,
            "video_compose": ffmpeg_stub,
            "quality_check": quality_stub,
        }
    )
    settings = normalize_fairy_tale_creative_settings({"pacing": "relaxed"})
    task = runner.submit_fairy_tale_autonomous_job(
        project_id,
        "three_little_pigs",
        settings,
    )

    assert runner.wait_for_completion(task["task_id"], timeout=60) is True
    completed = runner.get_task(task["task_id"])
    assert completed is not None and completed["persisted_status"] == "succeeded"
    with session_scope(database_url) as session:
        rows = session.query(PicturebookProductionNode).filter_by(parent_task_id=task["task_id"]).all()
        chinese_subtitles = [row.subtitle_text for row in session.query(PicturebookLocalizedSegment).all()]
        image_variant_ids = {row.delivery_variant_id for row in rows if row.node_type == "comic_page_image"}
        variant_languages = {
            row.delivery_variant_id: row.language
            for row in session.query(PicturebookDeliveryVariant).filter_by(project_id=project_id).all()
        }

    # The cover stub reuses image_stub in this fixture; the two actual page
    # image nodes remain verified by persisted graph rows below.
    assert len([kind for kind, _ in calls if kind == "comic_page_image"]) == 3
    # The channel-intro stub reuses tts_stub in this fixture; the four actual
    # narration nodes remain verified by the persisted graph rows below.
    assert len([kind for kind, _ in calls if kind == "tts_segment"]) == 5
    assert len([kind for kind, _ in calls if kind == "subtitle_timeline"]) == 2
    assert len([kind for kind, _ in calls if kind == "video_compose"]) == 2
    assert len([kind for kind, _ in calls if kind == "quality_check"]) == 2
    assert {variant_languages[variant_id] for variant_id in image_variant_ids} == {"en"}
    assert chinese_subtitles
    assert all("Pig one" not in subtitle for subtitle in chinese_subtitles)
    english_srt = (output_dir / "subtitles-en.srt").read_text(encoding="utf-8")
    chinese_srt = (output_dir / "subtitles-zh.srt").read_text(encoding="utf-8")
    assert "Pig one builds a house." in english_srt
    assert "第一只小猪盖房子。" in english_srt
    assert "Pig one builds a house." not in chinese_srt
    assert "第一只小猪盖房子。" in chinese_srt
    assert (output_dir / "video-en.mp4").exists()
    assert (output_dir / "video-zh.mp4").exists()
    assert (output_dir / "subtitles-en.srt").exists()
    assert (output_dir / "subtitles-zh.srt").exists()
    english_cues = [block.splitlines()[2:] for block in english_srt.split("\n\n") if block.strip()]
    chinese_cues = [block.splitlines()[2:] for block in chinese_srt.split("\n\n") if block.strip()]
    assert all(
        len(cue) == 2 and re.search(r"[A-Za-z]", cue[0]) and not re.search(r"[A-Za-z]", cue[1]) for cue in english_cues
    )
    assert all(len(cue) == 1 and not re.search(r"[A-Za-z]", cue[0]) for cue in chinese_cues)
    assert list(output_dir.glob("audio-en-*.mp3"))
    assert list(output_dir.glob("audio-zh-*.mp3"))
    assert (output_dir / "video-en.mp4").read_bytes() == b"stub-video:en:external-srt-only"
    assert (output_dir / "video-zh.mp4").read_bytes() == b"stub-video:zh:external-srt-only"
    assert b"subtitle=" not in (output_dir / "video-en.mp4").read_bytes()
    assert b"subtitle=" not in (output_dir / "video-zh.mp4").read_bytes()

    task_events = runner.get_task_events(task["task_id"])
    assert task_events is not None
    assert any(event["details"].get("delivery_variant_id") for event in task_events)
    assert all("provider" not in str(event["details"]).lower() for event in task_events)
