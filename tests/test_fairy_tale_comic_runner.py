from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from taletoon.config import Settings
from taletoon.db.base import Base
import taletoon.db.models  # noqa: F401
from taletoon.db.models import (
    FairyTaleCharacterDesignSheet,
    FairyTaleVisualVersion,
    PicturebookDeliveryVariant,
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
