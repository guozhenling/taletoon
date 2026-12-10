from __future__ import annotations

from sqlalchemy import create_engine

from taletoon.db.base import Base
from taletoon.db.models import WorkbenchTask, WorkbenchTaskEvent
from taletoon.db.session import session_scope
from taletoon.db.workbench_repositories import (
    append_workbench_task_event,
    create_workbench_task,
    update_workbench_task,
)
from taletoon.picturebook.fairy_tale_automation import (
    AutomationNodeSnapshot,
    AutomationRecoveryTarget,
    AutomationScope,
    AutomationStageEventDetails,
    AutomationTaskResult,
    AutomationTaskSnapshot,
    dump_automation_stage_event_details,
    dump_automation_task_result,
    dump_automation_task_snapshot,
)
from taletoon.workbench.serializers import serialize_workbench_task


def test_serializer_reads_safe_defaults_for_legacy_automatic_task_payloads(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'automatic-legacy.db'}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)

    with session_scope(database_url) as session:
        create_workbench_task(
            session,
            task_id="automatic-task",
            task_type="picturebook_production_job",
            input_payload={
                "project_id": "project-1",
                "autonomous": True,
                "automation_snapshot": {
                    "scope": "full_series",
                    "story_version_id": "story-v3",
                    "adaptation_id": "adaptation-1",
                    "visual_version_id": "visual-1",
                    "production_config": {"render": {"aspect_ratio": "16:9"}},
                    "config_hash": "cfg-123",
                },
            },
            input_summary={"project_id": "project-1", "autonomous": True},
        )
        task = session.query(WorkbenchTask).filter_by(task_id="automatic-task").one()
        serialized = serialize_workbench_task(task, session=session)

    assert serialized["automation"] == {
        "project_id": "project-1",
        "scope": "full_series",
        "story_version_id": "story-v3",
        "adaptation_id": "adaptation-1",
        "visual_version_id": "visual-1",
        "chapter_keys": [],
        "production_config": {"render": {"aspect_ratio": "16:9"}},
        "config_hash": "cfg-123",
        "chapter_cursor": "current",
        "concurrency": 1,
        "retry_limit": 0,
        "completed_nodes": [],
        "recovery_targets": [],
    }


def test_serializer_reads_safe_defaults_for_partial_legacy_automation_snapshot(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'automatic-partial-legacy.db'}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)

    with session_scope(database_url) as session:
        create_workbench_task(
            session,
            task_id="automatic-task",
            task_type="picturebook_production_job",
            input_payload={
                "project_id": "project-1",
                "autonomous": True,
                "chapter_key": "odyssey-04",
                "automation_snapshot": {
                    "scope": "chapter",
                    "production_config": {"render": {"aspect_ratio": "16:9"}},
                },
            },
            input_summary={"project_id": "project-1", "autonomous": True},
        )
        task = session.query(WorkbenchTask).filter_by(task_id="automatic-task").one()
        serialized = serialize_workbench_task(task, session=session)

    assert serialized["automation"] == {
        "project_id": "project-1",
        "scope": "chapter",
        "story_version_id": "legacy",
        "adaptation_id": None,
        "visual_version_id": None,
        "chapter_keys": ["odyssey-04"],
        "production_config": {"render": {"aspect_ratio": "16:9"}},
        "config_hash": "",
        "chapter_cursor": "current",
        "concurrency": 1,
        "retry_limit": 0,
        "completed_nodes": [],
        "recovery_targets": [],
    }


def test_serializer_uses_outer_fallbacks_when_legacy_snapshot_fields_are_present_but_empty(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'automatic-empty-legacy.db'}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)

    with session_scope(database_url) as session:
        create_workbench_task(
            session,
            task_id="automatic-task",
            task_type="picturebook_production_job",
            input_payload={
                "project_id": "project-1",
                "autonomous": True,
                "chapter_key": "odyssey-04",
                "automation_snapshot": {
                    "project_id": "",
                    "scope": "chapter",
                    "story_version_id": "story-v3",
                    "chapter_keys": [],
                    "adaptation_id": None,
                    "visual_version_id": "",
                    "production_config": {"render": {"aspect_ratio": "16:9"}},
                },
            },
            input_summary={"project_id": "project-1", "autonomous": True},
        )
        task = session.query(WorkbenchTask).filter_by(task_id="automatic-task").one()
        serialized = serialize_workbench_task(task, session=session)

    assert serialized["automation"] == {
        "project_id": "project-1",
        "scope": "chapter",
        "story_version_id": "story-v3",
        "adaptation_id": None,
        "visual_version_id": None,
        "chapter_keys": ["odyssey-04"],
        "production_config": {"render": {"aspect_ratio": "16:9"}},
        "config_hash": "",
        "chapter_cursor": "current",
        "concurrency": 1,
        "retry_limit": 0,
        "completed_nodes": [],
        "recovery_targets": [],
    }


def test_task_snapshot_persistence_drops_provider_key_variants(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'automatic-provider-key-fields.db'}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)

    snapshot = AutomationTaskSnapshot(
        project_id="project-1",
        story_version_id="story-v3",
        production_config={
            "provider_key": "snake-secret",
            "providerKey": "camel-secret",
            "provider-key": "hyphen-secret",
            "nested": {"providerKey": "nested-secret"},
        },
    )

    persisted_snapshot = dump_automation_task_snapshot(snapshot)
    assert persisted_snapshot["production_config"] == {"nested": {}}

    with session_scope(database_url) as session:
        create_workbench_task(
            session,
            task_id="automatic-task",
            task_type="picturebook_production_job",
            input_payload={
                "project_id": "project-1",
                "autonomous": True,
                "automation_snapshot": persisted_snapshot,
            },
            input_summary={"project_id": "project-1", "autonomous": True},
        )
        task = session.query(WorkbenchTask).filter_by(task_id="automatic-task").one()
        persisted_input_payload = dict(task.input_payload or {})

    assert persisted_input_payload["automation_snapshot"]["production_config"] == {"nested": {}}


def test_task_snapshot_persistence_redacts_provider_key_inline_assignments(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'automatic-provider-key-inline.db'}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)

    snapshot = AutomationTaskSnapshot(
        project_id="project-1",
        story_version_id="story-v3",
        production_config={"notes": ("provider_key=snake-secret providerKey=camel-secret provider-key=hyphen-secret")},
    )

    persisted_snapshot = dump_automation_task_snapshot(snapshot)
    assert persisted_snapshot["production_config"] == {
        "notes": ("provider_key=[redacted] providerKey=[redacted] provider-key=[redacted]")
    }

    with session_scope(database_url) as session:
        create_workbench_task(
            session,
            task_id="automatic-task",
            task_type="picturebook_production_job",
            input_payload={
                "project_id": "project-1",
                "autonomous": True,
                "automation_snapshot": persisted_snapshot,
            },
            input_summary={"project_id": "project-1", "autonomous": True},
        )
        task = session.query(WorkbenchTask).filter_by(task_id="automatic-task").one()
        persisted_input_payload = dict(task.input_payload or {})

    assert persisted_input_payload["automation_snapshot"]["production_config"] == {
        "notes": ("provider_key=[redacted] providerKey=[redacted] provider-key=[redacted]")
    }


def test_create_workbench_task_scrubs_raw_automation_snapshot_at_persistence_boundary(
    tmp_path,
) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'automatic-raw-snapshot.db'}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)

    with session_scope(database_url) as session:
        create_workbench_task(
            session,
            task_id="automatic-task",
            task_type="picturebook_production_job",
            input_payload={
                "project_id": "project-1",
                "autonomous": True,
                "automation_snapshot": {
                    "scope": "chapter",
                    "story_version_id": "story-v3",
                    "provider_key": "raw-provider-secret",
                    "production_config": {
                        "providerKey": "raw-provider-secret",
                        "nested": {
                            "provider-key": "nested-provider-secret",
                            "notes": "provider_key=inline-provider-secret",
                        },
                    },
                },
            },
            input_summary={"project_id": "project-1", "autonomous": True},
        )
        task = session.query(WorkbenchTask).filter_by(task_id="automatic-task").one()
        persisted_input_payload = dict(task.input_payload or {})

    assert persisted_input_payload["automation_snapshot"] == {
        "scope": "chapter",
        "story_version_id": "story-v3",
        "production_config": {
            "nested": {"notes": "provider_key=[redacted]"},
        },
    }


def test_task_result_and_stage_event_persist_stable_automatic_contract_payloads(tmp_path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'automatic-persistence.db'}"
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)

    snapshot = AutomationTaskSnapshot(
        project_id="project-1",
        scope=AutomationScope.chapter,
        story_version_id="story-v3",
        adaptation_id="adaptation-1",
        visual_version_id="visual-1",
        chapter_keys=("odyssey-04",),
        production_config={"render": {"aspect_ratio": "16:9"}},
        config_hash="cfg-456",
        concurrency=2,
        retry_limit=1,
    )
    result = AutomationTaskResult(
        chapter_cursor="odyssey-04",
        completed_nodes=(
            AutomationNodeSnapshot(
                node_id="node-1",
                node_type="story_plan",
                chapter_key="odyssey-04",
                asset_id="adaptation-1",
                status="succeeded",
                attempts=1,
                depends_on=(),
                idempotency_key="idem-node-1",
            ),
        ),
        recovery_targets=(
            AutomationRecoveryTarget(
                chapter_key="odyssey-04",
                node_id="node-2",
                reason="retryable_failed",
            ),
        ),
    )
    event_details = AutomationStageEventDetails(
        chapter_cursor="odyssey-04",
        completed_node_ids=("node-1",),
        recovery_targets=(
            AutomationRecoveryTarget(
                chapter_key="odyssey-04",
                node_id="node-2",
                reason="retryable_failed",
            ),
        ),
    )

    with session_scope(database_url) as session:
        create_workbench_task(
            session,
            task_id="automatic-task",
            task_type="picturebook_production_job",
            input_payload={
                "project_id": "project-1",
                "autonomous": True,
                "automation_snapshot": dump_automation_task_snapshot(snapshot),
            },
            input_summary={"project_id": "project-1", "autonomous": True},
        )
        update_workbench_task(
            session,
            "automatic-task",
            result_payload={"automation_result": dump_automation_task_result(result)},
        )
        append_workbench_task_event(
            session,
            "automatic-task",
            level="info",
            stage="planning",
            message="chapter planned",
            details=dump_automation_stage_event_details(event_details),
        )

        task = session.query(WorkbenchTask).filter_by(task_id="automatic-task").one()
        event = session.query(WorkbenchTaskEvent).filter_by(task_id="automatic-task").one()
        persisted_input_payload = dict(task.input_payload or {})
        persisted_result_payload = dict(task.result_payload or {})
        persisted_event_details = dict(event.details or {})
        serialized = serialize_workbench_task(task, session=session)

    assert persisted_input_payload["automation_snapshot"]["scope"] == "chapter"
    assert persisted_input_payload["automation_snapshot"]["visual_version_id"] == "visual-1"
    assert persisted_input_payload["automation_snapshot"]["chapter_keys"] == ["odyssey-04"]
    assert persisted_input_payload["automation_snapshot"]["concurrency"] == 2
    assert persisted_input_payload["automation_snapshot"]["retry_limit"] == 1
    assert persisted_result_payload["automation_result"]["chapter_cursor"] == "odyssey-04"
    assert persisted_result_payload["automation_result"]["completed_nodes"][0]["idempotency_key"] == "idem-node-1"
    assert persisted_result_payload["automation_result"]["recovery_targets"] == [
        {
            "chapter_key": "odyssey-04",
            "node_id": "node-2",
            "reason": "retryable_failed",
        }
    ]
    assert persisted_event_details == {
        "automation_stage": {
            "chapter_cursor": "odyssey-04",
            "completed_node_ids": ["node-1"],
            "recovery_targets": [
                {
                    "chapter_key": "odyssey-04",
                    "node_id": "node-2",
                    "reason": "retryable_failed",
                }
            ],
        },
        "event_type": "stage_progress",
    }
    assert serialized["automation"]["chapter_cursor"] == "odyssey-04"
    assert serialized["automation"]["completed_nodes"] == [
        {
            "node_id": "node-1",
            "node_type": "story_plan",
            "chapter_key": "odyssey-04",
            "asset_id": "adaptation-1",
            "status": "succeeded",
            "attempts": 1,
            "depends_on": [],
            "idempotency_key": "idem-node-1",
        }
    ]
    assert serialized["automation"]["recovery_targets"] == [
        {
            "chapter_key": "odyssey-04",
            "node_id": "node-2",
            "reason": "retryable_failed",
        }
    ]
