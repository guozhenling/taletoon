from __future__ import annotations

from datetime import UTC, datetime

from taletoon.db.models import PicturebookProductionNode, WorkbenchTask, WorkbenchTaskEvent
from taletoon.db.workbench_repositories import (
    append_workbench_task_event,
    list_workbench_task_events,
)
from taletoon.workbench.serializers import (
    serialize_workbench_task,
    serialize_workbench_task_event,
)


def _task(task_id: str = "task-1", **overrides) -> WorkbenchTask:
    values = {
        "task_id": task_id,
        "task_type": "fairy_tale_automatic_production",
        "status": "queued",
        "stage": "validating",
        "input_payload": {},
        "input_summary": {},
        "submitted_at": datetime.now(UTC),
        "updated_at": datetime.now(UTC),
    }
    values.update(overrides)
    return WorkbenchTask(**values)


def test_legacy_task_has_safe_unified_defaults(db_session) -> None:
    task = _task(task_type="daily_job")
    db_session.add(task)
    db_session.flush()

    payload = serialize_workbench_task(task, session=db_session)

    assert payload["nodes"] == []
    assert payload["node_summary"] == []
    assert payload["current_chapter"] == "current"
    assert payload["current_stage"] == "validating"
    assert payload["counts"] == {
        "total": 0,
        "pending": 0,
        "running": 0,
        "succeeded": 0,
        "failed": 0,
        "skipped": 0,
        "blocked": 0,
        "cancelled": 0,
    }
    assert payload["retry_count"] == 0
    assert payload["retries"] == {"count": 0, "history": []}
    assert payload["next_action"] == "等待后台任务执行"
    assert payload["artifact_summary"] == []


def test_task_serializer_unifies_nodes_counts_retries_chapter_and_artifacts(db_session, tmp_path) -> None:
    task = _task(
        status="paused",
        stage="generating_images",
        input_payload={
            "autonomous": True,
            "project_id": "project-1",
            "chapter_key": "chapter-1",
            "automation_snapshot": {
                "scope": "chapter",
                "project_id": "project-1",
                "story_version_id": "story-v1",
                "chapter_keys": ["chapter-1"],
                "production_config": {"concurrency": 2},
            },
        },
        result_payload={
            "automation_result": {"chapter_cursor": "chapter-2"},
            "retry_history": [{"node_id": "image-1", "delay_seconds": 5}],
        },
        artifacts={
            "files": [
                {
                    "path": str(tmp_path / "chapter-1.mp4"),
                    "size": 1234,
                    "mtime": "2026-08-12T10:00:00+00:00",
                    "metadata": {"kind": "video", "episode_no": 1},
                }
            ]
        },
    )
    db_session.add(task)
    db_session.flush()
    db_session.add_all(
        [
            PicturebookProductionNode(
                parent_task_id=task.task_id,
                delivery_variant_id="variant-1",
                node_key="story-1",
                node_type="planning_story",
                status="succeeded",
                progress_current=1,
                progress_total=1,
                idempotency_key="idem-story-1",
            ),
            PicturebookProductionNode(
                parent_task_id=task.task_id,
                delivery_variant_id="variant-1",
                node_key="image-1",
                node_type="generating_images",
                status="retryable_failed",
                attempt_no=2,
                max_attempts=3,
                progress_current=1,
                progress_total=2,
                retryable=True,
                blocked_reason="retryable_provider",
                idempotency_key="idem-image-1",
            ),
            PicturebookProductionNode(
                parent_task_id=task.task_id,
                delivery_variant_id="variant-1",
                node_key="image-2",
                node_type="generating_images",
                status="pending",
                idempotency_key="idem-image-2",
            ),
        ]
    )
    db_session.flush()

    payload = serialize_workbench_task(task, session=db_session)

    assert payload["current_chapter"] == "chapter-2"
    assert payload["current_stage"] == "generating_images"
    assert payload["counts"]["succeeded"] == 1
    assert payload["counts"]["failed"] == 1
    assert payload["counts"]["pending"] == 1
    assert payload["counts"]["total"] == 3
    assert {node["node_key"] for node in payload["nodes"]} == {
        "story-1",
        "image-1",
        "image-2",
    }
    assert payload["retry_count"] == 1
    assert payload["retries"]["history"][0]["node_id"] == "image-1"
    assert payload["next_action"] == "重试返回的失败节点"
    assert payload["artifact_summary"] == [
        {
            "path": str(tmp_path / "chapter-1.mp4"),
            "size": 1234,
            "mtime": "2026-08-12T10:00:00+00:00",
            "metadata": {"kind": "video", "episode_no": 1},
        }
    ]


def test_event_serializer_redacts_provider_secrets_and_preserves_file_summary() -> None:
    event = WorkbenchTaskEvent(
        id=1,
        task_id="task-1",
        timestamp=datetime.now(UTC),
        level="error",
        stage="generating_images",
        message="provider request failed",
        details={
            "provider": "gateway",
            "model": "image-1",
            "request_mode": "multipart_reference",
            "http_status": 502,
            "api_key": "sk-live-secret",
            "authorization": "Bearer secret-token",
            "cookie": "session=secret-cookie",
            "response_body": "token=secret-token",
            "error": {"message": "provider returned secret-token"},
            "response_summary": "raw upstream response",
            "raw": {"authorization": "Bearer raw-secret"},
            "raw_payload": {"body": "raw-secret"},
            "file": {
                "path": "/tmp/output.mp4",
                "size": 99,
                "mtime": "2026-08-12T10:00:00+00:00",
                "metadata": {"asset_type": "video"},
            },
        },
    )

    payload = serialize_workbench_task_event(event)
    serialized = repr(payload)

    assert "sk-live-secret" not in serialized
    assert "secret-token" not in serialized
    assert "secret-cookie" not in serialized
    assert payload["provider_diagnostic"] == {
        "status": "error",
        "request_mode": "multipart_reference",
        "http_status": 502,
        "provider": "gateway",
        "model": "image-1",
    }
    assert not {"error", "response_summary", "raw", "raw_payload"} & payload["details"].keys()
    assert payload["file_summary"] == {
        "path": "/tmp/output.mp4",
        "size": 99,
        "mtime": "2026-08-12T10:00:00+00:00",
        "metadata": {"asset_type": "video"},
    }


def test_event_repository_returns_ordered_bounded_pages(db_session) -> None:
    db_session.add(_task())
    db_session.flush()
    for index in range(4):
        append_workbench_task_event(
            db_session,
            "task-1",
            "info",
            "generating_images",
            f"event-{index}",
        )

    first_page = list_workbench_task_events(db_session, "task-1", limit=2)
    second_page = list_workbench_task_events(
        db_session,
        "task-1",
        after_event_id=first_page[-1].id,
        limit=2,
    )

    assert [event.message for event in first_page] == ["event-0", "event-1"]
    assert [event.message for event in second_page] == ["event-2", "event-3"]
