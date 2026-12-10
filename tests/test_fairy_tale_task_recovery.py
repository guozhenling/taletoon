from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import sqlite3
import threading

from sqlalchemy import create_engine, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from taletoon.config import Settings
from taletoon.db.base import Base
from taletoon.db.models import (
    FairyTaleCharacterDesignSheet,
    FairyTaleComicPage,
    FairyTaleComicPanel,
    FairyTaleNarrativeSegment,
    FairyTaleVisualVersion,
    PicturebookProductionNode,
    PicturebookProject,
    StoryAdaptationRecord,
    StoryEpisodeRecord,
    WorkbenchTask,
)
from taletoon.db.session import session_scope
from taletoon.db.workbench_repositories import (
    create_workbench_task,
    request_workbench_task_cancel,
    update_workbench_task,
)
from taletoon.image_generation.client import ImageGenerationError, _mapped_http_error
from taletoon.multimodal.client import MultimodalError
from taletoon.picturebook.production_graph import build_episode_graph
from taletoon.picturebook.production_models import ProductionNode, normalize_delivery_config
from taletoon.picturebook.production_repositories import (
    create_delivery_variant,
    create_or_get_node,
    mark_node_running,
    mark_node_succeeded,
)
from taletoon.picturebook.tts_client import TtsGenerationError
from taletoon.workbench.errors import _is_retryable_production_error
from taletoon.workbench.runner import WorkbenchTaskRunner
from taletoon.workbench.task_store import _run_with_sqlite_lock_retry


def _create_runner(tmp_path) -> tuple[str, WorkbenchTaskRunner]:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'task-recovery.db'}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    return database_url, WorkbenchTaskRunner(settings=Settings(database_url=database_url))


def _create_task(
    session: Session,
    *,
    task_id: str,
    delivery_variant_id: str,
    project_id: str = "project-1",
    episode_no: int | None = 1,
) -> None:
    create_workbench_task(
        session,
        task_id=task_id,
        task_type="picturebook_production_job",
        input_payload={
            "project_id": project_id,
            "generation_mode": "fairy_tale_comic_v2",
            "delivery_variant_id": delivery_variant_id,
            "variant_id": delivery_variant_id,
            "episode_no": episode_no,
            "production_scope": "full_story" if episode_no is None else "episode",
        },
        input_summary={
            "project_id": project_id,
            "generation_mode": "fairy_tale_comic_v2",
            "delivery_variant_id": delivery_variant_id,
            "variant_id": delivery_variant_id,
            "episode_no": episode_no,
            "production_scope": "full_story" if episode_no is None else "episode",
        },
    )


def _create_variant(session: Session, *, project_id: str = "project-1") -> str:
    variant = create_delivery_variant(
        session,
        project_id=project_id,
        base_variant_id=None,
        language="en",
        config=normalize_delivery_config(
            "en",
            {
                "image_concurrency": 1,
                "tts_concurrency": 1,
            },
        ),
    )
    session.flush()
    return variant.delivery_variant_id


def _seed_autonomous_story_fixture(session: Session) -> tuple[str, str]:
    session.add(
        PicturebookProject(
            project_id="project-1",
            title="Three Little Pigs",
            target_word="",
            age_range="3-5",
            template_id="fairy_tale_comic_v2",
            generation_mode="fairy_tale_comic_v2",
            project_kind="fairy_tale_comic_v2",
            aspect_ratio="16:9",
            status="draft",
        )
    )
    session.add(
        StoryAdaptationRecord(
            adaptation_id="adaptation-1",
            project_id="project-1",
            version=1,
            status="confirmed",
            is_current=True,
            story_quality_contract_version="fairy_tale_v3",
            plan_hash="plan-hash-1",
            quality_result_json={"blocked": False, "issues": []},
        )
    )
    session.add(
        StoryEpisodeRecord(
            episode_id="episode-1",
            adaptation_id="adaptation-1",
            episode_no=1,
            title="Episode One",
            start_story_beat_id="beat-1",
            end_story_beat_id="beat-2",
            summary="Episode one summary",
            opening_state_json={},
            closing_state_json={},
            narrative_beat_ids_json=["nb-1", "nb-2"],
            ending_type="phase_resolution",
            is_final_episode=False,
            estimated_cost_json={},
            episode_hash="episode-hash-1",
            status="confirmed",
        )
    )
    session.add(
        FairyTaleVisualVersion(
            visual_version_id="visual-1",
            project_id="project-1",
            adaptation_id="adaptation-1",
            version_no=1,
            style_preset="storybook_comic_v1",
            status="approved",
            design_spec_json={"style": "storybook comic"},
        )
    )
    session.add(
        FairyTaleCharacterDesignSheet(
            sheet_id="sheet-1",
            visual_version_id="visual-1",
            character_id="pig-1",
            form_key="default",
            is_recurring=True,
            design_spec_json={"silhouette": "round"},
            asset_ids_json={"front": "asset-sheet-1"},
            status="approved",
        )
    )
    session.add_all(
        [
            FairyTaleComicPage(
                comic_page_id="page-1",
                episode_id="episode-1",
                visual_version_id="visual-1",
                page_no=1,
                layout_template="landscape_quad_v2",
                canvas_aspect_ratio="16:9",
                panel_aspect_ratio="16:9",
                reference_asset_ids_json=["asset-sheet-1"],
                status="confirmed",
            ),
            FairyTaleComicPage(
                comic_page_id="page-2",
                episode_id="episode-1",
                visual_version_id="visual-1",
                page_no=2,
                layout_template="landscape_quad_v2",
                canvas_aspect_ratio="16:9",
                panel_aspect_ratio="16:9",
                reference_asset_ids_json=["asset-sheet-1"],
                status="confirmed",
            ),
        ]
    )
    session.add_all(
        [
            FairyTaleComicPanel(
                panel_id="panel-1",
                comic_page_id="page-1",
                panel_no=1,
                crop_rect_json={"x": 0, "y": 0, "w": 0.5, "h": 0.5},
                character_ids_json=["pig-1"],
                action="Pig one leaves home",
                state_snapshot_json={},
            ),
            FairyTaleComicPanel(
                panel_id="panel-2",
                comic_page_id="page-2",
                panel_no=1,
                crop_rect_json={"x": 0, "y": 0, "w": 0.5, "h": 0.5},
                character_ids_json=["pig-1"],
                action="Pig one builds the second scene",
                state_snapshot_json={},
            ),
        ]
    )
    session.add_all(
        [
            FairyTaleNarrativeSegment(
                segment_id="segment-1",
                panel_id="panel-1",
                segment_no=1,
                source_segment_id="source-segment-1",
                intentional_repeat=False,
                subtitle_en="Pig one leaves home.",
                subtitle_zh="第一只小猪离开家。",
                tts_text_en="Pig one leaves home.",
                duration_ms=1800,
                subtitle_layout_json={"cues": [{"cue_id": "cue-1"}]},
            ),
            FairyTaleNarrativeSegment(
                segment_id="segment-2",
                panel_id="panel-2",
                segment_no=1,
                source_segment_id="source-segment-2",
                intentional_repeat=False,
                subtitle_en="Pig one builds the second scene.",
                subtitle_zh="第一只小猪搭起第二幕。",
                tts_text_en="Pig one builds the second scene.",
                duration_ms=2000,
                subtitle_layout_json={"cues": [{"cue_id": "cue-2"}]},
            ),
        ]
    )
    variant_id = _create_variant(session, project_id="project-1")
    session.flush()
    return "project-1", variant_id


def _seed_production_job_nodes(
    session: Session,
    *,
    task_id: str,
    project_id: str,
    variant_id: str,
    episode_no: int = 1,
) -> None:
    for node in build_episode_graph(session, project_id, variant_id, episode_no):
        create_or_get_node(session, task_id, node)


def _run_job_via_worker(runner: WorkbenchTaskRunner, task_id: str) -> None:
    completion_event = threading.Event()
    runner._worker_main(
        task_id,
        "picturebook_production_job",
        lambda job_task_id: runner.run_production_job(job_task_id, job_task_id),
        {},
        completion_event,
    )


def test_retry_classification_uses_existing_provider_error_mapping() -> None:
    http_503 = ImageGenerationError("HTTP 503 from image API: upstream unavailable")
    deterministic_400 = ImageGenerationError(
        _mapped_http_error(
            400,
            json.dumps({"error": {"message": "images endpoint requires an image model"}}),
        )
    )
    tts_http_503 = TtsGenerationError("HTTP 503 from TTS API: upstream unavailable")
    tts_http_400 = TtsGenerationError("HTTP 400 from TTS API: invalid voice preset")

    assert _is_retryable_production_error(TimeoutError("Image API request timed out.")) is True
    assert _is_retryable_production_error(http_503) is True
    assert _is_retryable_production_error(deterministic_400) is False
    assert _is_retryable_production_error(tts_http_503) is True
    assert _is_retryable_production_error(tts_http_400) is False
    assert _is_retryable_production_error(ValueError("storyboard_schema_invalid")) is False


def test_retry_classification_treats_malformed_mimo_response_as_transient() -> None:
    error = MultimodalError("Mimo response was not valid JSON: Expecting ',' delimiter: line 27 column 10")

    assert _is_retryable_production_error(error) is True


def test_sqlite_lock_retry_reopens_failure_persistence_operation() -> None:
    calls = 0
    sleeps: list[float] = []

    def persist() -> str:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OperationalError("UPDATE", {}, sqlite3.OperationalError("database is locked"))
        return "persisted"

    result = _run_with_sqlite_lock_retry(
        "sqlite+pysqlite:///work.db",
        persist,
        sleep=sleeps.append,
    )

    assert result == "persisted"
    assert calls == 2
    assert sleeps == [0.1]


def test_non_retryable_provider_error_pauses_parent_with_actionable_remediation(tmp_path) -> None:
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        variant_id = _create_variant(session)
        _create_task(session, task_id="job-1", delivery_variant_id=variant_id)
        create_or_get_node(
            session,
            "job-1",
            ProductionNode(
                node_key="subtitle_timeline:episode-1:en",
                node_type="subtitle_timeline",
                depends_on=(),
                idempotency_key="idem-subtitle-400",
                max_attempts=2,
            ),
        )

    runner._production_node_handlers = {
        "subtitle_timeline": lambda **_context: (_ for _ in ()).throw(
            ImageGenerationError(
                _mapped_http_error(
                    400,
                    json.dumps({"error": {"message": "images endpoint requires an image model"}}),
                )
            )
        )
    }

    _run_job_via_worker(runner, "job-1")

    task = runner.get_task("job-1")
    assert task is not None
    assert task["persisted_status"] == "paused"
    assert task["error_code"] == "production_job_paused"
    assert "subtitle_timeline:episode-1:en" in (task["error_message"] or "")
    assert "图片模型名称不正确" in (task["error_message"] or "")
    assert task["child_progress"]["failure_node_ids"] == ["subtitle_timeline:episode-1:en"]

    with session_scope(database_url) as session:
        node = session.execute(
            select(PicturebookProductionNode).where(
                PicturebookProductionNode.parent_task_id == "job-1",
                PicturebookProductionNode.node_key == "subtitle_timeline:episode-1:en",
            )
        ).scalar_one()
        assert node.status == "blocked"
        assert node.retryable is False
        assert node.attempt_no == 1
        assert "图片模型名称不正确" in (node.blocked_reason or "")


def test_retryable_failure_resumes_and_stops_at_snapshot_max_attempts(tmp_path) -> None:
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        variant_id = _create_variant(session)
        _create_task(session, task_id="job-1", delivery_variant_id=variant_id)
        node = create_or_get_node(
            session,
            "job-1",
            ProductionNode(
                node_key="tts_segment:episode-1:segment-1",
                node_type="tts_segment",
                depends_on=(),
                idempotency_key="idem-tts-max-attempts",
                max_attempts=2,
            ),
        )
        node.status = "retryable_failed"
        node.attempt_no = 1
        node.retryable = True
        node.blocked_reason = "temporary provider timeout"
        task = session.query(WorkbenchTask).filter_by(task_id="job-1").one()
        task.status = "paused"

    call_count = 0

    def retryable_timeout(**_context):
        nonlocal call_count
        call_count += 1
        raise TimeoutError("Image API request timed out.")

    runner._production_node_handlers = {
        "tts_segment": retryable_timeout,
    }

    _run_job_via_worker(runner, "job-1")

    assert call_count == 1
    task = runner.get_task("job-1")
    assert task is not None
    assert task["persisted_status"] == "paused"
    assert task["child_progress"]["counts"]["blocked"] == 1
    assert task["child_progress"]["retryable_node_ids"] == []

    with session_scope(database_url) as session:
        node = session.execute(
            select(PicturebookProductionNode).where(
                PicturebookProductionNode.parent_task_id == "job-1",
                PicturebookProductionNode.node_key == "tts_segment:episode-1:segment-1",
            )
        ).scalar_one()
        assert node.status == "blocked"
        assert node.retryable is False
        assert node.attempt_no == 2


def test_manual_retry_starts_new_batch_for_exhausted_failure_branch(tmp_path) -> None:
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        variant_id = _create_variant(session)
        _create_task(session, task_id="job-1", delivery_variant_id=variant_id)
        succeeded = create_or_get_node(
            session,
            "job-1",
            ProductionNode(
                node_key="page_image:episode-1:page-1",
                node_type="comic_page_image",
                idempotency_key="idem-page-1",
            ),
        )
        mark_node_running(session, succeeded, execution_attempt=1)
        mark_node_succeeded(session, succeeded, artifact_ids=["asset-page-1"], execution_attempt=1)
        exhausted = create_or_get_node(
            session,
            "job-1",
            ProductionNode(
                node_key="page_image:episode-1:page-2",
                node_type="comic_page_image",
                idempotency_key="idem-page-2",
                max_attempts=2,
            ),
        )
        exhausted.status = "blocked"
        exhausted.attempt_no = 2
        exhausted.retryable = False
        exhausted.blocked_reason = "Could not reach image API: broken pipe"
        downstream = create_or_get_node(
            session,
            "job-1",
            ProductionNode(
                node_key="video_compose:episode-1:en",
                node_type="video_compose",
                depends_on=(exhausted.node_key,),
                idempotency_key="idem-video-en",
            ),
        )
        downstream.status = "blocked"
        downstream.retryable = True
        downstream.blocked_reason = "waiting for upstream success"
        task = session.query(WorkbenchTask).filter_by(task_id="job-1").one()
        task.status = "paused"
        task.cancel_requested_at = datetime.now(UTC)

    started: list[str] = []
    runner._start_picturebook_production_thread = lambda task_id, **_kwargs: started.append(task_id)

    recovered = runner.retry_picturebook_production_job("job-1")

    assert recovered is not None
    assert started == ["job-1"]
    assert recovered["persisted_status"] == "running"
    assert recovered["cancel_requested_at"] is None
    with session_scope(database_url) as session:
        nodes = {
            node.node_key: node
            for node in session.query(PicturebookProductionNode).filter_by(parent_task_id="job-1").all()
        }
        assert nodes["page_image:episode-1:page-1"].status == "succeeded"
        assert nodes["page_image:episode-1:page-2"].status == "pending"
        assert nodes["page_image:episode-1:page-2"].attempt_no == 0
        assert nodes["page_image:episode-1:page-2"].retryable is False
        assert nodes["page_image:episode-1:page-2"].blocked_reason is None
        assert nodes["video_compose:episode-1:en"].status == "pending"
        assert nodes["video_compose:episode-1:en"].attempt_no == 0


def test_stale_recovery_preserves_succeeded_nodes_and_resumes_only_unfinished_nodes(tmp_path) -> None:
    database_url, _runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        project_id, variant_id = _seed_autonomous_story_fixture(session)
        _create_task(session, task_id="job-1", delivery_variant_id=variant_id, project_id=project_id)
        _seed_production_job_nodes(
            session,
            task_id="job-1",
            project_id=project_id,
            variant_id=variant_id,
        )

        image_nodes = (
            session.execute(
                select(PicturebookProductionNode)
                .where(PicturebookProductionNode.parent_task_id == "job-1")
                .where(PicturebookProductionNode.node_type == "comic_page_image")
                .order_by(PicturebookProductionNode.id.asc())
            )
            .scalars()
            .all()
        )
        for node in image_nodes:
            node.status = "running"
            mark_node_succeeded(session, node, artifact_ids=[f"asset-{node.node_key}"], execution_attempt=1)

        running_tts = session.execute(
            select(PicturebookProductionNode)
            .where(PicturebookProductionNode.parent_task_id == "job-1")
            .where(PicturebookProductionNode.node_key == "tts_segment:episode-1:segment-1")
        ).scalar_one()
        mark_node_running(session, running_tts, execution_attempt=1)

        task = session.query(WorkbenchTask).filter_by(task_id="job-1").one()
        task.status = "running"
        task.updated_at = datetime.now(UTC) - timedelta(minutes=30)

    recovered_runner = WorkbenchTaskRunner(settings=Settings(database_url=database_url))
    recovered_task = recovered_runner.get_task("job-1")

    assert recovered_task is not None
    assert recovered_task["persisted_status"] == "paused"
    assert recovered_task["error_code"] == "production_job_recovered"
    assert recovered_task["finished_at"] is None
    assert recovered_task["child_progress"]["counts"]["succeeded"] >= 4
    assert recovered_task["child_progress"]["retryable_node_ids"] == ["tts_segment:episode-1:segment-1"]

    with session_scope(database_url) as session:
        recovered_tts = session.execute(
            select(PicturebookProductionNode).where(
                PicturebookProductionNode.parent_task_id == "job-1",
                PicturebookProductionNode.node_key == "tts_segment:episode-1:segment-1",
            )
        ).scalar_one()
        pending_tts = session.execute(
            select(PicturebookProductionNode).where(
                PicturebookProductionNode.parent_task_id == "job-1",
                PicturebookProductionNode.node_key == "tts_segment:episode-1:segment-2",
            )
        ).scalar_one()
        image_statuses = session.execute(
            select(PicturebookProductionNode.node_key, PicturebookProductionNode.status)
            .where(PicturebookProductionNode.parent_task_id == "job-1")
            .where(PicturebookProductionNode.node_type == "comic_page_image")
            .order_by(PicturebookProductionNode.node_key.asc())
        ).all()

        assert recovered_tts.status == "retryable_failed"
        assert recovered_tts.retryable is True
        assert recovered_tts.attempt_no == 1
        assert pending_tts.status == "pending"
        assert image_statuses == [
            ("page_image:episode-1:page-1", "succeeded"),
            ("page_image:episode-1:page-2", "succeeded"),
        ]

    called: list[str] = []

    def success_handler(**context):
        called.append(str(context["node_key"]))
        return {"artifact_ids": [f"asset-{context['node_key']}"]}

    recovered_runner._production_node_handlers = {
        "cover_generation": success_handler,
        "channel_intro": success_handler,
        "comic_page_image": success_handler,
        "tts_segment": success_handler,
        "subtitle_timeline": success_handler,
        "video_compose": success_handler,
        "quality_check": success_handler,
    }

    _run_job_via_worker(recovered_runner, "job-1")

    resumed_task = recovered_runner.get_task("job-1")
    assert resumed_task is not None
    assert resumed_task["persisted_status"] == "succeeded"
    assert all(not node_key.startswith("page_image:") for node_key in called)
    assert sorted(called) == [
        "channel_intro:episode-1",
        "cover_generation:episode-1",
        "quality_check:episode-1:en",
        "subtitle_timeline:episode-1:en",
        "tts_segment:episode-1:segment-1",
        "tts_segment:episode-1:segment-2",
        "video_compose:episode-1:en",
    ]


def test_latest_task_read_recovers_additional_stale_production_jobs_after_task_specific_recovery(
    tmp_path,
) -> None:
    database_url, _runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        variant_id = _create_variant(session)
        for task_id, node_key in (
            ("job-1", "tts_segment:episode-1:segment-1"),
            ("job-2", "tts_segment:episode-1:segment-2"),
        ):
            _create_task(session, task_id=task_id, delivery_variant_id=variant_id)
            running_tts = create_or_get_node(
                session,
                task_id,
                ProductionNode(
                    node_key=node_key,
                    node_type="tts_segment",
                    depends_on=(),
                    idempotency_key=f"idem-{task_id}-tts",
                    max_attempts=2,
                ),
            )
            mark_node_running(session, running_tts, execution_attempt=1)

            task = session.query(WorkbenchTask).filter_by(task_id=task_id).one()
            task.status = "running"
            task.updated_at = datetime.now(UTC) - timedelta(minutes=30)

    recovered_runner = WorkbenchTaskRunner(settings=Settings(database_url=database_url))
    recovered_task = recovered_runner.get_task("job-1")
    assert recovered_task is not None
    assert recovered_task["persisted_status"] == "paused"
    assert recovered_task["error_code"] == "production_job_recovered"

    with session_scope(database_url) as session:
        second_task = session.query(WorkbenchTask).filter_by(task_id="job-2").one()
        assert second_task.status == "running"
        assert second_task.error_code is None

    latest_task = recovered_runner.get_latest_task()
    assert latest_task is not None
    assert latest_task["task_id"] == "job-2"
    assert latest_task["persisted_status"] == "paused"
    assert latest_task["error_code"] == "production_job_recovered"
    assert latest_task["finished_at"] is None
    assert latest_task["child_progress"]["retryable_node_ids"] == ["tts_segment:episode-1:segment-2"]

    with session_scope(database_url) as session:
        for task_id in ("job-1", "job-2"):
            task = session.query(WorkbenchTask).filter_by(task_id=task_id).one()
            assert task.status == "paused"
            assert task.error_code == "production_job_recovered"
            assert task.finished_at is None


def test_pause_checkpoint_stops_scheduling_later_nodes(tmp_path) -> None:
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        variant_id = _create_variant(session)
        _create_task(session, task_id="job-1", delivery_variant_id=variant_id)
        create_or_get_node(
            session,
            "job-1",
            ProductionNode(
                node_key="subtitle_timeline:episode-1:en",
                node_type="subtitle_timeline",
                depends_on=(),
                idempotency_key="idem-pause-1",
            ),
        )
        create_or_get_node(
            session,
            "job-1",
            ProductionNode(
                node_key="quality_check:episode-1:en",
                node_type="quality_check",
                depends_on=(),
                idempotency_key="idem-pause-2",
            ),
        )

    called: list[str] = []

    def pause_after_first(**context):
        called.append(str(context["node_key"]))
        if context["node_key"] == "subtitle_timeline:episode-1:en":
            with session_scope(database_url) as session:
                update_workbench_task(
                    session,
                    "job-1",
                    status="paused",
                    progress_message="等待人工确认后继续。",
                )
        return {"artifact_ids": [f"asset-{context['node_key']}"]}

    runner._production_node_handlers = {
        "subtitle_timeline": pause_after_first,
        "quality_check": pause_after_first,
    }

    _run_job_via_worker(runner, "job-1")

    task = runner.get_task("job-1")
    assert task is not None
    assert task["persisted_status"] == "paused"
    assert called == ["subtitle_timeline:episode-1:en"]

    with session_scope(database_url) as session:
        quality = session.execute(
            select(PicturebookProductionNode).where(
                PicturebookProductionNode.parent_task_id == "job-1",
                PicturebookProductionNode.node_key == "quality_check:episode-1:en",
            )
        ).scalar_one()
        assert quality.status == "pending"


def test_cancel_checkpoint_blocks_external_call_before_handler_runs(tmp_path, monkeypatch) -> None:
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        variant_id = _create_variant(session)
        _create_task(session, task_id="job-1", delivery_variant_id=variant_id)
        create_or_get_node(
            session,
            "job-1",
            ProductionNode(
                node_key="subtitle_timeline:episode-1:en",
                node_type="subtitle_timeline",
                depends_on=(),
                idempotency_key="idem-cancel-1",
            ),
        )

    called: list[str] = []
    original_checkpoint = getattr(runner, "_checkpoint_production_task", None)

    def cancel_before_external_call(task_id: str, *, phase: str) -> None:
        if phase == "before_external_call":
            with session_scope(database_url) as session:
                request_workbench_task_cancel(session, task_id)
        if original_checkpoint is not None:
            original_checkpoint(task_id, phase=phase)

    monkeypatch.setattr(runner, "_checkpoint_production_task", cancel_before_external_call, raising=False)

    def should_not_run(**context):
        called.append(str(context["node_key"]))
        return {"artifact_ids": [f"asset-{context['node_key']}"]}

    runner._production_node_handlers = {
        "subtitle_timeline": should_not_run,
    }

    _run_job_via_worker(runner, "job-1")

    task = runner.get_task("job-1")
    assert task is not None
    assert task["persisted_status"] == "cancelled"
    assert called == []
