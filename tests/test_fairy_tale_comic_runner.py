import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from taletoon.config import Settings
from taletoon.db.base import Base
import taletoon.db.models  # noqa: F401
from taletoon.db.models import (
    FairyTaleCharacterDesignSheet,
    FairyTaleComicPage,
    FairyTaleVisualVersion,
    PicturebookAsset,
    PicturebookDeliveryVariant,
    PicturebookPage,
    PicturebookProject,
    StoryAdaptationRecord,
    StoryEpisodeRecord,
    StoryLibrarySeries,
    StorySeriesChapterRun,
    WorkbenchTask,
    WorkbenchTaskEvent,
)
from taletoon.db.workbench_repositories import create_workbench_task
from taletoon.picturebook.fairy_tale_production import EpisodeNotConfirmedError
from taletoon.picturebook.fairy_tale_reporting import (
    get_episode_manifest_entry,
    record_fairy_tale_production_node_report,
)
from taletoon.picturebook.production_models import normalize_delivery_config
from taletoon.picturebook.production_repositories import create_delivery_variant
from taletoon.story_library.seed_service import seed_public_domain_catalog
from taletoon.story_library.series_repositories import ensure_chapter_run
from taletoon.workbench.errors import PicturebookStageError, _map_error
from taletoon.workbench.runner import WorkbenchTaskRunner


def test_chapter_scoped_manifest_quality_check_and_legacy_lookup(tmp_path, monkeypatch) -> None:
    db_path = tmp_path / "quality-manifest.db"
    database_url = f"sqlite+pysqlite:///{db_path}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    video_path = tmp_path / "chapter.mp4"
    subtitle_path = tmp_path / "chapter.srt"
    segment_manifest_path = tmp_path / "segments.json"
    for path in (video_path, subtitle_path, segment_manifest_path):
        path.write_text("[]", encoding="utf-8")

    with Session(engine) as session:
        session.add(
            PicturebookProject(
                project_id="project",
                title="奥德赛",
                target_word="",
                generation_mode="fairy_tale_comic_v2",
            )
        )
        session.add(
            StoryAdaptationRecord(
                adaptation_id="adaptation",
                project_id="project",
                version=1,
                status="confirmed",
                plan_hash="hash",
                is_current=True,
            )
        )
        session.add(
            StoryEpisodeRecord(
                episode_id="episode",
                adaptation_id="adaptation",
                episode_no=1,
                title="第一章",
                start_story_beat_id="beat-1",
                end_story_beat_id="beat-1",
                summary="第一章",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=["beat-1"],
                ending_type="phase_resolution",
                is_final_episode=True,
                estimated_cost_json={},
                episode_hash="episode-hash",
                status="confirmed",
            )
        )
        variant = create_delivery_variant(
            session,
            project_id="project",
            base_variant_id=None,
            language="en",
            config=normalize_delivery_config("en", {}),
            asset_reuse_policy={"series_chapter": True, "chapter_run_id": "run-01"},
        )
        variant.output_manifest_json = {
            "episodes": {
                "1|chapter_run_id=run-01": {
                    "episode_no": 1,
                    "chapter_run_id": "run-01",
                    "nodes": {
                        "video_compose": {
                            "node_type": "video_compose",
                            "status": "succeeded",
                            "output_paths": {
                                "video": str(video_path),
                                "subtitle": str(subtitle_path),
                                "segment_manifest": str(segment_manifest_path),
                            },
                        },
                    },
                },
            },
        }
        variant_id = variant.delivery_variant_id
        create_workbench_task(
            session, task_id="task", task_type="picturebook_production_job", input_payload={}, input_summary={}
        )
        session.commit()

    monkeypatch.setattr(
        "taletoon.picturebook.video_composer.validate_segment_manifest",
        lambda _manifest: None,
    )
    runner = WorkbenchTaskRunner(settings=Settings(database_url=database_url))
    result = runner._handle_quality_check_node(
        task_id="task",
        project_id="project",
        delivery_variant_id=variant_id,
        episode_id="episode",
        node_type="quality_check",
        node_key="quality_check:episode:run-01",
        chapter_run_id="run-01",
    )

    assert result["status"] == "succeeded"
    with Session(engine) as session:
        refreshed = (
            session.query(PicturebookDeliveryVariant)
            .filter_by(
                delivery_variant_id=variant_id,
            )
            .one()
        )
        assert "1|chapter_run_id=run-01" in refreshed.output_manifest_json["episodes"]
        assert "1" not in refreshed.output_manifest_json["episodes"]

    assert get_episode_manifest_entry(
        {"episodes": {"1": {"legacy": True}, "1|chapter_run_id=run-01": {"scoped": True}}},
        1,
        chapter_run_id="run-01",
    ) == {"scoped": True}
    assert get_episode_manifest_entry({"episodes": {"1": {"legacy": True}}}, 1) == {"legacy": True}


def test_chapter_scoped_manifest_completion_paths_ignore_other_chapters(tmp_path) -> None:
    db_path = tmp_path / "completion-manifest.db"
    database_url = f"sqlite+pysqlite:///{db_path}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    video_path = tmp_path / "chapter.mp4"
    subtitle_path = tmp_path / "chapter.srt"
    video_path.write_bytes(b"video")
    subtitle_path.write_text("subtitle", encoding="utf-8")

    with Session(engine) as session:
        session.add(
            PicturebookProject(
                project_id="project",
                title="奥德赛",
                target_word="",
                generation_mode="fairy_tale_comic_v2",
            )
        )
        variant = create_delivery_variant(
            session,
            project_id="project",
            base_variant_id=None,
            language="en",
            config=normalize_delivery_config("en", {}),
            asset_reuse_policy={"series_chapter": True, "chapter_run_id": "run-01"},
        )
        variant.output_manifest_json = {
            "episodes": {
                "1|chapter_run_id=run-02": {
                    "episode_no": 1,
                    "chapter_run_id": "run-02",
                    "nodes": {},
                },
                "1|chapter_run_id=run-01": {
                    "episode_no": 1,
                    "chapter_run_id": "run-01",
                    "nodes": {
                        "video_compose": {
                            "node_type": "video_compose",
                            "artifact_ids": [],
                            "output_paths": {"video": str(video_path)},
                        },
                        "subtitle_timeline": {
                            "node_type": "subtitle_timeline",
                            "output_paths": {"subtitle": str(subtitle_path)},
                        },
                    },
                },
            },
        }
        session.commit()
        paths = WorkbenchTaskRunner._verified_body_delivery_paths(session, variant)

    assert paths == {
        "1|chapter_run_id=run-01": {
            "video": str(video_path),
            "subtitle": str(subtitle_path),
            "source_intro_duration_ms": "0",
        }
    }


def test_chapter_scoped_manifest_retry_updates_only_the_chapter_entry(tmp_path) -> None:
    db_path = tmp_path / "retry-manifest.db"
    database_url = f"sqlite+pysqlite:///{db_path}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            PicturebookProject(
                project_id="project",
                title="奥德赛",
                target_word="",
                generation_mode="fairy_tale_comic_v2",
            )
        )
        variant = create_delivery_variant(
            session,
            project_id="project",
            base_variant_id=None,
            language="en",
            config=normalize_delivery_config("en", {}),
            asset_reuse_policy={"series_chapter": True, "chapter_run_id": "run-01"},
        )
        variant_id = variant.delivery_variant_id
        record_fairy_tale_production_node_report(
            session,
            delivery_variant_id=variant_id,
            episode_no=1,
            chapter_run_id="run-01",
            node_type="video_compose",
            status="retryable_failed",
            errors=[{"message": "temporary failure"}],
        )
        record_fairy_tale_production_node_report(
            session,
            delivery_variant_id=variant_id,
            episode_no=1,
            chapter_run_id="run-01",
            node_type="video_compose",
            status="succeeded",
            output_paths={"video": str(tmp_path / "retry.mp4")},
            errors=[],
        )
        session.commit()
        manifest = (
            session.query(PicturebookDeliveryVariant)
            .filter_by(
                delivery_variant_id=variant_id,
            )
            .one()
            .output_manifest_json
        )

    scoped = get_episode_manifest_entry(manifest, 1, chapter_run_id="run-01")
    assert scoped["nodes"]["video_compose"]["status"] == "succeeded"
    assert "1" not in manifest["episodes"]


def test_submit_comic_episode_pipeline_creates_isolated_task(tmp_path, monkeypatch) -> None:
    db_path = tmp_path / "app.db"
    database_url = f"sqlite+pysqlite:///{db_path}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            PicturebookProject(
                project_id="project", title="青蛙王子", target_word="", generation_mode="fairy_tale_comic_v2"
            )
        )
        session.add(
            StoryAdaptationRecord(
                adaptation_id="adaptation",
                project_id="project",
                version=1,
                status="confirmed",
                plan_hash="hash",
                is_current=True,
            )
        )
        session.add(
            StoryEpisodeRecord(
                episode_id="episode",
                adaptation_id="adaptation",
                episode_no=1,
                title="第一集",
                start_story_beat_id="",
                end_story_beat_id="",
                summary="",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=[],
                ending_type="phase_resolution",
                is_final_episode=False,
                estimated_cost_json={},
                episode_hash="ep-hash",
                status="confirmed",
            )
        )
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        session.add(
            FairyTaleComicPage(
                comic_page_id="page",
                episode_id="episode",
                visual_version_id="visual",
                page_no=1,
                layout_template="stacked_double",
                status="confirmed",
            )
        )
        session.commit()
    runner = WorkbenchTaskRunner(settings=Settings(database_url=database_url))
    captured = {}

    def fake_submit(**kwargs):
        captured.update(kwargs)
        return {"task_id": "task", "task_type": kwargs["task_type"]}

    monkeypatch.setattr(runner, "_submit", fake_submit)

    result = runner.submit_fairy_tale_comic_episode_pipeline(
        project_id="project",
        adaptation_id="adaptation",
        episode_no=1,
        visual_version_id="visual",
        plan_hash="hash",
    )

    assert result == {"task_id": "task", "task_type": "fairy_tale_comic_episode_pipeline"}
    assert captured["input_payload"]["renderer"] == "fairy_tale_comic_media_v1"
    assert captured["input_payload"]["production_scope"] == "episode"
    assert captured["input_payload"]["episode_no"] == 1
    assert captured["input_summary"]["episode_no"] == 1
    assert captured["input_summary"]["production_scope"] == "episode"
    assert captured["worker"] == runner._run_fairy_tale_comic_episode_pipeline
    assert captured["worker_kwargs"]["episode_id"] == "episode"
    assert captured["worker_kwargs"]["episode_no"] == 1


def test_submit_comic_page_retry_preserves_frozen_generation_contract(tmp_path, monkeypatch) -> None:
    db_path = tmp_path / "app.db"
    database_url = f"sqlite+pysqlite:///{db_path}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            PicturebookProject(
                project_id="project", title="童话", target_word="", generation_mode="fairy_tale_comic_v2"
            )
        )
        session.add(
            StoryAdaptationRecord(
                adaptation_id="adaptation",
                project_id="project",
                version=1,
                status="confirmed",
                plan_hash="hash",
                is_current=True,
            )
        )
        session.add(
            StoryEpisodeRecord(
                episode_id="episode",
                adaptation_id="adaptation",
                episode_no=1,
                title="第一集",
                start_story_beat_id="",
                end_story_beat_id="",
                summary="",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=[],
                ending_type="phase_resolution",
                is_final_episode=False,
                estimated_cost_json={},
                episode_hash="ep-hash",
                status="confirmed",
            )
        )
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        session.add(
            FairyTaleComicPage(
                comic_page_id="page",
                episode_id="episode",
                visual_version_id="visual",
                page_no=1,
                layout_template="landscape_quad_v2",
                status="confirmed",
                prompt_asset_id="prompt",
                reference_asset_ids_json=["hero-sheet"],
                visual_audit_json={
                    "status": "failed",
                    "code": "image_aspect_ratio_mismatch",
                    "reference_set_hash": "refs-v1",
                    "canvas_contract": {
                        "provider_profile_id": "example-landscape-v1",
                        "requested_size": "1920x1080",
                    },
                },
            )
        )
        session.commit()
    runner = WorkbenchTaskRunner(settings=Settings(database_url=database_url))
    captured = {}

    def fake_submit(**kwargs):
        captured.update(kwargs)
        return {"task_id": "task", "task_type": kwargs["task_type"]}

    monkeypatch.setattr(runner, "_submit", fake_submit)
    result = runner.submit_fairy_tale_comic_page_retry(
        project_id="project",
        adaptation_id="adaptation",
        visual_version_id="visual",
        episode_id="episode",
        comic_page_id="page",
        plan_hash="hash",
    )

    assert result == {"task_id": "task", "task_type": "fairy_tale_comic_page_retry"}
    assert captured["input_payload"]["comic_page_id"] == "page"
    assert captured["input_payload"]["replan"] is False
    assert captured["input_payload"]["reference_asset_ids"] == ["hero-sheet"]
    assert captured["input_payload"]["reference_set_hash"] == "refs-v1"
    assert captured["input_payload"]["provider_profile_id"] == "example-landscape-v1"


def test_submit_comic_full_story_scope_resolves_final_episode_and_records_scope(tmp_path, monkeypatch) -> None:
    db_path = tmp_path / "app.db"
    database_url = f"sqlite+pysqlite:///{db_path}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            PicturebookProject(
                project_id="project", title="青蛙王子", target_word="", generation_mode="fairy_tale_comic_v2"
            )
        )
        session.add(
            StoryAdaptationRecord(
                adaptation_id="adaptation",
                project_id="project",
                version=1,
                status="confirmed",
                plan_hash="hash",
                pacing_preference="long",
                is_current=True,
            )
        )
        session.add(
            StoryEpisodeRecord(
                episode_id="episode",
                adaptation_id="adaptation",
                episode_no=1,
                title="完整故事",
                start_story_beat_id="beat-1",
                end_story_beat_id="beat-9",
                summary="完整故事",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=[],
                ending_type="final_resolution",
                is_final_episode=True,
                estimated_cost_json={},
                episode_hash="ep-hash",
                status="confirmed",
            )
        )
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        session.add(
            FairyTaleComicPage(
                comic_page_id="page",
                episode_id="episode",
                visual_version_id="visual",
                page_no=1,
                layout_template="stacked_double",
                status="confirmed",
            )
        )
        session.commit()
    runner = WorkbenchTaskRunner(settings=Settings(database_url=database_url))
    captured = {}

    def fake_submit(**kwargs):
        captured.update(kwargs)
        return {"task_id": "task", "task_type": kwargs["task_type"]}

    monkeypatch.setattr(runner, "_submit", fake_submit)

    result = runner.submit_fairy_tale_comic_episode_pipeline(
        project_id="project",
        adaptation_id="adaptation",
        visual_version_id="visual",
        plan_hash="hash",
        production_scope="full_story",
    )

    assert result == {"task_id": "task", "task_type": "fairy_tale_comic_episode_pipeline"}
    assert captured["input_payload"]["episode_no"] == 1
    assert captured["input_payload"]["production_scope"] == "full_story"
    assert captured["input_summary"]["production_scope"] == "full_story"
    assert captured["kickoff_details"]["production_scope"] == "full_story"
    assert "production_scope" not in captured["worker_kwargs"]


@pytest.mark.parametrize("pacing_preference", ["auto", "long"])
def test_submit_comic_episode_scope_accepts_legacy_multi_episode_non_serial_plan(
    tmp_path,
    monkeypatch,
    pacing_preference: str,
) -> None:
    db_path = tmp_path / "app.db"
    database_url = f"sqlite+pysqlite:///{db_path}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            PicturebookProject(
                project_id="project", title="青蛙王子", target_word="", generation_mode="fairy_tale_comic_v2"
            )
        )
        session.add(
            StoryAdaptationRecord(
                adaptation_id="adaptation",
                project_id="project",
                version=1,
                status="confirmed",
                plan_hash="hash",
                pacing_preference=pacing_preference,
                is_current=True,
            )
        )
        session.add_all(
            [
                StoryEpisodeRecord(
                    episode_id="episode-1",
                    adaptation_id="adaptation",
                    episode_no=1,
                    title="第一集",
                    start_story_beat_id="beat-1",
                    end_story_beat_id="beat-4",
                    summary="第一集",
                    opening_state_json={},
                    closing_state_json={},
                    narrative_beat_ids_json=[],
                    ending_type="phase_resolution",
                    is_final_episode=False,
                    estimated_cost_json={},
                    episode_hash="ep-hash-1",
                    status="confirmed",
                ),
                StoryEpisodeRecord(
                    episode_id="episode-2",
                    adaptation_id="adaptation",
                    episode_no=2,
                    title="第二集",
                    start_story_beat_id="beat-5",
                    end_story_beat_id="beat-9",
                    summary="第二集",
                    opening_state_json={},
                    closing_state_json={},
                    narrative_beat_ids_json=[],
                    ending_type="final_resolution",
                    is_final_episode=True,
                    estimated_cost_json={},
                    episode_hash="ep-hash-2",
                    status="confirmed",
                ),
            ]
        )
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        session.add(
            FairyTaleComicPage(
                comic_page_id="page",
                episode_id="episode-1",
                visual_version_id="visual",
                page_no=1,
                layout_template="stacked_double",
                status="confirmed",
            )
        )
        session.commit()
    runner = WorkbenchTaskRunner(settings=Settings(database_url=database_url))
    captured = {}

    def fake_submit(**kwargs):
        captured.update(kwargs)
        return {"task_id": "task", "task_type": kwargs["task_type"]}

    monkeypatch.setattr(runner, "_submit", fake_submit)

    result = runner.submit_fairy_tale_comic_episode_pipeline(
        project_id="project",
        adaptation_id="adaptation",
        episode_no=1,
        visual_version_id="visual",
        plan_hash="hash",
        production_scope="episode",
    )

    assert result == {"task_id": "task", "task_type": "fairy_tale_comic_episode_pipeline"}
    assert captured["input_payload"]["episode_no"] == 1
    assert captured["input_payload"]["production_scope"] == "episode"


def test_submit_comic_episode_scope_rejects_non_serial_single_story_plan(tmp_path) -> None:
    db_path = tmp_path / "app.db"
    database_url = f"sqlite+pysqlite:///{db_path}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            PicturebookProject(
                project_id="project", title="青蛙王子", target_word="", generation_mode="fairy_tale_comic_v2"
            )
        )
        session.add(
            StoryAdaptationRecord(
                adaptation_id="adaptation",
                project_id="project",
                version=1,
                status="confirmed",
                plan_hash="hash",
                pacing_preference="auto",
                is_current=True,
            )
        )
        session.add(
            StoryEpisodeRecord(
                episode_id="episode",
                adaptation_id="adaptation",
                episode_no=1,
                title="完整故事",
                start_story_beat_id="beat-1",
                end_story_beat_id="beat-9",
                summary="完整故事",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=[],
                ending_type="final_resolution",
                is_final_episode=True,
                estimated_cost_json={},
                episode_hash="ep-hash",
                status="confirmed",
            )
        )
        session.commit()
    runner = WorkbenchTaskRunner(settings=Settings(database_url=database_url))

    try:
        runner.submit_fairy_tale_comic_episode_pipeline(
            project_id="project",
            adaptation_id="adaptation",
            episode_no=1,
            visual_version_id="visual",
            production_scope="episode",
        )
    except ValueError as exc:
        assert "full_story" in str(exc)
    else:
        raise AssertionError("non-serial adaptations must reject episode production_scope")


def test_submit_picturebook_full_story_scope_reuses_episode_pipeline_without_remapping_pages(
    tmp_path, monkeypatch
) -> None:
    db_path = tmp_path / "app.db"
    database_url = f"sqlite+pysqlite:///{db_path}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            PicturebookProject(
                project_id="project",
                title="青蛙王子",
                target_word="",
                generation_mode="fairy_tale_comic_v2",
                story_brief={"pacing_preference": "auto"},
            )
        )
        session.add(
            StoryAdaptationRecord(
                adaptation_id="adaptation",
                project_id="project",
                version=1,
                status="confirmed",
                plan_hash="hash",
                is_current=True,
            )
        )
        session.add(
            StoryEpisodeRecord(
                episode_id="episode",
                adaptation_id="adaptation",
                episode_no=1,
                title="完整故事",
                start_story_beat_id="beat-1",
                end_story_beat_id="beat-9",
                summary="完整故事",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=[],
                ending_type="final_resolution",
                is_final_episode=True,
                estimated_cost_json={},
                episode_hash="ep-hash",
                status="confirmed",
            )
        )
        session.add(
            PicturebookPage(
                page_id="page-1",
                project_id="project",
                page_no=1,
                english_sentence="Once upon a time",
                tts_text="Once upon a time",
                visual_prompt="storybook scene",
                data={"fairy_tale_episode_no": 1},
            )
        )
        session.commit()
    runner = WorkbenchTaskRunner(settings=Settings(database_url=database_url))
    captured = {}

    def fake_submit(**kwargs):
        captured.update(kwargs)
        return {"task_id": "task", "task_type": kwargs["task_type"]}

    monkeypatch.setattr(runner, "_submit", fake_submit)
    monkeypatch.setattr(
        "taletoon.picturebook.fairy_tale_production.episode_is_production_ready",
        lambda *args, **kwargs: True,
    )
    monkeypatch.setattr(
        "taletoon.picturebook.fairy_tale_production.map_episode_to_pages",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("existing full_story pages should be reused")),
    )

    result = runner.submit_picturebook_episode_pipeline(
        project_id="project",
        adaptation_id="adaptation",
        plan_hash="hash",
        production_scope="full_story",
    )

    assert result == {"task_id": "task", "task_type": "picturebook_episode_pipeline"}
    assert captured["worker"] == runner._run_picturebook_episode_pipeline
    assert captured["worker_kwargs"]["episode_no"] == 1
    assert captured["input_payload"]["production_scope"] == "full_story"
    assert captured["input_summary"]["production_scope"] == "full_story"
    assert captured["kickoff_details"]["production_scope"] == "full_story"


def test_submit_character_design_generation_creates_observable_task(tmp_path, monkeypatch) -> None:
    db_path = tmp_path / "app.db"
    database_url = f"sqlite+pysqlite:///{db_path}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            PicturebookProject(
                project_id="project", title="青蛙王子", target_word="", generation_mode="fairy_tale_comic_v2"
            )
        )
        session.add(
            StoryAdaptationRecord(
                adaptation_id="adaptation",
                project_id="project",
                version=1,
                status="confirmed",
                plan_hash="hash",
                is_current=True,
            )
        )
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="draft",
                design_spec_json={},
            )
        )
        session.commit()
    runner = WorkbenchTaskRunner(settings=Settings(database_url=database_url))
    captured = {}

    def fake_submit(**kwargs):
        captured.update(kwargs)
        return {"task_id": "task", "task_type": kwargs["task_type"]}

    monkeypatch.setattr(runner, "_submit", fake_submit)

    result = runner.submit_fairy_tale_character_designs(
        project_id="project",
        adaptation_id="adaptation",
        visual_version_id="visual",
        sheet_ids=["sheet-1"],
        regenerate=False,
    )

    assert result == {"task_id": "task", "task_type": "fairy_tale_character_designs"}
    assert captured["input_payload"]["project_id"] == "project"
    assert captured["input_payload"]["visual_version_id"] == "visual"
    assert captured["input_payload"]["sheet_ids"] == ["sheet-1"]
    assert captured["worker_kwargs"]["sheet_ids"] == ["sheet-1"]
    assert captured["worker"] == runner._run_fairy_tale_character_designs

    runner.submit_fairy_tale_character_designs(
        project_id="project",
        adaptation_id="adaptation",
        visual_version_id="visual",
        regenerate=True,
    )

    assert captured["input_payload"]["regenerate"] is True
    assert "重新生成角色三视图设定板" in captured["kickoff_message"]


def test_character_design_failures_map_to_readable_stage_errors() -> None:
    code, message, payload = _map_error(
        PicturebookStageError(
            "角色设定图生成失败：成功 0，失败 1，跳过 0。失败原因：frog/default：TimeoutError timed out"
        )
    )

    assert code == "picturebook_stage_failed"
    assert "角色设定图生成失败" in message
    assert payload["type"] == "PicturebookStageError"


def test_production_gate_failures_keep_their_actionable_message() -> None:
    code, message, payload = _map_error(EpisodeNotConfirmedError("故事质量门禁未通过，不能生产"))

    assert code == "fairy_tale_production_blocked"
    assert message == "故事质量门禁未通过，不能生产"
    assert payload["type"] == "EpisodeNotConfirmedError"


def test_series_setup_task_is_observable_and_idempotent(tmp_path, monkeypatch) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'series-setup.db'}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        seed_public_domain_catalog(session)
        series_id = session.query(StoryLibrarySeries).filter_by(series_key="odyssey").one().series_id
        session.commit()

    runner = WorkbenchTaskRunner(settings=Settings(database_url=database_url))

    def fake_setup(task_id, *, series_id, chapter_key):
        runner._record_episode_plan_success(
            task_id,
            {
                "series_id": series_id,
                "chapter_key": chapter_key,
                "setup_only": True,
            },
        )

    monkeypatch.setattr(runner, "_run_series_chapter_setup", fake_setup)
    first = runner.submit_series_chapter_setup(series_id=series_id, chapter_key="odyssey-04")
    assert runner.wait_for_completion(first["task_id"], timeout=60) is True
    second = runner.submit_series_chapter_setup(series_id=series_id, chapter_key="odyssey-04")

    with Session(engine) as session:
        task = session.query(WorkbenchTask).filter_by(task_id=first["task_id"]).one()
        events = (
            session.query(WorkbenchTaskEvent).filter_by(task_id=first["task_id"]).order_by(WorkbenchTaskEvent.id).all()
        )
        assert task.status == "succeeded"
        assert second["task_id"] == first["task_id"]
        assert [event.stage for event in events] == ["validating", "completed"]
        assert events[0].details["series_id"] == series_id
        assert events[0].details["chapter_key"] == "odyssey-04"


def test_series_chapter_gate_failure_persists_failed_action_required(tmp_path) -> None:
    db_path = tmp_path / "series-runner.db"
    database_url = f"sqlite+pysqlite:///{db_path}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        seed_public_domain_catalog(session)
        series = session.query(StoryLibrarySeries).filter_by(series_key="odyssey").one()
        series_id = series.series_id
        series.project_id = "project-odyssey"
        series.active_visual_version_id = "visual-04"
        session.add(
            PicturebookProject(
                project_id="project-odyssey",
                title="童话漫画-奥德赛",
                target_word="",
                generation_mode="fairy_tale_comic_v2",
                project_kind="fairy_tale_comic_v2",
                story_brief={"source_id": "odyssey-04"},
            )
        )
        session.add(
            StoryAdaptationRecord(
                adaptation_id="adaptation-04",
                project_id="project-odyssey",
                source_id="odyssey-04",
                version=1,
                status="confirmed",
                plan_hash="plan-04",
                is_current=True,
                quality_result_json={"blocked": False, "issues": []},
            )
        )
        session.add(
            StoryEpisodeRecord(
                episode_id="episode-04",
                adaptation_id="adaptation-04",
                episode_no=1,
                title="独眼巨人",
                start_story_beat_id="beat-1",
                end_story_beat_id="beat-1",
                summary="独眼巨人",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=["nb-1"],
                ending_type="phase_resolution",
                is_final_episode=True,
                estimated_cost_json={},
                episode_hash="episode-hash-04",
                status="confirmed",
            )
        )
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual-04",
                project_id="project-odyssey",
                adaptation_id="adaptation-04",
                version_no=1,
                style_preset="ancient_greek_epic_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id="odysseus-sailor",
                visual_version_id="visual-04",
                character_id="odysseus",
                form_key="sailor",
                is_recurring=True,
                design_spec_json={},
                asset_ids_json={"sheet": "asset-odysseus"},
                status="approved",
            )
        )
        create_delivery_variant(
            session,
            project_id="project-odyssey",
            base_variant_id=None,
            language="en",
            config=normalize_delivery_config("en", {"image_concurrency": 1, "tts_concurrency": 1}),
        )
        run = ensure_chapter_run(
            session,
            series_id=series.series_id,
            chapter_key="odyssey-04",
            project_id="project-odyssey",
        )
        run_id = run.run_id
        session.commit()

    runner = WorkbenchTaskRunner(settings=Settings(database_url=database_url))
    task = runner.submit_series_chapter_production(series_id=series_id, chapter_key="odyssey-04")

    assert runner.wait_for_completion(task["task_id"], timeout=60) is True

    with Session(engine) as session:
        persisted = session.query(WorkbenchTask).filter_by(task_id=task["task_id"]).one()
        chapter_run = session.query(StorySeriesChapterRun).filter_by(run_id=run_id).one()
        assert persisted.task_type == "picturebook_production_job"
        assert persisted.input_payload["series_id"] == series_id
        assert persisted.input_payload["chapter_key"] == "odyssey-04"
        assert persisted.input_payload["chapter_run_id"] == run_id
        assert persisted.status == "failed"
        assert persisted.error_payload["chapter_run_id"] == run_id
        assert persisted.error_payload["stage"] == "character_preparation"
        assert persisted.error_payload["retry_target"]["chapter_key"] == "odyssey-04"
        assert persisted.error_payload["missing_forms"] == [
            {"character_id": "cyclops", "form_key": "default"},
        ]
        assert chapter_run.status == "failed_action_required"


def test_series_chapter_submission_reuses_variant_per_run_and_isolates_chapters(tmp_path, monkeypatch) -> None:
    db_path = tmp_path / "series-variants.db"
    database_url = f"sqlite+pysqlite:///{db_path}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        seed_public_domain_catalog(session)
        series = session.query(StoryLibrarySeries).filter_by(series_key="odyssey").one()
        series_id = series.series_id
        series.project_id = "project-odyssey"
        session.add(
            PicturebookProject(
                project_id="project-odyssey",
                title="童话漫画-奥德赛",
                target_word="",
                generation_mode="fairy_tale_comic_v2",
                project_kind="fairy_tale_comic_v2",
                story_brief={"source_id": "odyssey-04"},
            )
        )
        for chapter_key, adaptation_id, episode_id, visual_version_id, title in [
            ("odyssey-04", "adaptation-04", "episode-04", "visual-04", "独眼巨人"),
            ("odyssey-12", "adaptation-12", "episode-12", "visual-12", "归乡"),
        ]:
            session.add(
                StoryAdaptationRecord(
                    adaptation_id=adaptation_id,
                    project_id="project-odyssey",
                    source_id=chapter_key,
                    version=1,
                    status="confirmed",
                    plan_hash=f"plan-{chapter_key}",
                    is_current=chapter_key == "odyssey-04",
                    quality_result_json={"blocked": False, "issues": []},
                )
            )
            session.add(
                StoryEpisodeRecord(
                    episode_id=episode_id,
                    adaptation_id=adaptation_id,
                    episode_no=1,
                    title=title,
                    start_story_beat_id=f"{chapter_key}-beat-1",
                    end_story_beat_id=f"{chapter_key}-beat-1",
                    summary=title,
                    opening_state_json={},
                    closing_state_json={},
                    narrative_beat_ids_json=[f"{chapter_key}-nb-1"],
                    ending_type="phase_resolution",
                    is_final_episode=True,
                    estimated_cost_json={},
                    episode_hash=f"episode-hash-{chapter_key}",
                    status="confirmed",
                )
            )
            session.add(
                FairyTaleVisualVersion(
                    visual_version_id=visual_version_id,
                    project_id="project-odyssey",
                    adaptation_id=adaptation_id,
                    version_no=1,
                    style_preset="ancient_greek_epic_comic_v1",
                    status="approved",
                    design_spec_json={},
                )
            )
            session.add(
                FairyTaleCharacterDesignSheet(
                    sheet_id=f"{chapter_key}-odysseus-sailor",
                    visual_version_id=visual_version_id,
                    character_id="odysseus",
                    form_key="sailor",
                    is_recurring=True,
                    design_spec_json={},
                    asset_ids_json={"sheet": f"{chapter_key}-odysseus-sheet"},
                    status="approved",
                )
            )
            if chapter_key == "odyssey-04":
                session.add(
                    FairyTaleCharacterDesignSheet(
                        sheet_id=f"{chapter_key}-cyclops-default",
                        visual_version_id=visual_version_id,
                        character_id="cyclops",
                        form_key="default",
                        is_recurring=True,
                        design_spec_json={},
                        asset_ids_json={"sheet": f"{chapter_key}-cyclops-sheet"},
                        status="approved",
                    )
                )
            else:
                session.add(
                    FairyTaleCharacterDesignSheet(
                        sheet_id=f"{chapter_key}-odysseus-palace",
                        visual_version_id=visual_version_id,
                        character_id="odysseus",
                        form_key="palace",
                        is_recurring=True,
                        design_spec_json={},
                        asset_ids_json={"sheet": f"{chapter_key}-odysseus-palace-sheet"},
                        status="approved",
                    )
                )
                session.add(
                    FairyTaleCharacterDesignSheet(
                        sheet_id=f"{chapter_key}-penelope-default",
                        visual_version_id=visual_version_id,
                        character_id="penelope",
                        form_key="default",
                        is_recurring=True,
                        design_spec_json={},
                        asset_ids_json={"sheet": f"{chapter_key}-penelope-sheet"},
                        status="approved",
                    )
                )
        session.commit()

    runner = WorkbenchTaskRunner(settings=Settings(database_url=database_url))
    captured_payloads: list[dict] = []

    def fake_submit(**kwargs):
        captured_payloads.append(dict(kwargs["input_payload"]))
        return {"task_id": f"task-{len(captured_payloads)}", "task_type": kwargs["task_type"]}

    monkeypatch.setattr(runner, "_submit", fake_submit)

    runner.submit_series_chapter_production(series_id=series_id, chapter_key="odyssey-04")
    runner.submit_series_chapter_production(series_id=series_id, chapter_key="odyssey-04")
    runner.submit_series_chapter_production(series_id=series_id, chapter_key="odyssey-12")

    first_variant = captured_payloads[0]["delivery_variant_id"]
    second_variant = captured_payloads[1]["delivery_variant_id"]
    third_variant = captured_payloads[2]["delivery_variant_id"]

    assert first_variant == second_variant
    assert third_variant != first_variant

    with Session(engine) as session:
        variants = {
            row.delivery_variant_id: dict(row.asset_reuse_policy_json or {})
            for row in session.query(PicturebookDeliveryVariant).order_by(PicturebookDeliveryVariant.id.asc()).all()
        }
    assert variants[first_variant]["chapter_run_id"] == captured_payloads[0]["chapter_run_id"]
    assert variants[third_variant]["chapter_run_id"] == captured_payloads[2]["chapter_run_id"]


def test_comic_image_stage_error_maps_summary_details() -> None:
    summary = {
        "images": {
            "generated": 0,
            "skipped": 0,
            "failed_pages": [1],
            "failed_page_details": [{"comic_page_id": "page-1", "page_no": 1, "error": "provider timeout"}],
        }
    }
    code, message, payload = _map_error(
        PicturebookStageError("第 2 集图片阶段失败：成功 0，失败 1，跳过 0。", summary=summary)
    )

    assert code == "picturebook_stage_failed"
    assert "第 2 集图片阶段失败" in message
    assert payload["summary"]["images"]["failed_page_details"][0]["error"] == "provider timeout"


def test_comic_episode_image_partial_failure_keeps_generated_assets_and_stops_pipeline(tmp_path, monkeypatch) -> None:
    db_path = tmp_path / "app.db"
    database_url = f"sqlite+pysqlite:///{db_path}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            PicturebookProject(
                project_id="project", title="青蛙王子", target_word="", generation_mode="fairy_tale_comic_v2"
            )
        )
        session.add(
            StoryAdaptationRecord(
                adaptation_id="adaptation",
                project_id="project",
                version=1,
                status="confirmed",
                plan_hash="hash",
                is_current=True,
            )
        )
        session.add(
            StoryEpisodeRecord(
                episode_id="episode",
                adaptation_id="adaptation",
                episode_no=2,
                title="第二集",
                start_story_beat_id="",
                end_story_beat_id="",
                summary="",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=[],
                ending_type="phase_resolution",
                is_final_episode=False,
                estimated_cost_json={},
                episode_hash="ep-hash",
                status="confirmed",
            )
        )
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        create_workbench_task(
            session,
            task_id="task",
            task_type="fairy_tale_comic_episode_pipeline",
            input_payload={"project_id": "project", "generation_mode": "fairy_tale_comic_v2"},
            input_summary={},
        )
        session.commit()

    def fake_images(session, **kwargs):
        session.add(
            PicturebookAsset(
                asset_id="generated-image",
                project_id="project",
                page_id=None,
                asset_type="image",
                path=str(tmp_path / "page.png"),
                asset_metadata={"renderer": "fairy_tale_comic_media_v1"},
            )
        )
        return {
            "generated": 1,
            "skipped": 0,
            "failed_pages": [3],
            "failed_page_details": [{"comic_page_id": "page-3", "page_no": 3, "error": "provider timeout"}],
            "asset_ids": ["generated-image"],
        }

    tts_called = False

    def fake_tts(*args, **kwargs):
        nonlocal tts_called
        tts_called = True
        return {"generated": 0, "skipped": 0, "failed_segments": [], "asset_ids": []}

    monkeypatch.setattr(
        "taletoon.workbench.picturebook_support._validate_picturebook_project_ready", lambda *args, **kwargs: None
    )
    monkeypatch.setattr("taletoon.picturebook.comic_page_image_service.generate_comic_page_images", fake_images)
    monkeypatch.setattr("taletoon.picturebook.comic_segment_tts_service.generate_comic_segment_tts", fake_tts)

    runner = WorkbenchTaskRunner(settings=Settings(database_url=database_url))
    runner._run_fairy_tale_comic_episode_pipeline(
        "task",
        project_id="project",
        adaptation_id="adaptation",
        visual_version_id="visual",
        episode_id="episode",
        episode_no=2,
        voice="alloy",
        speed=0.85,
        subtitle_mode="bilingual_burned_in",
        bgm_asset_path=None,
        voice_volume=1.0,
        bgm_volume=0.18,
        regenerate=False,
    )

    with Session(engine) as session:
        task = session.query(WorkbenchTask).filter_by(task_id="task").one()
        assert task.status == "succeeded"
        assert task.result_payload["outcome"] == "partial_success"
        assert task.result_payload["images"]["failed_page_details"][0]["error"] == "provider timeout"
        assert task.warnings[0]["failed_pages"] == [3]
        assert session.query(PicturebookAsset).filter_by(asset_id="generated-image").one()
    assert tts_called is False


def test_comic_episode_all_image_failures_commit_raw_audit_before_stage_error(tmp_path, monkeypatch) -> None:
    db_path = tmp_path / "app.db"
    database_url = f"sqlite+pysqlite:///{db_path}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            PicturebookProject(
                project_id="project", title="青蛙王子", target_word="", generation_mode="fairy_tale_comic_v2"
            )
        )
        session.add(
            StoryAdaptationRecord(
                adaptation_id="adaptation",
                project_id="project",
                version=1,
                status="confirmed",
                plan_hash="hash",
                is_current=True,
            )
        )
        session.add(
            StoryEpisodeRecord(
                episode_id="episode",
                adaptation_id="adaptation",
                episode_no=2,
                title="第二集",
                start_story_beat_id="",
                end_story_beat_id="",
                summary="",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=[],
                ending_type="phase_resolution",
                is_final_episode=False,
                estimated_cost_json={},
                episode_hash="ep-hash",
                status="confirmed",
            )
        )
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        create_workbench_task(
            session, task_id="task", task_type="fairy_tale_comic_episode_pipeline", input_payload={}, input_summary={}
        )
        session.commit()

    def fake_images(session, **kwargs):
        session.add(
            PicturebookAsset(
                asset_id="failed-raw-image",
                project_id="project",
                page_id=None,
                asset_type="raw_image",
                path=str(tmp_path / "raw.png"),
                asset_metadata={"audit_status": "failed", "audit_code": "image_aspect_ratio_mismatch"},
            )
        )
        return {
            "generated": 0,
            "skipped": 0,
            "failed_pages": [1],
            "failed_page_details": [
                {
                    "comic_page_id": "page-1",
                    "page_no": 1,
                    "code": "image_aspect_ratio_mismatch",
                    "error": "image_aspect_ratio_mismatch",
                }
            ],
            "asset_ids": [],
        }

    monkeypatch.setattr(
        "taletoon.workbench.picturebook_support._validate_picturebook_project_ready", lambda *args, **kwargs: None
    )
    monkeypatch.setattr("taletoon.picturebook.comic_page_image_service.generate_comic_page_images", fake_images)
    runner = WorkbenchTaskRunner(settings=Settings(database_url=database_url))

    with pytest.raises(PicturebookStageError):
        runner._run_fairy_tale_comic_episode_pipeline(
            "task",
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_id="episode",
            episode_no=2,
            voice="alloy",
            speed=0.85,
            subtitle_mode="bilingual_burned_in",
            bgm_asset_path=None,
            voice_volume=1.0,
            bgm_volume=0.18,
            regenerate=False,
        )

    with Session(engine) as session:
        raw = session.query(PicturebookAsset).filter_by(asset_id="failed-raw-image").one()
        assert raw.asset_metadata["audit_status"] == "failed"
        assert raw.asset_metadata["audit_code"] == "image_aspect_ratio_mismatch"


def test_comic_episode_legacy_unverified_pages_block_downstream_media(tmp_path, monkeypatch) -> None:
    db_path = tmp_path / "app.db"
    database_url = f"sqlite+pysqlite:///{db_path}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            PicturebookProject(
                project_id="project", title="青蛙王子", target_word="", generation_mode="fairy_tale_comic_v2"
            )
        )
        session.add(
            StoryAdaptationRecord(
                adaptation_id="adaptation",
                project_id="project",
                version=1,
                status="confirmed",
                plan_hash="hash",
                is_current=True,
            )
        )
        session.add(
            StoryEpisodeRecord(
                episode_id="episode",
                adaptation_id="adaptation",
                episode_no=2,
                title="第二集",
                start_story_beat_id="",
                end_story_beat_id="",
                summary="",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=[],
                ending_type="phase_resolution",
                is_final_episode=False,
                estimated_cost_json={},
                episode_hash="ep-hash",
                status="confirmed",
            )
        )
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        create_workbench_task(
            session, task_id="task", task_type="fairy_tale_comic_episode_pipeline", input_payload={}, input_summary={}
        )
        session.commit()

    def fake_images(session, **kwargs):
        return {
            "generated": 0,
            "skipped": 1,
            "failed_pages": [],
            "failed_page_details": [],
            "asset_ids": [],
            "legacy_unverified_pages": ["legacy-page"],
        }

    tts_called = False
    compose_called = False

    def fake_tts(*args, **kwargs):
        nonlocal tts_called
        tts_called = True
        return {"generated": 0, "skipped": 0, "failed_segments": [], "asset_ids": []}

    def fake_compose(*args, **kwargs):
        nonlocal compose_called
        compose_called = True
        return {"video_path": "unused.mp4"}

    monkeypatch.setattr(
        "taletoon.workbench.picturebook_support._validate_picturebook_project_ready", lambda *args, **kwargs: None
    )
    monkeypatch.setattr("taletoon.picturebook.comic_page_image_service.generate_comic_page_images", fake_images)
    monkeypatch.setattr("taletoon.picturebook.comic_segment_tts_service.generate_comic_segment_tts", fake_tts)
    monkeypatch.setattr("taletoon.picturebook.comic_panel_video_composer.compose_comic_episode_video", fake_compose)
    runner = WorkbenchTaskRunner(settings=Settings(database_url=database_url))

    runner._run_fairy_tale_comic_episode_pipeline(
        "task",
        project_id="project",
        adaptation_id="adaptation",
        visual_version_id="visual",
        episode_id="episode",
        episode_no=2,
        voice="alloy",
        speed=0.85,
        subtitle_mode="bilingual_burned_in",
        bgm_asset_path=None,
        voice_volume=1.0,
        bgm_volume=0.18,
        regenerate=False,
    )

    with Session(engine) as session:
        task = session.query(WorkbenchTask).filter_by(task_id="task").one()
        assert task.status == "succeeded"
        assert task.result_payload["outcome"] == "compatibility_blocked"
        assert task.result_payload["images"]["legacy_unverified_pages"] == ["legacy-page"]
        assert task.warnings[0]["error_code"] == "legacy_unverified_pages"
        assert task.warnings[0]["action"] == "regenerate_legacy_pages"
    assert tts_called is False
    assert compose_called is False
