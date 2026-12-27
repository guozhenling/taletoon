from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import threading
import time

import pytest
from sqlalchemy import create_engine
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
    WorkbenchTaskEvent,
)
from taletoon.db.session import session_scope
from taletoon.db.workbench_repositories import create_workbench_task
from taletoon.picturebook.fairy_tale_reporting import (
    record_fairy_tale_production_node_report,
    write_fairy_tale_outputs,
)
from taletoon.picturebook.fairy_tale_service import FairyTalePlanningError
from taletoon.picturebook.production_graph import build_episode_graph
from taletoon.picturebook.production_models import (
    ProductionConfigSnapshot,
    ProductionNode,
    normalize_delivery_config,
    normalize_fairy_tale_creative_settings,
)
from taletoon.picturebook.production_repositories import create_delivery_variant, create_or_get_node
from taletoon.picturebook.storage import write_project_file, write_project_text
from taletoon.workbench.errors import _is_retryable_production_error
from taletoon.workbench.runner import WorkbenchTaskRunner
from taletoon.workbench.serializers import serialize_workbench_task


def test_transient_storyboard_llm_failure_is_retryable() -> None:
    error = FairyTalePlanningError(
        "storyboard_llm_failed: LLM 请求失败：Server disconnected without sending a response.",
        code="storyboard_llm_failed",
    )

    assert _is_retryable_production_error(error) is True


def test_transient_gateway_story_plan_failure_is_retryable() -> None:
    error = RuntimeError("完整故事规划失败，未创建可生产的降级计划: LLM 请求失败：Server error '502 Bad Gateway'")

    assert _is_retryable_production_error(error) is True


def test_invalid_storyboard_schema_is_not_retryable() -> None:
    error = FairyTalePlanningError(
        "storyboard_schema_invalid: 自动分集响应无效",
        code="storyboard_schema_invalid",
    )

    assert _is_retryable_production_error(error) is False


def test_variant_scoped_tts_node_key_resolves_segment_id() -> None:
    runner = WorkbenchTaskRunner(settings=Settings(_env_file=None))

    assert runner._third_node_key_part("tts_segment:ep_01:variant_zh:segment_01") == "variant_zh:segment_01"
    assert runner._third_node_key_part("tts_segment:ep_01:segment_01:run:chapter_run_01") == "segment_01"


def _create_task(
    session: Session,
    *,
    task_id: str,
    task_type: str,
    input_payload: dict,
    input_summary: dict,
) -> None:
    create_workbench_task(
        session,
        task_id=task_id,
        task_type=task_type,
        input_payload=input_payload,
        input_summary=input_summary,
    )


def _create_runner(tmp_path) -> tuple[str, WorkbenchTaskRunner]:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'autonomous-runner.db'}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    return database_url, WorkbenchTaskRunner(settings=Settings(database_url=database_url))


def _seed_autonomous_story_fixture(
    session: Session,
    *,
    image_concurrency: int = 2,
    tts_concurrency: int = 2,
) -> tuple[str, str]:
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
            ending_type="final_resolution",
            is_final_episode=True,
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
    variant = create_delivery_variant(
        session,
        project_id="project-1",
        base_variant_id=None,
        language="en",
        config=normalize_delivery_config(
            "en",
            {
                "image_concurrency": image_concurrency,
                "tts_concurrency": tts_concurrency,
            },
        ),
    )
    session.flush()
    return "project-1", variant.delivery_variant_id


def _create_production_job_task(
    session: Session,
    *,
    task_id: str,
    project_id: str,
    variant_id: str,
    episode_no: int = 1,
) -> None:
    _create_task(
        session,
        task_id=task_id,
        task_type="picturebook_production_job",
        input_payload={
            "project_id": project_id,
            "generation_mode": "fairy_tale_comic_v2",
            "delivery_variant_id": variant_id,
            "episode_no": episode_no,
            "production_scope": "episode",
        },
        input_summary={
            "project_id": project_id,
            "generation_mode": "fairy_tale_comic_v2",
            "delivery_variant_id": variant_id,
            "episode_no": episode_no,
            "production_scope": "episode",
        },
    )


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


def test_runner_registers_default_media_node_handlers(tmp_path) -> None:
    _, runner = _create_runner(tmp_path)

    assert {
        "comic_page_image",
        "tts_segment",
        "subtitle_timeline",
        "video_compose",
        "quality_check",
    }.issubset(set(runner._production_node_handlers))


def test_autonomous_job_builds_bilingual_graph_without_manual_confirmation_nodes(tmp_path) -> None:
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        project_id, _ = _seed_autonomous_story_fixture(session)

    runner.register_production_node_handlers(
        {
            "cover_generation": lambda **context: {"artifact_ids": [f"cover-{context['node_key']}"]},
            "channel_intro": lambda **context: {"artifact_ids": [f"intro-{context['node_key']}"]},
            "comic_page_image": lambda **context: {"artifact_ids": [f"image-{context['node_key']}"]},
            "tts_segment": lambda **context: {"artifact_ids": [f"audio-{context['node_key']}"]},
            "subtitle_timeline": lambda **context: {"artifact_ids": [f"srt-{context['node_key']}"]},
            "video_compose": lambda **context: {"artifact_ids": [f"video-{context['node_key']}"]},
            "quality_check": lambda **context: {"artifact_ids": []},
        }
    )

    settings = normalize_fairy_tale_creative_settings({"pacing": "brisk"})
    result = runner.submit_fairy_tale_autonomous_job(
        project_id,
        "three_little_pigs",
        settings,
    )

    assert result["project_id"] == project_id
    assert result["settings_snapshot_hash"] == settings.config_hash
    assert runner.wait_for_completion(result["task_id"], timeout=60) is True
    with session_scope(database_url) as session:
        task = session.query(WorkbenchTask).filter_by(task_id=result["task_id"]).one()
        nodes = [
            {
                "delivery_variant_id": node.delivery_variant_id,
                "node_type": node.node_type,
            }
            for node in session.query(PicturebookProductionNode).filter_by(parent_task_id=result["task_id"]).all()
        ]
        task_status = task.status
        snapshot_hash = task.input_payload["settings_snapshot_hash"]

    assert task_status == "succeeded"
    assert snapshot_hash == settings.config_hash
    assert {node["delivery_variant_id"] for node in nodes}
    assert {node["node_type"] for node in nodes}.issuperset(
        {"story_plan", "tts_segment", "video_compose", "quality_check"}
    )
    assert {node["node_type"] for node in nodes}.isdisjoint(
        {"story_confirmation", "page_confirmation", "manual_confirmation"}
    )
    assert len([node for node in nodes if node["node_type"] == "quality_check"]) == 2
    assert len([node for node in nodes if node["node_type"] == "comic_page_image"]) == 2


def test_autonomous_quality_failure_pauses_and_resume_keeps_succeeded_media_nodes(tmp_path) -> None:
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        project_id, _ = _seed_autonomous_story_fixture(session)

    calls: list[str] = []
    quality_attempts = 0

    def media_handler(**context):
        calls.append(str(context["node_type"]))
        return {"artifact_ids": [f"asset-{context['node_key']}"]}

    def quality_handler(**context):
        nonlocal quality_attempts
        quality_attempts += 1
        if quality_attempts == 1:
            raise RuntimeError("quality gate rejected delivery")
        return {"artifact_ids": []}

    runner.register_production_node_handlers(
        {
            "cover_generation": media_handler,
            "channel_intro": media_handler,
            "comic_page_image": media_handler,
            "tts_segment": media_handler,
            "subtitle_timeline": media_handler,
            "video_compose": media_handler,
            "quality_check": quality_handler,
        }
    )
    settings = normalize_fairy_tale_creative_settings({})
    submitted = runner.submit_fairy_tale_autonomous_job(project_id, "three_little_pigs", settings)

    assert runner.wait_for_completion(submitted["task_id"], timeout=60) is True
    paused = runner.get_task(submitted["task_id"])
    assert paused is not None and paused["persisted_status"] == "paused"
    image_calls = calls.count("comic_page_image")
    audio_calls = calls.count("tts_segment")

    resumed = runner.resume_picturebook_production_job(submitted["task_id"])

    assert resumed is not None
    assert runner.wait_for_completion(submitted["task_id"], timeout=60) is True
    completed = runner.get_task(submitted["task_id"])
    assert completed is not None and completed["persisted_status"] == "succeeded"
    assert completed["input_summary"]["settings_snapshot_hash"] == settings.config_hash
    assert calls.count("comic_page_image") == image_calls
    assert calls.count("tts_segment") == audio_calls


def test_legacy_task_serialization_remains_compatible(tmp_path) -> None:
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        _create_task(
            session,
            task_id="legacy-task",
            task_type="daily_job",
            input_payload={"platforms": ["douyin"]},
            input_summary={"platforms": ["douyin"]},
        )

    task = runner.get_task("legacy-task")

    assert task is not None
    assert task["task_id"] == "legacy-task"
    assert task["task_type"] == "daily_job"
    assert task["status"] == "queued"
    assert task["input_summary"] == {"platforms": ["douyin"]}
    assert task["parent_task_id"] is None
    assert task["delivery_variant_id"] is None
    assert task["node_key"] is None
    assert task["node_type"] is None
    assert task["node_progress"] is None
    assert task["child_progress"] is None


def test_parent_task_serialization_aggregates_exact_node_counts_and_failures(tmp_path) -> None:
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        variant = create_delivery_variant(
            session,
            project_id="project-1",
            base_variant_id=None,
            language="en",
            config=normalize_delivery_config("en", {}),
        )
        _create_task(
            session,
            task_id="parent-task",
            task_type="picturebook_production_job",
            input_payload={"project_id": "project-1", "delivery_variant_id": variant.delivery_variant_id},
            input_summary={"project_id": "project-1", "delivery_variant_id": variant.delivery_variant_id},
        )

        story = create_or_get_node(
            session,
            "parent-task",
            ProductionNode(
                node_key="story_plan:adaptation-1",
                node_type="story_plan",
                idempotency_key="idem-story",
            ),
        )
        page_1 = create_or_get_node(
            session,
            "parent-task",
            ProductionNode(
                node_key="page_image:episode-1:page-1",
                node_type="comic_page_image",
                idempotency_key="idem-page-1",
            ),
        )
        page_2 = create_or_get_node(
            session,
            "parent-task",
            ProductionNode(
                node_key="page_image:episode-1:page-2",
                node_type="comic_page_image",
                idempotency_key="idem-page-2",
            ),
        )
        segment_1 = create_or_get_node(
            session,
            "parent-task",
            ProductionNode(
                node_key="tts_segment:episode-1:segment-1",
                node_type="tts_segment",
                idempotency_key="idem-segment-1",
                max_attempts=3,
            ),
        )
        segment_2 = create_or_get_node(
            session,
            "parent-task",
            ProductionNode(
                node_key="tts_segment:episode-1:segment-2",
                node_type="tts_segment",
                idempotency_key="idem-segment-2",
                max_attempts=2,
            ),
        )
        compose = create_or_get_node(
            session,
            "parent-task",
            ProductionNode(
                node_key="video_compose:episode-1:en",
                node_type="video_compose",
                idempotency_key="idem-compose",
            ),
        )

        story.status = "succeeded"
        story.progress_current = 1
        page_1.status = "running"
        page_2.status = "pending"
        segment_1.status = "retryable_failed"
        segment_1.attempt_no = 1
        segment_1.retryable = True
        segment_1.blocked_reason = "temporary provider timeout"
        segment_2.status = "blocked"
        segment_2.attempt_no = 2
        segment_2.retryable = False
        segment_2.blocked_reason = "quality gate failed"
        compose.status = "cancelled"

    task = runner.get_task("parent-task")

    assert task is not None
    assert task["parent_task_id"] is None
    assert task["delivery_variant_id"] is not None
    assert task["node_key"] is None
    counts = task["child_progress"]["counts"]
    assert counts["pending"] == 1
    assert counts["running"] == 1
    assert counts["succeeded"] == 1
    assert counts["retryable_failed"] == 1
    assert counts["blocked"] == 1
    assert counts["cancelled"] == 1
    assert counts["total"] == 6
    assert task["child_progress"]["by_type"]["comic_page_image"]["total"] == 2
    assert task["child_progress"]["by_type"]["tts_segment"]["total"] == 2
    assert task["child_progress"]["failure_node_ids"] == [
        "tts_segment:episode-1:segment-1",
        "tts_segment:episode-1:segment-2",
    ]
    assert task["child_progress"]["retryable_node_ids"] == ["tts_segment:episode-1:segment-1"]


def test_parent_task_serialization_scopes_child_progress_to_exact_job_when_variant_shared(tmp_path) -> None:
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        variant = create_delivery_variant(
            session,
            project_id="project-1",
            base_variant_id=None,
            language="en",
            config=normalize_delivery_config("en", {}),
        )
        _create_task(
            session,
            task_id="job-1",
            task_type="picturebook_production_job",
            input_payload={"delivery_variant_id": variant.delivery_variant_id},
            input_summary={"delivery_variant_id": variant.delivery_variant_id},
        )
        _create_task(
            session,
            task_id="job-2",
            task_type="picturebook_production_job",
            input_payload={"delivery_variant_id": variant.delivery_variant_id},
            input_summary={"delivery_variant_id": variant.delivery_variant_id},
        )

        job_1_running = create_or_get_node(
            session,
            "job-1",
            ProductionNode(
                node_key="page_image:episode-1:page-1",
                node_type="comic_page_image",
                idempotency_key="idem-job-1-page-1",
            ),
        )
        job_1_failed = create_or_get_node(
            session,
            "job-1",
            ProductionNode(
                node_key="tts_segment:episode-1:segment-1",
                node_type="tts_segment",
                idempotency_key="idem-job-1-segment-1",
            ),
        )
        job_2_failed = create_or_get_node(
            session,
            "job-2",
            ProductionNode(
                node_key="page_image:episode-2:page-2",
                node_type="comic_page_image",
                idempotency_key="idem-job-2-page-2",
            ),
        )

        job_1_running.status = "running"
        job_1_failed.status = "retryable_failed"
        job_1_failed.retryable = True
        job_2_failed.status = "blocked"
        job_2_failed.retryable = False

    task = runner.get_task("job-1")

    assert task is not None
    counts = task["child_progress"]["counts"]
    assert counts["total"] == 2
    assert counts["running"] == 1
    assert counts["retryable_failed"] == 1
    assert counts["blocked"] == 0
    assert task["child_progress"]["failure_node_ids"] == [
        "tts_segment:episode-1:segment-1",
    ]
    assert task["child_progress"]["retryable_node_ids"] == [
        "tts_segment:episode-1:segment-1",
    ]


def test_parent_task_serialization_does_not_fallback_to_variant_nodes_for_new_metadata_rich_jobs(
    tmp_path,
) -> None:
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        variant = create_delivery_variant(
            session,
            project_id="project-1",
            base_variant_id=None,
            language="en",
            config=normalize_delivery_config("en", {}),
        )
        variant_id = variant.delivery_variant_id
        _create_task(
            session,
            task_id="older-parent",
            task_type="picturebook_production_job",
            input_payload={"delivery_variant_id": variant_id},
            input_summary={"delivery_variant_id": variant_id},
        )
        _create_task(
            session,
            task_id="new-parent",
            task_type="picturebook_production_job",
            input_payload={
                "project_id": "project-1",
                "generation_mode": "fairy_tale_comic_v2",
                "delivery_variant_id": variant_id,
                "episode_id": "episode-2",
                "episode_no": 2,
                "production_scope": "episode",
            },
            input_summary={
                "project_id": "project-1",
                "generation_mode": "fairy_tale_comic_v2",
                "delivery_variant_id": variant_id,
                "episode_id": "episode-2",
                "episode_no": 2,
                "production_scope": "episode",
            },
        )

        older_parent_node = create_or_get_node(
            session,
            "older-parent",
            ProductionNode(
                node_key="page_image:episode-1:page-1",
                node_type="comic_page_image",
                idempotency_key="idem-older-parent-page-1",
            ),
        )
        older_parent_node.status = "running"

    task = runner.get_task("new-parent")

    assert task is not None
    assert task["delivery_variant_id"] == variant_id
    assert task["child_progress"] is None


def test_parent_task_serialization_preserves_variant_fallback_for_legacy_flat_tasks(tmp_path) -> None:
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        variant = create_delivery_variant(
            session,
            project_id="project-1",
            base_variant_id=None,
            language="en",
            config=normalize_delivery_config("en", {}),
        )
        variant_id = variant.delivery_variant_id
        _create_task(
            session,
            task_id="canonical-parent",
            task_type="picturebook_production_job",
            input_payload={
                "project_id": "project-1",
                "generation_mode": "fairy_tale_comic_v2",
                "delivery_variant_id": variant_id,
                "episode_id": "episode-1",
                "episode_no": 1,
                "production_scope": "episode",
            },
            input_summary={
                "project_id": "project-1",
                "generation_mode": "fairy_tale_comic_v2",
                "delivery_variant_id": variant_id,
                "episode_id": "episode-1",
                "episode_no": 1,
                "production_scope": "episode",
            },
        )
        _create_task(
            session,
            task_id="legacy-parent",
            task_type="picturebook_production_job",
            input_payload={"delivery_variant_id": variant_id},
            input_summary={"delivery_variant_id": variant_id},
        )

        canonical_node = create_or_get_node(
            session,
            "canonical-parent",
            ProductionNode(
                node_key="page_image:episode-1:page-1",
                node_type="comic_page_image",
                idempotency_key="idem-canonical-parent-page-1",
            ),
        )
        canonical_node.status = "running"

    task = runner.get_task("legacy-parent")

    assert task is not None
    assert task["child_progress"] is not None
    counts = task["child_progress"]["counts"]
    assert counts["total"] == 1
    assert counts["running"] == 1


def test_child_task_serialization_resolves_parent_and_node_summary(tmp_path) -> None:
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        variant = create_delivery_variant(
            session,
            project_id="project-1",
            base_variant_id=None,
            language="en",
            config=normalize_delivery_config("en", {}),
        )
        _create_task(
            session,
            task_id="parent-task",
            task_type="picturebook_production_job",
            input_payload={"delivery_variant_id": variant.delivery_variant_id},
            input_summary={"delivery_variant_id": variant.delivery_variant_id},
        )
        node = create_or_get_node(
            session,
            "parent-task",
            ProductionNode(
                node_key="tts_segment:episode-1:segment-2",
                node_type="tts_segment",
                idempotency_key="idem-segment-2",
                max_attempts=3,
            ),
        )
        node.status = "retryable_failed"
        node.attempt_no = 1
        node.retryable = True
        node.blocked_reason = "temporary provider timeout"
        _create_task(
            session,
            task_id="child-task",
            task_type="fairy_tale_autonomous_node",
            input_payload={
                "parent_task_id": "parent-task",
                "delivery_variant_id": variant.delivery_variant_id,
                "node_key": "tts_segment:episode-1:segment-2",
            },
            input_summary={"node_key": "tts_segment:episode-1:segment-2"},
        )

    task = runner.get_task("child-task")

    assert task is not None
    assert task["parent_task_id"] == "parent-task"
    assert task["delivery_variant_id"] is not None
    assert task["node_key"] == "tts_segment:episode-1:segment-2"
    assert task["node_type"] == "tts_segment"
    assert task["node_progress"] == {
        "status": "retryable_failed",
        "current": 0,
        "total": 1,
        "attempt": 1,
        "max_attempts": 3,
        "retryable": True,
        "blocked_reason": "temporary provider timeout",
    }
    assert task["child_progress"] is None


def test_serialize_workbench_task_uses_bound_session_for_progress_resolution(tmp_path) -> None:
    database_url, _ = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        variant = create_delivery_variant(
            session,
            project_id="project-1",
            base_variant_id=None,
            language="en",
            config=normalize_delivery_config("en", {}),
        )
        _create_task(
            session,
            task_id="parent-task",
            task_type="picturebook_production_job",
            input_payload={"delivery_variant_id": variant.delivery_variant_id},
            input_summary={"delivery_variant_id": variant.delivery_variant_id},
        )
        node = create_or_get_node(
            session,
            "parent-task",
            ProductionNode(
                node_key="tts_segment:episode-1:segment-2",
                node_type="tts_segment",
                idempotency_key="idem-segment-2",
                max_attempts=3,
            ),
        )
        node.status = "retryable_failed"
        node.attempt_no = 1
        node.retryable = True
        node.blocked_reason = "temporary provider timeout"
        _create_task(
            session,
            task_id="child-task",
            task_type="fairy_tale_autonomous_node",
            input_payload={
                "parent_task_id": "parent-task",
                "delivery_variant_id": variant.delivery_variant_id,
                "node_key": "tts_segment:episode-1:segment-2",
            },
            input_summary={"node_key": "tts_segment:episode-1:segment-2"},
        )

        parent = session.query(WorkbenchTask).filter_by(task_id="parent-task").one()
        child = session.query(WorkbenchTask).filter_by(task_id="child-task").one()

        parent_payload = serialize_workbench_task(parent)
        child_payload = serialize_workbench_task(child)

    assert parent_payload["child_progress"]["counts"]["retryable_failed"] == 1
    assert child_payload["node_progress"] == {
        "status": "retryable_failed",
        "current": 0,
        "total": 1,
        "attempt": 1,
        "max_attempts": 3,
        "retryable": True,
        "blocked_reason": "temporary provider timeout",
    }


def test_progress_events_surface_node_identity_and_attempt_fields(tmp_path) -> None:
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        variant = create_delivery_variant(
            session,
            project_id="project-1",
            base_variant_id=None,
            language="en",
            config=normalize_delivery_config("en", {}),
        )
        _create_task(
            session,
            task_id="parent-task",
            task_type="picturebook_production_job",
            input_payload={"delivery_variant_id": variant.delivery_variant_id},
            input_summary={"delivery_variant_id": variant.delivery_variant_id},
        )
        create_or_get_node(
            session,
            "parent-task",
            ProductionNode(
                node_key="tts_segment:episode-1:segment-2",
                node_type="tts_segment",
                idempotency_key="idem-segment-2",
                max_attempts=3,
            ),
        )
        _create_task(
            session,
            task_id="child-task",
            task_type="fairy_tale_autonomous_node",
            input_payload={
                "parent_task_id": "parent-task",
                "delivery_variant_id": variant.delivery_variant_id,
                "node_key": "tts_segment:episode-1:segment-2",
            },
            input_summary={},
        )

    with session_scope(database_url) as session:
        progress = runner._make_progress(session, "child-task")
        progress(
            "analyzing",
            "info",
            "正在生成配音片段",
            {
                "current": 2,
                "total": 5,
                "attempt": 1,
                "retryable": True,
            },
        )

    events = runner.get_task_events("child-task")

    assert events is not None
    event = events[-1]
    assert event["task_id"] == "child-task"
    assert event["parent_task_id"] == "parent-task"
    assert event["delivery_variant_id"] is not None
    assert event["node_key"] == "tts_segment:episode-1:segment-2"
    assert event["node_type"] == "tts_segment"
    assert event["current"] == 2
    assert event["total"] == 5
    assert event["attempt"] == 1
    assert event["retryable"] is True


def test_submit_picturebook_production_job_runs_two_page_fixture_with_overlap_and_compose_gate(
    tmp_path,
) -> None:
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        project_id, variant_id = _seed_autonomous_story_fixture(session)

    # Local SQLite runs all persistence nodes in one ordered writer.
    calls: list[str] = []
    completed: set[str] = set()
    lock = threading.Lock()

    def media_handler(**context):
        node_key = str(context["node_key"])
        with lock:
            calls.append(node_key)
            completed.add(node_key)
        return {"artifact_ids": [f"asset-{node_key}"]}

    def subtitle_handler(**context):
        node_key = str(context["node_key"])
        with lock:
            calls.append(node_key)
            completed.add(node_key)
        return {"artifact_ids": [f"asset-{node_key}"]}

    def compose_handler(**context):
        required = {
            "page_image:episode-1:page-1",
            "page_image:episode-1:page-2",
            "tts_segment:episode-1:segment-1",
            "tts_segment:episode-1:segment-2",
            "subtitle_timeline:episode-1:en",
        }
        assert required.issubset(completed)
        node_key = str(context["node_key"])
        with lock:
            calls.append(node_key)
            completed.add(node_key)
        return {"artifact_ids": [f"asset-{node_key}"]}

    def quality_handler(**context):
        node_key = str(context["node_key"])
        with lock:
            calls.append(node_key)
            completed.add(node_key)
        return {"artifact_ids": [f"asset-{node_key}"]}

    runner._production_node_handlers = {
        "cover_generation": subtitle_handler,
        "channel_intro": subtitle_handler,
        "comic_page_image": media_handler,
        "tts_segment": media_handler,
        "subtitle_timeline": subtitle_handler,
        "video_compose": compose_handler,
        "quality_check": quality_handler,
    }

    task = runner.submit_picturebook_production_job(
        project_id=project_id,
        variant_id=variant_id,
        episode_no=1,
    )

    assert task["task_type"] == "picturebook_production_job"
    assert runner.wait_for_completion(task["task_id"], timeout=60) is True

    finished = runner.get_task(task["task_id"])
    assert finished is not None
    assert finished["status"] == "succeeded"
    assert finished["child_progress"]["counts"]["total"] == 11
    assert finished["child_progress"]["counts"]["succeeded"] == 11
    assert finished["child_progress"]["failure_node_ids"] == []
    assert set(calls) == {
        "cover_generation:episode-1",
        "channel_intro:episode-1",
        "page_image:episode-1:page-1",
        "page_image:episode-1:page-2",
        "tts_segment:episode-1:segment-1",
        "tts_segment:episode-1:segment-2",
        "subtitle_timeline:episode-1:en",
        "video_compose:episode-1:en",
        "quality_check:episode-1:en",
    }

    events = runner.get_task_events(task["task_id"])
    assert events is not None
    assert any(event["node_key"] == "page_image:episode-1:page-1" and event["attempt"] == 1 for event in events)
    assert any(event["node_key"] == "video_compose:episode-1:en" and event["current"] == 1 for event in events)


def test_submit_picturebook_production_job_uses_registered_handler_overrides_and_exports_variant_reports(
    tmp_path,
) -> None:
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        project_id, variant_id = _seed_autonomous_story_fixture(session)

    def image_handler(**context):
        node_key = str(context["node_key"])
        output = write_project_file(
            str(context["project_id"]),
            f"variants/{context['delivery_variant_id']}/ep01/images/{node_key.replace(':', '_')}.png",
            b"fake-image",
        )
        artifact_id = f"asset-{node_key}"
        with session_scope(database_url) as session:
            report = record_fairy_tale_production_node_report(
                session,
                delivery_variant_id=str(context["delivery_variant_id"]),
                episode_no=int(context["episode_no"] or 1),
                node_type=str(context["node_type"]),
                node_key=node_key,
                artifact_ids=[artifact_id],
                reused_asset_ids=["asset-sheet-1"],
                output_paths={"image": str(output.path)},
            )
        return {
            "status": report["status"],
            "artifact_ids": [artifact_id],
            "reused_asset_ids": ["asset-sheet-1"],
            "output_paths": {"image": str(output.path)},
            "report": report,
        }

    def tts_handler(**context):
        node_key = str(context["node_key"])
        output = write_project_file(
            str(context["project_id"]),
            f"variants/{context['delivery_variant_id']}/ep01/audio/{node_key.replace(':', '_')}.wav",
            b"fake-audio",
        )
        artifact_id = f"asset-{node_key}"
        with session_scope(database_url) as session:
            report = record_fairy_tale_production_node_report(
                session,
                delivery_variant_id=str(context["delivery_variant_id"]),
                episode_no=int(context["episode_no"] or 1),
                node_type=str(context["node_type"]),
                node_key=node_key,
                artifact_ids=[artifact_id],
                reused_asset_ids=[],
                output_paths={"audio": str(output.path)},
            )
        return {
            "status": report["status"],
            "artifact_ids": [artifact_id],
            "reused_asset_ids": [],
            "output_paths": {"audio": str(output.path)},
            "report": report,
        }

    def subtitle_handler(**context):
        subtitle = write_project_text(
            str(context["project_id"]),
            f"variants/{context['delivery_variant_id']}/ep01/subtitles/subtitles.srt",
            "1\n00:00:00,000 --> 00:00:01,000\nPig one leaves home.\n",
        )
        timeline = write_project_text(
            str(context["project_id"]),
            f"variants/{context['delivery_variant_id']}/ep01/video/timeline.json",
            json.dumps([{"segment_id": "segment-1", "start_ms": 0, "end_ms": 1000}], ensure_ascii=False),
        )
        with session_scope(database_url) as session:
            report = record_fairy_tale_production_node_report(
                session,
                delivery_variant_id=str(context["delivery_variant_id"]),
                episode_no=int(context["episode_no"] or 1),
                node_type="subtitle_timeline",
                artifact_ids=["asset-subtitle", "asset-timeline"],
                reused_asset_ids=[],
                output_paths={"subtitle": str(subtitle.path), "timeline": str(timeline.path)},
            )
        return {
            "status": report["status"],
            "artifact_ids": ["asset-subtitle", "asset-timeline"],
            "reused_asset_ids": [],
            "output_paths": {"subtitle": str(subtitle.path), "timeline": str(timeline.path)},
            "report": report,
        }

    def compose_handler(**context):
        output = write_project_file(
            str(context["project_id"]),
            f"variants/{context['delivery_variant_id']}/ep01/video/final.mp4",
            b"fake-video",
        )
        with session_scope(database_url) as session:
            report = record_fairy_tale_production_node_report(
                session,
                delivery_variant_id=str(context["delivery_variant_id"]),
                episode_no=int(context["episode_no"] or 1),
                node_type="video_compose",
                artifact_ids=["asset-video"],
                reused_asset_ids=["asset-sheet-1"],
                output_paths={"video": str(output.path)},
            )
        return {
            "status": report["status"],
            "artifact_ids": ["asset-video"],
            "reused_asset_ids": ["asset-sheet-1"],
            "output_paths": {"video": str(output.path)},
            "report": report,
        }

    def quality_handler(**context):
        with session_scope(database_url) as session:
            report = record_fairy_tale_production_node_report(
                session,
                delivery_variant_id=str(context["delivery_variant_id"]),
                episode_no=int(context["episode_no"] or 1),
                node_type="quality_check",
                node_key=str(context["node_key"]),
                artifact_ids=[],
                reused_asset_ids=["asset-sheet-1"],
                output_paths={},
            )
        return {"status": report["status"], "artifact_ids": [], "report": report}

    runner.register_production_node_handler("cover_generation", image_handler)
    runner.register_production_node_handler("channel_intro", image_handler)
    runner.register_production_node_handler("comic_page_image", image_handler)
    runner.register_production_node_handler("tts_segment", tts_handler)
    runner.register_production_node_handler("subtitle_timeline", subtitle_handler)
    runner.register_production_node_handler("video_compose", compose_handler)
    runner.register_production_node_handler("quality_check", quality_handler)

    task = runner.submit_picturebook_production_job(
        project_id=project_id,
        variant_id=variant_id,
        episode_no=1,
    )

    assert runner.wait_for_completion(task["task_id"], timeout=60) is True
    finished = runner.get_task(task["task_id"])
    assert finished is not None
    assert finished["status"] == "succeeded"

    with session_scope(database_url) as session:
        outputs = write_fairy_tale_outputs(
            session,
            project_id=project_id,
            adaptation_id="adaptation-1",
        )

    manifest = json.loads(Path(outputs["manifest_path"]).read_text(encoding="utf-8"))
    story_report = Path(outputs["story_report_path"]).read_text(encoding="utf-8")
    episode_report = Path(outputs["episode_report_paths"][1]).read_text(encoding="utf-8")

    assert manifest["delivery_variants"][variant_id]["language"] == "en"
    assert manifest["delivery_variants"][variant_id]["episodes"]["1"]["nodes"]["video_compose"]["reused_asset_ids"] == [
        "asset-sheet-1"
    ]
    assert manifest["delivery_variants"][variant_id]["episodes"]["1"]["nodes"]["tts_segment:episode-1:segment-1"][
        "output_paths"
    ]["audio"].endswith(".wav")
    assert variant_id in story_report
    assert "video_compose" in story_report
    assert "tts_segment:episode-1:segment-1" in episode_report
    assert "asset-sheet-1" in episode_report


def test_runner_loads_persisted_creative_snapshot_as_language_delivery_config(tmp_path) -> None:
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        project_id, _ = _seed_autonomous_story_fixture(session)
        variant = create_delivery_variant(
            session,
            project_id=project_id,
            base_variant_id=None,
            language="zh",
            config=normalize_fairy_tale_creative_settings(
                {
                    "english_voice": {"voice": "alloy", "speed": 0.9},
                    "chinese_voice": {"voice": "nova", "speed": 1.1},
                    "image_concurrency": 1,
                    "tts_concurrency": 2,
                }
            ),
        )

        loaded = runner._load_delivery_variant_snapshot(session, variant.delivery_variant_id)

        assert isinstance(loaded, ProductionConfigSnapshot)
        assert loaded.voice.voice == "nova"
        assert loaded.voice.speed == 1.1
        assert loaded.concurrency.image == 1
        assert variant.production_config_snapshot_json["english_voice"]["voice"] == "alloy"
        assert "voice" not in variant.production_config_snapshot_json


def test_schedule_runnable_nodes_respects_snapshot_concurrency_limits_and_image_gate(tmp_path) -> None:
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        project_id, variant_id = _seed_autonomous_story_fixture(
            session,
            image_concurrency=1,
            tts_concurrency=1,
        )
        _create_production_job_task(
            session,
            task_id="job-1",
            project_id=project_id,
            variant_id=variant_id,
        )
        _seed_production_job_nodes(
            session,
            task_id="job-1",
            project_id=project_id,
            variant_id=variant_id,
        )

    release_images = threading.Event()
    release_tts = threading.Event()
    image_started = threading.Event()
    tts_started = threading.Event()
    active_by_type = {"comic_page_image": 0, "tts_segment": 0}
    max_by_type = {"comic_page_image": 0, "tts_segment": 0}
    lock = threading.Lock()

    def limited_handler(**context):
        node_type = str(context["node_type"])
        with lock:
            active_by_type[node_type] += 1
            max_by_type[node_type] = max(max_by_type[node_type], active_by_type[node_type])
        if node_type == "comic_page_image":
            image_started.set()
            release_images.wait(timeout=60)
        else:
            tts_started.set()
            release_tts.wait(timeout=60)
        with lock:
            active_by_type[node_type] -= 1
        return {"artifact_ids": [f"asset-{context['node_key']}"]}

    runner._production_node_handlers = {
        "cover_generation": lambda **context: {"artifact_ids": [f"asset-{context['node_key']}"]},
        "channel_intro": lambda **context: {"artifact_ids": [f"asset-{context['node_key']}"]},
        "comic_page_image": limited_handler,
        "tts_segment": limited_handler,
    }

    thread = threading.Thread(target=runner.schedule_runnable_nodes, args=("job-1",))
    thread.start()
    assert image_started.wait(timeout=60) is True
    assert tts_started.is_set() is False
    release_images.set()
    thread.join(timeout=5.0)

    assert thread.is_alive() is False
    assert max_by_type["comic_page_image"] == 1

    tts_thread = threading.Thread(target=runner.schedule_runnable_nodes, args=("job-1",))
    tts_thread.start()
    assert tts_started.wait(timeout=60) is True
    release_tts.set()
    tts_thread.join(timeout=5.0)

    assert tts_thread.is_alive() is False
    assert max_by_type["tts_segment"] == 1


def _concurrency_probe(tmp_path, *, image_concurrency: int, tts_concurrency: int, wait_for_peer: bool = False):
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        project_id, variant_id = _seed_autonomous_story_fixture(
            session,
            image_concurrency=image_concurrency,
            tts_concurrency=tts_concurrency,
        )
        _create_production_job_task(session, task_id="job-1", project_id=project_id, variant_id=variant_id)
        _seed_production_job_nodes(session, task_id="job-1", project_id=project_id, variant_id=variant_id)

    active = 0
    max_active = 0
    lock = threading.Lock()
    overlapped = threading.Event()

    def slow_handler(**context):
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
            if active > 1:
                overlapped.set()
        # Stands in for minutes of waiting on a provider. The parallel probe waits
        # (bounded) for a second worker instead of guessing how slow the CI host is.
        if wait_for_peer:
            overlapped.wait(timeout=5)
        else:
            time.sleep(0.05)
        with lock:
            active -= 1
        return {"artifact_ids": [f"asset-{context['node_key']}"]}

    runner._production_node_handlers = {
        "cover_generation": lambda **context: {"artifact_ids": [f"asset-{context['node_key']}"]},
        "channel_intro": lambda **context: {"artifact_ids": [f"asset-{context['node_key']}"]},
        "comic_page_image": slow_handler,
        "tts_segment": slow_handler,
    }
    runner.schedule_runnable_nodes("job-1")
    with session_scope(database_url) as session:
        statuses = [
            node.status
            for node in session.query(PicturebookProductionNode).filter_by(parent_task_id="job-1").all()
            if node.node_type in {"comic_page_image", "tts_segment"}
        ]
    return max_active, statuses


def test_sqlite_runs_page_images_and_narration_in_parallel(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("IMAGE_CONCURRENCY", raising=False)
    monkeypatch.delenv("TTS_CONCURRENCY", raising=False)
    max_active, statuses = _concurrency_probe(tmp_path, image_concurrency=2, tts_concurrency=2, wait_for_peer=True)
    assert max_active > 1
    # One scheduling round runs what is ready; the rest waits on dependencies. Nothing may fail.
    assert "succeeded" in statuses and not {"retryable_failed", "blocked", "running"} & set(statuses)


def test_concurrency_one_restores_serial_production(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("IMAGE_CONCURRENCY", "1")
    monkeypatch.setenv("TTS_CONCURRENCY", "1")
    max_active, statuses = _concurrency_probe(tmp_path, image_concurrency=3, tts_concurrency=5)
    assert max_active == 1
    assert "succeeded" in statuses and not {"retryable_failed", "blocked", "running"} & set(statuses)


def test_resume_schedule_reexecutes_blocked_node_after_manual_remediation(tmp_path) -> None:
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        project_id, variant_id = _seed_autonomous_story_fixture(session)
        _create_production_job_task(
            session,
            task_id="job-1",
            project_id=project_id,
            variant_id=variant_id,
        )
        _seed_production_job_nodes(
            session,
            task_id="job-1",
            project_id=project_id,
            variant_id=variant_id,
        )
        blocked = (
            session.query(PicturebookProductionNode)
            .filter_by(
                parent_task_id="job-1",
                node_key="page_image:episode-1:page-1",
            )
            .one()
        )
        blocked.status = "blocked"
        blocked.attempt_no = 1
        blocked.retryable = False
        blocked.blocked_reason = "missing approved character reference"

    called: list[str] = []

    def image_handler(**context):
        called.append(str(context["node_key"]))
        return {"artifact_ids": [f"asset-{context['node_key']}"]}

    runner._production_node_handlers = {
        "cover_generation": image_handler,
        "channel_intro": image_handler,
        "comic_page_image": image_handler,
        "tts_segment": image_handler,
    }

    runner.schedule_runnable_nodes("job-1", include_retryable=True)

    assert "page_image:episode-1:page-1" in called
    with session_scope(database_url) as session:
        blocked = (
            session.query(PicturebookProductionNode)
            .filter_by(
                parent_task_id="job-1",
                node_key="page_image:episode-1:page-1",
            )
            .one()
        )
        assert blocked.status == "succeeded"
        assert blocked.attempt_no == 2


def test_resume_requeues_stale_running_nodes_left_by_a_paused_task(tmp_path, monkeypatch) -> None:
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        project_id, variant_id = _seed_autonomous_story_fixture(session)
        _create_production_job_task(
            session,
            task_id="job-1",
            project_id=project_id,
            variant_id=variant_id,
        )
        _seed_production_job_nodes(
            session,
            task_id="job-1",
            project_id=project_id,
            variant_id=variant_id,
        )
        task = session.query(WorkbenchTask).filter_by(task_id="job-1").one()
        task.status = "paused"
        task.updated_at = datetime.now(UTC) - timedelta(minutes=16)
        running = (
            session.query(PicturebookProductionNode)
            .filter_by(
                parent_task_id="job-1",
                node_key="page_image:episode-1:page-1",
            )
            .one()
        )
        running.status = "running"
        running.attempt_no = 1

    started: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        runner,
        "_start_picturebook_production_thread",
        lambda task_id, *, include_retryable=False: started.append((task_id, include_retryable)),
    )

    result = runner.resume_picturebook_production_job("job-1")

    assert result is not None
    assert started == [("job-1", True)]
    with session_scope(database_url) as session:
        running = (
            session.query(PicturebookProductionNode)
            .filter_by(
                parent_task_id="job-1",
                node_key="page_image:episode-1:page-1",
            )
            .one()
        )
        assert running.status == "retryable_failed"
        assert running.retryable is True
        assert "paused task" in (running.blocked_reason or "")


def test_default_tts_node_handler_surfaces_actionable_missing_runtime_configuration(
    tmp_path,
    monkeypatch,
) -> None:
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        project_id, variant_id = _seed_autonomous_story_fixture(session)
        _create_production_job_task(
            session,
            task_id="job-1",
            project_id=project_id,
            variant_id=variant_id,
        )
        node = create_or_get_node(
            session,
            "job-1",
            ProductionNode(
                node_key="tts_segment:episode-1:segment-1",
                node_type="tts_segment",
                idempotency_key="idem-tts-config-missing",
            ),
        )
        node_id = int(node.id)

    import taletoon.picturebook.tts_client as tts_client

    class _Config:
        api_key = ""
        base_url = "https://example.test"
        model_name = "tts-1"

    monkeypatch.setattr(
        tts_client,
        "resolve_provider_runtime_config",
        lambda _provider_type: _Config(),
    )

    runner._execute_production_node("job-1", node_id)

    task = runner.get_task("job-1")
    assert task is not None
    assert task["status"] == "paused"
    assert "TTS_API_KEY" in str(task["error_message"])
    assert "OPENAI_API_KEY" in str(task["error_message"])

    with session_scope(database_url) as session:
        persisted = session.get(PicturebookProductionNode, node_id)
        assert persisted is not None
        assert persisted.status == "blocked"
        assert persisted.retryable is False
        assert persisted.blocked_reason == ("TTS 模型缺少 API Key，请在 .env 配置 TTS_API_KEY 或 OPENAI_API_KEY。")


def test_execute_production_node_uses_repository_running_transition_and_persists_state(
    tmp_path,
    monkeypatch,
) -> None:
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        project_id, variant_id = _seed_autonomous_story_fixture(session)
        _create_production_job_task(
            session,
            task_id="job-1",
            project_id=project_id,
            variant_id=variant_id,
        )
        node = create_or_get_node(
            session,
            "job-1",
            ProductionNode(
                node_key="tts_segment:episode-1:segment-1",
                node_type="tts_segment",
                idempotency_key="idem-running-state",
                progress_total=4,
                max_attempts=3,
            ),
        )
        node.status = "blocked"
        node.attempt_no = 1
        node.retryable = True
        node.blocked_reason = "temporary provider timeout"
        node.progress_current = 3
        node_id = int(node.id)

    observed: dict[str, object] = {}
    running_transition_calls: list[int] = []

    from taletoon.picturebook import production_repositories as production_repo

    original_mark_node_running = getattr(production_repo, "mark_node_running", None)

    def spy_mark_node_running(session, node, *, execution_attempt=None):
        running_transition_calls.append(int(node.id))
        if original_mark_node_running is None:
            raise AssertionError("runner did not use a repository running transition helper")
        return original_mark_node_running(
            session,
            node,
            execution_attempt=execution_attempt,
        )

    monkeypatch.setattr(
        production_repo,
        "mark_node_running",
        spy_mark_node_running,
        raising=False,
    )

    def handler(**context):
        with session_scope(database_url) as session:
            persisted = session.get(PicturebookProductionNode, node_id)
            task = session.query(WorkbenchTask).filter_by(task_id="job-1").one_or_none()
            assert persisted is not None
            assert task is not None
            observed.update(
                {
                    "context_attempt": context["attempt"],
                    "status": persisted.status,
                    "retryable": persisted.retryable,
                    "blocked_reason": persisted.blocked_reason,
                    "progress_current": persisted.progress_current,
                    "attempt_no": persisted.attempt_no,
                    "task_status": task.status,
                    "task_stage": task.stage,
                    "task_progress_message": task.progress_message,
                }
            )
        return {"artifact_ids": ["asset-running-state"]}

    runner._production_node_handlers = {
        "tts_segment": handler,
    }

    runner._execute_production_node("job-1", node_id)

    assert running_transition_calls == [node_id]
    assert observed == {
        "context_attempt": 2,
        "status": "running",
        "retryable": False,
        "blocked_reason": None,
        "progress_current": 0,
        "attempt_no": 2,
        "task_status": "running",
        "task_stage": "tts_segment",
        "task_progress_message": "正在执行 tts_segment:episode-1:segment-1",
    }
    with session_scope(database_url) as session:
        persisted = session.get(PicturebookProductionNode, node_id)
        assert persisted is not None
        assert persisted.status == "succeeded"
        assert persisted.artifact_ids_json == ["asset-running-state"]
        assert persisted.attempt_no == 2
        assert persisted.progress_current == persisted.progress_total == 4


def test_execute_production_node_keeps_canonical_execution_attempt_across_success_events(
    tmp_path,
) -> None:
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        project_id, variant_id = _seed_autonomous_story_fixture(session)
        _create_production_job_task(
            session,
            task_id="job-1",
            project_id=project_id,
            variant_id=variant_id,
        )
        first_attempt = create_or_get_node(
            session,
            "job-1",
            ProductionNode(
                node_key="tts_segment:episode-1:segment-1",
                node_type="tts_segment",
                idempotency_key="idem-attempt-1",
                max_attempts=3,
            ),
        )
        retry_attempt = create_or_get_node(
            session,
            "job-1",
            ProductionNode(
                node_key="tts_segment:episode-1:segment-2",
                node_type="tts_segment",
                idempotency_key="idem-attempt-2",
                max_attempts=3,
            ),
        )
        retry_attempt.status = "retryable_failed"
        retry_attempt.attempt_no = 1
        retry_attempt.retryable = True
        retry_attempt.blocked_reason = "temporary provider timeout"
        first_attempt_id = int(first_attempt.id)
        retry_attempt_id = int(retry_attempt.id)

    running_attempts: dict[str, int] = {}
    handler_attempts: dict[str, int] = {}

    def handler(**context):
        node_key = str(context["node_key"])
        with session_scope(database_url) as session:
            persisted = session.get(PicturebookProductionNode, int(context["node_id"]))
            assert persisted is not None
            running_attempts[node_key] = int(persisted.attempt_no)
        handler_attempts[node_key] = int(context["attempt"])
        return {"artifact_ids": [f"asset-{node_key}"]}

    runner._production_node_handlers = {
        "tts_segment": handler,
    }

    runner._execute_production_node("job-1", first_attempt_id)
    runner._execute_production_node("job-1", retry_attempt_id)

    assert handler_attempts == {
        "tts_segment:episode-1:segment-1": 1,
        "tts_segment:episode-1:segment-2": 2,
    }
    assert running_attempts == handler_attempts

    events = runner.get_task_events("job-1")
    assert events is not None
    first_attempt_events = [
        (event["message"], event["attempt"])
        for event in events
        if event["node_key"] == "tts_segment:episode-1:segment-1"
    ]
    retry_attempt_events = [
        (event["message"], event["attempt"])
        for event in events
        if event["node_key"] == "tts_segment:episode-1:segment-2"
    ]

    assert first_attempt_events == [
        ("开始执行 tts_segment:episode-1:segment-1", 1),
        ("已完成 tts_segment:episode-1:segment-1", 1),
    ]
    assert retry_attempt_events == [
        ("开始执行 tts_segment:episode-1:segment-2", 2),
        ("已完成 tts_segment:episode-1:segment-2", 2),
    ]

    with session_scope(database_url) as session:
        first_persisted = session.get(PicturebookProductionNode, first_attempt_id)
        retry_persisted = session.get(PicturebookProductionNode, retry_attempt_id)
        assert first_persisted is not None
        assert retry_persisted is not None
        assert first_persisted.attempt_no == 1
        assert retry_persisted.attempt_no == 2


def test_run_production_job_pauses_parent_after_retryable_failure_and_blocks_dependents(
    tmp_path,
    monkeypatch,
) -> None:
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        project_id, variant_id = _seed_autonomous_story_fixture(session)
        _create_production_job_task(
            session,
            task_id="job-1",
            project_id=project_id,
            variant_id=variant_id,
        )
        _seed_production_job_nodes(
            session,
            task_id="job-1",
            project_id=project_id,
            variant_id=variant_id,
        )

    called: list[str] = []
    dependent_block_calls: list[str] = []

    from taletoon.picturebook import production_repositories as production_repo

    original_mark_node_dependency_blocked = getattr(
        production_repo,
        "mark_node_dependency_blocked",
        None,
    )

    def spy_mark_node_dependency_blocked(session, node, *, blocked_reason: str, retryable: bool = False):
        dependent_block_calls.append(str(node.node_key))
        if original_mark_node_dependency_blocked is None:
            raise AssertionError("runner did not use a repository dependency-blocked transition helper")
        return original_mark_node_dependency_blocked(
            session,
            node,
            blocked_reason=blocked_reason,
            retryable=retryable,
        )

    monkeypatch.setattr(
        production_repo,
        "mark_node_dependency_blocked",
        spy_mark_node_dependency_blocked,
        raising=False,
    )

    def media_handler(**context):
        called.append(str(context["node_key"]))
        return {"artifact_ids": [f"asset-{context['node_key']}"]}

    def failing_tts_handler(**context):
        node_key = str(context["node_key"])
        called.append(node_key)
        if node_key.endswith("segment-1"):
            raise RuntimeError("temporary provider timeout")
        return {"artifact_ids": [f"asset-{node_key}"]}

    def unexpected_handler(**context):
        called.append(str(context["node_key"]))
        raise AssertionError("dependent nodes should not execute after upstream retryable failure")

    runner._production_node_handlers = {
        "cover_generation": media_handler,
        "channel_intro": media_handler,
        "comic_page_image": media_handler,
        "tts_segment": failing_tts_handler,
        "subtitle_timeline": unexpected_handler,
        "video_compose": unexpected_handler,
        "quality_check": unexpected_handler,
    }

    runner.run_production_job("job-1", "job-1")

    task = runner.get_task("job-1")
    assert task is not None
    assert task["status"] == "paused"
    counts = task["child_progress"]["counts"]
    assert counts["succeeded"] >= 4
    assert counts["retryable_failed"] == 1
    assert counts["blocked"] >= 3
    failure_node_ids = set(task["child_progress"]["failure_node_ids"])
    assert {
        "tts_segment:episode-1:segment-1",
        "subtitle_timeline:episode-1:en",
        "video_compose:episode-1:en",
        "quality_check:episode-1:en",
    }.issubset(failure_node_ids)
    assert "video_compose:episode-1:en" not in called
    assert "quality_check:episode-1:en" not in called

    events = runner.get_task_events("job-1")
    assert events is not None
    assert any(
        event["node_key"] == "tts_segment:episode-1:segment-1" and event["retryable"] is True for event in events
    )
    assert dependent_block_calls == [
        "subtitle_timeline:episode-1:en",
        "video_compose:episode-1:en",
        "quality_check:episode-1:en",
    ]

    with session_scope(database_url) as session:
        failed = session.execute(
            session.query(PicturebookProductionNode)
            .filter_by(
                parent_task_id="job-1",
                node_key="tts_segment:episode-1:segment-1",
            )
            .statement
        ).scalar_one()
        subtitle = session.execute(
            session.query(PicturebookProductionNode)
            .filter_by(
                parent_task_id="job-1",
                node_key="subtitle_timeline:episode-1:en",
            )
            .statement
        ).scalar_one()
        compose = session.execute(
            session.query(PicturebookProductionNode)
            .filter_by(
                parent_task_id="job-1",
                node_key="video_compose:episode-1:en",
            )
            .statement
        ).scalar_one()
        quality = session.execute(
            session.query(PicturebookProductionNode)
            .filter_by(
                parent_task_id="job-1",
                node_key="quality_check:episode-1:en",
            )
            .statement
        ).scalar_one()
        failed_snapshot = {
            "status": failed.status,
            "attempt_no": failed.attempt_no,
            "retryable": failed.retryable,
            "blocked_reason": failed.blocked_reason,
        }
        subtitle_snapshot = {
            "status": subtitle.status,
            "attempt_no": subtitle.attempt_no,
            "retryable": subtitle.retryable,
            "blocked_reason": subtitle.blocked_reason,
        }
        compose_snapshot = {
            "status": compose.status,
            "attempt_no": compose.attempt_no,
            "retryable": compose.retryable,
        }
        quality_snapshot = {
            "status": quality.status,
            "attempt_no": quality.attempt_no,
            "retryable": quality.retryable,
        }

    assert failed_snapshot == {
        "status": "retryable_failed",
        "attempt_no": 1,
        "retryable": True,
        "blocked_reason": "temporary provider timeout",
    }
    assert subtitle_snapshot == {
        "status": "blocked",
        "attempt_no": 0,
        "retryable": True,
        "blocked_reason": "依赖节点 tts_segment:episode-1:segment-1 未成功：temporary provider timeout",
    }
    assert compose_snapshot == {
        "status": "blocked",
        "attempt_no": 0,
        "retryable": True,
    }
    assert quality_snapshot == {
        "status": "blocked",
        "attempt_no": 0,
        "retryable": True,
    }


def test_autonomous_runner_rejects_reused_idempotency_key_for_different_identity(tmp_path) -> None:
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        project_id, _ = _seed_autonomous_story_fixture(session)
    runner._start_picturebook_production_thread = lambda _task_id: None

    runner.submit_fairy_tale_autonomous_job(
        project_id,
        "three_little_pigs",
        normalize_fairy_tale_creative_settings({"pacing": "relaxed"}),
        idempotency_key="caller-key",
    )

    with pytest.raises(ValueError, match="幂等键.*创作设定"):
        runner.submit_fairy_tale_autonomous_job(
            project_id,
            "three_little_pigs",
            normalize_fairy_tale_creative_settings({"pacing": "brisk"}),
            idempotency_key="caller-key",
        )
    with pytest.raises(ValueError, match="幂等键.*童话来源"):
        runner.submit_fairy_tale_autonomous_job(
            project_id,
            "little_red_cap",
            normalize_fairy_tale_creative_settings({"pacing": "relaxed"}),
            idempotency_key="caller-key",
        )


def test_stage_jobs_persist_only_requested_nodes(tmp_path) -> None:
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        project_id, variant_id = _seed_autonomous_story_fixture(session)

    calls: list[str] = []

    def handler(**context):
        calls.append(str(context["node_type"]))
        return {"artifact_ids": [str(context["node_key"])]}

    runner.register_production_node_handlers(
        {
            "tts_segment": handler,
            "video_compose": handler,
            "quality_check": handler,
            "subtitle_timeline": handler,
        }
    )

    tts_task = runner.submit_picturebook_production_job(project_id, variant_id, episode_no=1, production_stage="tts")
    assert runner.wait_for_completion(tts_task["task_id"], timeout=60) is True
    assert set(calls) == {"tts_segment"}

    calls.clear()
    compose_task = runner.submit_picturebook_production_job(
        project_id, variant_id, episode_no=1, production_stage="compose"
    )
    assert runner.wait_for_completion(compose_task["task_id"], timeout=60) is True
    assert set(calls) == {"subtitle_timeline", "video_compose", "quality_check"}


def _fail_then_continue_fixture(tmp_path):
    database_url, runner = _create_runner(tmp_path)
    with session_scope(database_url) as session:
        project_id, variant_id = _seed_autonomous_story_fixture(session, image_concurrency=2, tts_concurrency=2)
        _create_production_job_task(session, task_id="job-1", project_id=project_id, variant_id=variant_id)
        _seed_production_job_nodes(session, task_id="job-1", project_id=project_id, variant_id=variant_id)
        pages = (
            session.query(PicturebookProductionNode)
            .filter_by(parent_task_id="job-1", node_type="comic_page_image")
            .order_by(PicturebookProductionNode.id)
            .all()
        )
        failing_key = pages[0].node_key
        node_types = {
            node.node_type for node in session.query(PicturebookProductionNode).filter_by(parent_task_id="job-1")
        }
    runner._test_node_types = node_types
    return database_url, runner, failing_key


def test_continue_while_other_pages_are_still_drawing_runs_every_step_once(tmp_path, monkeypatch) -> None:
    """The reported bug: a page is rejected while other pages are still drawing, the
    person continues, and a second scheduling loop dispatched the same narration twice."""
    from collections import Counter

    monkeypatch.delenv("IMAGE_CONCURRENCY", raising=False)
    monkeypatch.delenv("TTS_CONCURRENCY", raising=False)
    database_url, runner, failing_key = _fail_then_continue_fixture(tmp_path)
    runs: Counter[str] = Counter()
    lock = threading.Lock()
    another_page_is_drawing = threading.Event()
    release_other_pages = threading.Event()

    def page(**context):
        key = context["node_key"]
        with lock:
            runs[key] += 1
            first_try = runs[key] == 1
        if key == failing_key and first_try:
            another_page_is_drawing.wait(timeout=60)  # the case under test: others are still drawing
            raise ValueError("角色图片审核未通过：panel 4")
        if key != failing_key:
            another_page_is_drawing.set()
            release_other_pages.wait(timeout=60)
        return {"artifact_ids": [f"asset-{key}"]}

    def other(**context):
        with lock:
            runs[context["node_key"]] += 1
        return {"artifact_ids": [f"asset-{context['node_key']}"]}

    runner._production_node_handlers = {node_type: other for node_type in runner._test_node_types}
    runner._production_node_handlers["comic_page_image"] = page
    first_loop = threading.Thread(target=runner.run_production_job, args=("job-1", "job-1"), daemon=True)
    first_loop.start()
    deadline = time.monotonic() + 60  # generous: CI runs this beside other tests
    while time.monotonic() < deadline:
        with session_scope(database_url) as session:
            node = session.query(PicturebookProductionNode).filter_by(node_key=failing_key).one()
            if node.status in {"retryable_failed", "blocked"}:
                break
        time.sleep(0.02)
    else:
        raise AssertionError("the first page never failed")

    runner.retry_picturebook_production_job("job-1")  # "这张可以，就用它" / continue
    assert "job-1" in runner._production_wakeups  # woke the live loop instead of starting a second one
    release_other_pages.set()
    first_loop.join(timeout=60)
    assert not first_loop.is_alive()

    with session_scope(database_url) as session:
        nodes = session.query(PicturebookProductionNode).filter_by(parent_task_id="job-1").all()
        statuses = {node.node_key: node.status for node in nodes}
    assert set(statuses.values()) == {"succeeded"}, statuses
    assert runs[failing_key] == 2
    assert all(count == 1 for key, count in runs.items() if key != failing_key), runs


def test_a_step_dispatched_twice_is_claimed_once(tmp_path) -> None:
    database_url, runner, failing_key = _fail_then_continue_fixture(tmp_path)
    with session_scope(database_url) as session:
        node_id = session.query(PicturebookProductionNode).filter_by(node_key=failing_key).one().id
    assert runner._claim_production_node(node_id) is True
    assert runner._claim_production_node(node_id) is False
    with session_scope(database_url) as session:
        session.get(PicturebookProductionNode, node_id).status = "succeeded"
    assert runner._claim_production_node(node_id) is False


def test_continue_requeues_a_step_left_running_by_a_dead_loop(tmp_path) -> None:
    database_url, runner, failing_key = _fail_then_continue_fixture(tmp_path)
    runner._production_node_handlers = {
        node_type: (lambda **context: {"artifact_ids": [f"asset-{context['node_key']}"]})
        for node_type in runner._test_node_types
    }
    with session_scope(database_url) as session:
        node = session.query(PicturebookProductionNode).filter_by(node_key=failing_key).one()
        node.status = "running"
        node.attempt_no = 1
        task = session.query(WorkbenchTask).filter_by(task_id="job-1").one()
        task.status = "failed"
        task.error_payload = {"type": "ValueError", "detail": "cannot transition node from succeeded to running"}

    runner.resume_picturebook_production_job("job-1")
    assert runner.wait_for_completion("job-1", timeout=30)
    with session_scope(database_url) as session:
        statuses = {n.status for n in session.query(PicturebookProductionNode).filter_by(parent_task_id="job-1")}
        events = [e.message for e in session.query(WorkbenchTaskEvent).filter_by(task_id="job-1")]
    assert statuses == {"succeeded"}
    assert "已重新排队上次中断的步骤" in events
