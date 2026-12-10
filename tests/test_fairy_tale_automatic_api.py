from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import threading
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine

from taletoon.api.fairy_tale_routes import router as fairy_tale_router
from taletoon.db.base import Base
from taletoon.db.models import PicturebookProductionNode, WorkbenchTask
from taletoon.db.session import session_scope
from taletoon.db.workbench_repositories import append_workbench_task_event, create_workbench_task
from taletoon.picturebook.fairy_tale_automation import (
    AutomationNodeSnapshot,
    AutomationScope,
    AutomationTaskSnapshot,
    AutomationTaskState,
    advance_automation,
)
from taletoon.workbench.automatic_adapter import FairyTaleAutomaticProductionAdapter
from taletoon.workbench.runner import WorkbenchTaskRunner


def _configure_env(monkeypatch, tmp_path) -> str:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'db.sqlite'}"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("RAW_ARCHIVE_DIR", str(tmp_path / "raw"))
    return database_url


def _create_client() -> TestClient:
    app = FastAPI()
    app.include_router(fairy_tale_router)
    return TestClient(app)


def test_default_runner_bootstraps_concrete_automatic_adapter() -> None:
    runner = WorkbenchTaskRunner()

    assert isinstance(runner._automatic_node_adapter, FairyTaleAutomaticProductionAdapter)


def test_default_automatic_adapter_delegates_mapped_node(tmp_path, monkeypatch) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    runner = WorkbenchTaskRunner()
    with session_scope(database_url) as session:
        create_workbench_task(
            session,
            task_id="automatic-task",
            task_type="fairy_tale_automatic_production",
            input_payload={
                "project_id": "project-1",
                "source_id": "story-1",
                "settings_snapshot": {"pacing": "auto"},
            },
            input_summary={"scope": "chapter"},
        )

    calls = []
    monkeypatch.setattr(
        runner,
        "_handle_confirmed_story_plan_node",
        lambda **context: calls.append(context) or {"artifact_ids": ["story-1"]},
    )
    node = SimpleNamespace(
        node_id="chapter-1:planning_story",
        node_type="planning_story",
        chapter_key="chapter-1",
        asset_id="story-1",
        idempotency_key="automatic-idempotency",
        attempts=1,
        depends_on=(),
    )
    state = SimpleNamespace(task_id="automatic-task")

    result = runner._automatic_node_adapter.run_node(node, state)

    assert result == {"artifact_ids": ["story-1"]}
    assert calls[0]["task_id"] == "automatic-task"
    assert calls[0]["project_id"] == "project-1"
    assert calls[0]["source_id"] == "story-1"


def test_automatic_adapter_dispatches_task_owned_persisted_media_rows(tmp_path, monkeypatch) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    runner = WorkbenchTaskRunner()
    with session_scope(database_url) as session:
        create_workbench_task(
            session,
            task_id="automatic-task",
            task_type="fairy_tale_automatic_production",
            input_payload={
                "autonomous": True,
                "project_id": "project-1",
                "delivery_variant_id": "variant-1",
            },
            input_summary={},
        )
        session.add_all(
            [
                PicturebookProductionNode(
                    parent_task_id="automatic-task",
                    delivery_variant_id="variant-1",
                    node_key="page_image:episode-1:page-1",
                    node_type="comic_page_image",
                    depends_on_json=[],
                    status="pending",
                    max_attempts=2,
                    artifact_ids_json=[],
                    idempotency_key="image-1",
                ),
                PicturebookProductionNode(
                    parent_task_id="automatic-task",
                    delivery_variant_id="variant-1",
                    node_key="tts_segment:episode-1:segment-1",
                    node_type="tts_segment",
                    depends_on_json=[],
                    status="pending",
                    max_attempts=2,
                    artifact_ids_json=[],
                    idempotency_key="tts-1",
                ),
                PicturebookProductionNode(
                    parent_task_id="automatic-task",
                    delivery_variant_id="variant-1",
                    node_key="video_compose:episode-1:en",
                    node_type="video_compose",
                    depends_on_json=[],
                    status="pending",
                    max_attempts=2,
                    artifact_ids_json=[],
                    idempotency_key="video-1",
                ),
            ]
        )

    dispatched: list[int] = []

    def execute_node(task_id: str, node_id: int) -> None:
        assert task_id == "automatic-task"
        dispatched.append(node_id)
        with session_scope(database_url) as session:
            session.get(PicturebookProductionNode, node_id).status = "succeeded"

    monkeypatch.setattr(runner, "_execute_production_node", execute_node)
    adapter = runner._automatic_node_adapter
    expected_ids = {
        "generating_images": (1,),
        "generating_tts": (2,),
        "composing_video": (3,),
    }
    for node_type in ("generating_images", "generating_tts", "composing_video"):
        adapter.run_node(
            AutomationNodeSnapshot(
                node_id=f"chapter-1:{node_type}",
                node_type=node_type,
                chapter_key="chapter-1",
                asset_id="media",
                status="pending",
                idempotency_key=f"idem-{node_type}",
                production_node_ids=expected_ids[node_type],
            ),
            SimpleNamespace(task_id="automatic-task"),
        )

    assert dispatched == [1, 2, 3]


def test_automatic_adapter_executes_only_bound_pending_nodes_and_rejects_unrelated_ids(tmp_path, monkeypatch) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    runner = WorkbenchTaskRunner()
    with session_scope(database_url) as session:
        create_workbench_task(
            session,
            task_id="automatic-task",
            task_type="fairy_tale_automatic_production",
            input_payload={
                "autonomous": True,
                "project_id": "project-1",
                "delivery_variant_id": "variant-1",
                "chapter_key": "chapter-1",
            },
            input_summary={},
        )
        session.add_all(
            [
                PicturebookProductionNode(
                    parent_task_id="automatic-task",
                    delivery_variant_id="variant-1",
                    node_key="page_image:episode-1:page-1",
                    node_type="comic_page_image",
                    depends_on_json=[],
                    status="succeeded",
                    max_attempts=2,
                    artifact_ids_json=["image-1"],
                    idempotency_key="image-1",
                ),
                PicturebookProductionNode(
                    parent_task_id="automatic-task",
                    delivery_variant_id="variant-1",
                    node_key="page_image:episode-1:page-2",
                    node_type="comic_page_image",
                    depends_on_json=[],
                    status="pending",
                    max_attempts=2,
                    artifact_ids_json=[],
                    idempotency_key="image-2",
                ),
                PicturebookProductionNode(
                    parent_task_id="other-task",
                    delivery_variant_id="variant-1",
                    node_key="page_image:episode-1:other",
                    node_type="comic_page_image",
                    depends_on_json=[],
                    status="pending",
                    max_attempts=2,
                    artifact_ids_json=[],
                    idempotency_key="other",
                ),
            ]
        )
    dispatched: list[int] = []

    def execute_node(task_id: str, node_id: int) -> None:
        dispatched.append(node_id)
        with session_scope(database_url) as session:
            session.get(PicturebookProductionNode, node_id).status = "succeeded"

    monkeypatch.setattr(runner, "_execute_production_node", execute_node)
    node = AutomationNodeSnapshot(
        node_id="chapter-1:generating_images",
        node_type="generating_images",
        chapter_key="chapter-1",
        asset_id="media",
        status="pending",
        idempotency_key="idem",
        production_node_ids=(2,),
    )
    result = runner._automatic_node_adapter.run_node(node, SimpleNamespace(task_id="automatic-task"))

    assert result == {"production_node_ids": [2], "skipped_production_node_ids": []}
    assert dispatched == [2]

    with pytest.raises(ValueError, match="does not belong to task"):
        runner._automatic_node_adapter.run_node(
            node.model_copy(update={"production_node_ids": (3,)}),
            SimpleNamespace(task_id="automatic-task"),
        )


def test_automatic_adapter_recovers_partial_multi_chapter_nodes_without_rerunning_success(
    tmp_path, monkeypatch
) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    engine = create_engine(database_url, future=True)
    Base.metadata.create_all(engine)
    runner = WorkbenchTaskRunner()
    with session_scope(database_url) as session:
        create_workbench_task(
            session,
            task_id="series-task",
            task_type="fairy_tale_automatic_production",
            input_payload={"autonomous": True, "project_id": "project-1", "delivery_variant_id": "variant-1"},
            input_summary={},
        )
        session.add_all(
            [
                PicturebookProductionNode(
                    parent_task_id="series-task",
                    delivery_variant_id="variant-1",
                    node_key="page_image:episode-1:page-1",
                    node_type="comic_page_image",
                    depends_on_json=[],
                    status="succeeded",
                    max_attempts=2,
                    artifact_ids_json=["done"],
                    idempotency_key="done",
                ),
                PicturebookProductionNode(
                    parent_task_id="series-task",
                    delivery_variant_id="variant-1",
                    node_key="page_image:episode-2:page-1",
                    node_type="comic_page_image",
                    depends_on_json=[],
                    status="retryable_failed",
                    max_attempts=2,
                    artifact_ids_json=[],
                    idempotency_key="retry",
                ),
            ]
        )
    dispatched: list[int] = []

    def execute_node(task_id: str, node_id: int) -> None:
        dispatched.append(node_id)
        with session_scope(database_url) as session:
            session.get(PicturebookProductionNode, node_id).status = "succeeded"

    monkeypatch.setattr(runner, "_execute_production_node", execute_node)
    snapshot = AutomationTaskSnapshot(
        project_id="project-1",
        scope=AutomationScope.full_series,
        story_version_id="story-1",
        chapter_keys=("chapter-1", "chapter-2"),
    )
    plan = (
        AutomationNodeSnapshot(
            node_id="chapter-1:generating_images",
            node_type="generating_images",
            chapter_key="chapter-1",
            asset_id="image",
            status="pending",
            idempotency_key="one",
            production_node_ids=(1,),
        ),
        AutomationNodeSnapshot(
            node_id="chapter-2:generating_images",
            node_type="generating_images",
            chapter_key="chapter-2",
            asset_id="image",
            status="pending",
            idempotency_key="two",
            production_node_ids=(2,),
            depends_on=("chapter-1:generating_images",),
        ),
    )
    state = AutomationTaskState(
        task_id="series-task", snapshot=snapshot, plan=plan, adapter=runner._automatic_node_adapter
    )

    result = advance_automation("series-task", state=state, sleeper=lambda _delay: None)

    assert result.status == "completed"
    assert dispatched == [2]


def test_automatic_adapter_rejects_unmappable_node_with_remediation() -> None:
    runner = WorkbenchTaskRunner()
    node = SimpleNamespace(
        node_id="chapter-1:planning_storyboard",
        node_type="planning_storyboard",
        chapter_key="chapter-1",
        asset_id="chapter-1",
    )

    with pytest.raises(ValueError, match="node=.*planning_storyboard.*action=.*remediation="):
        runner._automatic_node_adapter.run_node(node, SimpleNamespace(task_id="automatic-task"))


def test_chapter_automatic_submit_returns_before_worker_and_uses_runner(monkeypatch) -> None:
    from taletoon.api import fairy_tale_routes

    calls = []

    def fake_submit(**kwargs):
        calls.append(kwargs)
        return {
            "task_id": "automatic-task",
            "scope": "chapter",
            "stage": "validating",
            "next_action": "等待后台任务执行",
        }

    monkeypatch.setattr(fairy_tale_routes.runner, "submit_fairy_tale_automatic_production", fake_submit)
    response = _create_client().post(
        "/picturebooks/fairy-tale-series/series-1/chapters/chapter-1/automatic-production",
        json={"config": {"concurrency": 2}},
    )

    assert response.status_code == 200, response.text
    assert response.json()["task_id"] == "automatic-task"
    assert calls == [
        {
            "scope": "chapter",
            "series_id": "series-1",
            "chapter_key": "chapter-1",
            "config": {"concurrency": 2},
        }
    ]


def test_full_series_automatic_submit_uses_full_series_scope(monkeypatch) -> None:
    from taletoon.api import fairy_tale_routes

    captured = {}
    monkeypatch.setattr(
        fairy_tale_routes.runner,
        "submit_fairy_tale_automatic_production",
        lambda **kwargs: captured.update(kwargs) or {"task_id": "series-task", "scope": "full_series"},
    )

    response = _create_client().post(
        "/picturebooks/fairy-tale-series/series-1/automatic-production",
        json={"chapter_key": "chapter-1", "config": {"retry_limit": 1}},
    )

    assert response.status_code == 200, response.text
    assert response.json()["task_id"] == "series-task"
    assert captured == {
        "scope": "full_series",
        "series_id": "series-1",
        "chapter_key": "chapter-1",
        "config": {"retry_limit": 1},
    }


def test_automatic_submit_deduplicates_active_scope_version_and_config(tmp_path, monkeypatch) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    runner = WorkbenchTaskRunner()
    started = []
    monkeypatch.setattr(runner, "_start_fairy_tale_automatic_thread", lambda task_id, **kwargs: started.append(task_id))
    monkeypatch.setattr(
        runner,
        "_resolve_fairy_tale_automatic_context",
        lambda **kwargs: {
            "project_id": "project-1",
            "story_version_id": "story-v1",
            "adaptation_id": "adaptation-1",
            "episode_id": "episode-1",
            "visual_version_id": "visual-1",
            "chapter_keys": ["chapter-1", "chapter-2"],
        },
    )

    first = runner.submit_fairy_tale_automatic_production(
        scope="chapter", series_id="series-1", chapter_key="chapter-1", config={"voice": "alloy"}
    )
    second = runner.submit_fairy_tale_automatic_production(
        scope="chapter", series_id="series-1", chapter_key="chapter-1", config={"voice": "alloy"}
    )

    assert first["task_id"] == second["task_id"]
    assert len(started) == 1
    with session_scope(database_url) as session:
        tasks = session.query(WorkbenchTask).all()
        assert len(tasks) == 1
        assert tasks[0].input_payload["scope"] == "chapter"
        assert tasks[0].input_payload["config_hash"]


def test_automatic_submit_does_not_reattach_matching_legacy_active_task(tmp_path, monkeypatch) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    runner = WorkbenchTaskRunner()
    started = []
    monkeypatch.setattr(runner, "_start_fairy_tale_automatic_thread", lambda task_id, **kwargs: started.append(task_id))
    monkeypatch.setattr(
        runner,
        "_resolve_fairy_tale_automatic_context",
        lambda **kwargs: {
            "project_id": "project-1",
            "story_version_id": "story-v1",
            "adaptation_id": "adaptation-1",
            "episode_id": "episode-1",
            "visual_version_id": "visual-1",
            "chapter_keys": ["chapter-1"],
        },
    )
    config_hash = hashlib.sha256(
        json.dumps({"voice": "alloy"}, ensure_ascii=True, sort_keys=True, separators=(",", ":"), default=str).encode(
            "utf-8"
        )
    ).hexdigest()

    with session_scope(database_url) as session:
        create_workbench_task(
            session,
            task_id="legacy-automatic-task",
            task_type="fairy_tale_automatic_production",
            input_payload={
                "series_id": "series-1",
                "chapter_key": "chapter-1",
                "scope": "chapter",
                "story_version_id": "story-v1",
                "config_hash": config_hash,
            },
            input_summary={"scope": "chapter"},
        )

    result = runner.submit_fairy_tale_automatic_production(
        scope="chapter", series_id="series-1", chapter_key="chapter-1", config={"voice": "alloy"}
    )

    assert result["task_id"] != "legacy-automatic-task"
    assert started == [result["task_id"]]
    with session_scope(database_url) as session:
        assert session.query(WorkbenchTask).count() == 2


def test_automatic_submit_accepts_initial_planning_chapter_state(tmp_path, monkeypatch) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    runner = WorkbenchTaskRunner()
    started: list[str] = []
    monkeypatch.setattr(runner, "_start_fairy_tale_automatic_thread", lambda task_id, **_: started.append(task_id))
    monkeypatch.setattr(
        runner,
        "_resolve_fairy_tale_automatic_context",
        lambda **_: {
            "project_id": "project-1",
            "story_version_id": "story-v1",
            "adaptation_id": None,
            "episode_id": None,
            "visual_version_id": None,
            "chapter_keys": ["chapter-1"],
            "chapter_locks": {},
        },
    )

    result = runner.submit_fairy_tale_automatic_production(
        scope="chapter", series_id="series-1", chapter_key="chapter-1", config={}
    )

    assert result["task_id"] in started
    with session_scope(database_url) as session:
        task = session.query(WorkbenchTask).filter_by(task_id=result["task_id"]).one()
        assert task.status == "queued"


def test_automatic_submit_deduplicates_across_runner_instances_transactionally(tmp_path, monkeypatch) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    runners = [WorkbenchTaskRunner(), WorkbenchTaskRunner()]
    started = []
    context = {
        "project_id": "project-1",
        "story_version_id": "story-v1",
        "adaptation_id": "adaptation-1",
        "episode_id": "episode-1",
        "visual_version_id": "visual-1",
        "chapter_keys": ["chapter-1"],
    }
    barrier = threading.Barrier(2)
    for runner in runners:

        def resolve_context(**_kwargs):
            barrier.wait()
            return context

        monkeypatch.setattr(runner, "_resolve_fairy_tale_automatic_context", resolve_context)
        monkeypatch.setattr(
            runner, "_start_fairy_tale_automatic_thread", lambda task_id, **_kwargs: started.append(task_id)
        )

    def submit(runner: WorkbenchTaskRunner) -> dict:
        return runner.submit_fairy_tale_automatic_production(
            scope="chapter", series_id="series-1", chapter_key="chapter-1", config={"voice": "alloy"}
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(submit, runners))

    assert results[0]["task_id"] == results[1]["task_id"]
    assert len(started) == 1
    with session_scope(database_url) as session:
        assert session.query(WorkbenchTask).filter_by(task_type="fairy_tale_automatic_production").count() == 1


def test_paused_automatic_task_persists_current_node_type_as_stage(tmp_path, monkeypatch) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    runner = WorkbenchTaskRunner(automatic_node_adapter=object())
    with session_scope(database_url) as session:
        create_workbench_task(
            session,
            task_id="automatic-task",
            task_type="fairy_tale_automatic_production",
            input_payload={"autonomous": True, "automation_snapshot": {"project_id": "project-1"}},
            input_summary={"scope": "chapter"},
        )

    state = SimpleNamespace(
        chapter_cursor="chapter-1",
        status="paused_by_user",
        completed_nodes=(),
        recovery_targets=(),
        retry_history=[],
        nodes=(SimpleNamespace(node_type="generating_images", status="running"),),
    )
    automation = __import__("taletoon.picturebook.fairy_tale_automation", fromlist=["advance_automation"])
    monkeypatch.setattr(automation, "load_automation_task_snapshot", lambda _payload: object())
    monkeypatch.setattr(automation, "load_automation_task_result", lambda _payload: object())
    monkeypatch.setattr(automation, "register_automation_task", lambda *_args, **_kwargs: state)
    monkeypatch.setattr(automation, "advance_automation", lambda *_args, **_kwargs: state)

    runner._run_fairy_tale_automatic_production("automatic-task")

    with session_scope(database_url) as session:
        task = session.query(WorkbenchTask).filter_by(task_id="automatic-task").one()
        assert task.status == "paused"
        assert task.stage == "generating_images"


def test_automatic_controls_accept_only_legal_retry_target_and_emit_json_error(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    from taletoon.api import fairy_tale_routes

    task = {
        "task_id": "automatic-task",
        "task_type": "fairy_tale_automatic_production",
        "status": "paused_action_required",
        "input_summary": {"series_id": "series-1"},
        "automation": {
            "recovery_targets": [
                {"chapter_key": "chapter-1", "node_id": "chapter-1:generating_images", "reason": "asset_state"}
            ]
        },
    }
    monkeypatch.setattr(fairy_tale_routes.runner, "get_task", lambda _task_id: task)
    monkeypatch.setattr(fairy_tale_routes.runner, "resume_fairy_tale_automatic_production", lambda _task_id: task)
    monkeypatch.setattr(fairy_tale_routes.runner, "pause_fairy_tale_automatic_production", lambda _task_id: task)
    monkeypatch.setattr(fairy_tale_routes.runner, "retry_fairy_tale_automatic_production", lambda _task_id, **_: task)

    client = _create_client()
    assert client.post("/picturebooks/fairy-tale-automatic-production/automatic-task/pause").status_code == 200
    assert client.post("/picturebooks/fairy-tale-automatic-production/automatic-task/resume").status_code == 200
    valid = client.post(
        "/picturebooks/fairy-tale-automatic-production/automatic-task/retry",
        json={"resume_target": "chapter-1:generating_images"},
    )
    assert valid.status_code == 200

    monkeypatch.setattr(
        fairy_tale_routes.runner,
        "retry_fairy_tale_automatic_production",
        lambda _task_id, **_: (_ for _ in ()).throw(ValueError("失败节点不属于任务返回的恢复目标")),
    )
    invalid = client.post(
        "/picturebooks/fairy-tale-automatic-production/automatic-task/retry",
        json={"resume_target": "chapter-1:planning_story"},
    )
    assert invalid.status_code == 409
    assert invalid.headers["content-type"].startswith("application/json")
    assert "失败节点" in invalid.json()["detail"]["message"]


def test_automatic_details_route_returns_task_payload_and_events(monkeypatch) -> None:
    from taletoon.api import fairy_tale_routes

    monkeypatch.setattr(
        fairy_tale_routes.runner,
        "get_fairy_tale_automatic_production_details",
        lambda _task_id: {
            "task_id": "automatic-task",
            "task_type": "fairy_tale_automatic_production",
            "scope": "chapter",
            "stage": "generating_images",
            "events": [{"stage": "validating", "message": "任务已创建"}],
            "automation": {"recovery_targets": [], "completed_nodes": []},
            "artifacts": {},
        },
    )

    response = _create_client().get("/picturebooks/fairy-tale-automatic-production/automatic-task")

    assert response.status_code == 200, response.text
    assert response.json()["events"][0]["stage"] == "validating"
    assert response.json()["automation"]["completed_nodes"] == []


def test_automatic_details_route_returns_ordered_unified_task_center_state(tmp_path, monkeypatch) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    with session_scope(database_url) as session:
        create_workbench_task(
            session,
            task_id="automatic-task",
            task_type="fairy_tale_automatic_production",
            input_payload={
                "autonomous": True,
                "series_id": "series-1",
                "chapter_key": "chapter-1",
                "scope": "chapter",
                "project_id": "project-1",
                "story_version_id": "story-v1",
                "automation_snapshot": {
                    "scope": "chapter",
                    "project_id": "project-1",
                    "story_version_id": "story-v1",
                    "chapter_keys": ["chapter-1"],
                },
            },
            input_summary={"scope": "chapter", "chapter_key": "chapter-1"},
        )
        task = session.query(WorkbenchTask).filter_by(task_id="automatic-task").one()
        task.status = "succeeded"
        task.stage = "completed"
        task.result_payload = {"automation_result": {"chapter_cursor": "chapter-1"}}
        append_workbench_task_event(session, "automatic-task", "info", "validating", "queued")
        append_workbench_task_event(session, "automatic-task", "info", "running", "running")
        append_workbench_task_event(
            session,
            "automatic-task",
            "info",
            "generating_images",
            "progress",
            {"current": 1, "total": 2},
        )
        append_workbench_task_event(session, "automatic-task", "success", "completed", "completed")

    response = _create_client().get("/picturebooks/fairy-tale-automatic-production/automatic-task")

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["current_chapter"] == "chapter-1"
    assert payload["current_stage"] == "completed"
    assert payload["nodes"] == []
    assert [event["message"] for event in payload["events"]] == [
        "queued",
        "running",
        "progress",
        "completed",
    ]
    assert [event["details"]["event_type"] for event in payload["events"]] == [
        "queued",
        "running",
        "stage_progress",
        "completed",
    ]


def test_automatic_node_lifecycle_events_are_distinguishable_and_ordered(tmp_path, monkeypatch) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    runner = WorkbenchTaskRunner(automatic_node_adapter=object())
    with session_scope(database_url) as session:
        create_workbench_task(
            session,
            task_id="automatic-task",
            task_type="fairy_tale_automatic_production",
            input_payload={"autonomous": True, "automation_snapshot": {"project_id": "project-1"}},
            input_summary={"scope": "chapter"},
        )

    from taletoon.picturebook import fairy_tale_automation as automation

    monkeypatch.setattr(automation, "load_automation_task_snapshot", lambda _payload: object())
    monkeypatch.setattr(automation, "load_automation_task_result", lambda _payload: object())
    start = SimpleNamespace(
        node_id="chapter-1:generating_images",
        node_type="generating_images",
        chapter_key="chapter-1",
        attempts=1,
        status="running",
    )
    partial = SimpleNamespace(**{**vars(start), "status": "succeeded"})
    complete = SimpleNamespace(**vars(partial))

    def state(status, nodes):
        return SimpleNamespace(
            task_id="automatic-task",
            status=status,
            chapter_cursor="chapter-1",
            completed_nodes=(),
            recovery_targets=(),
            retry_history=[],
            nodes=nodes,
        )

    registered = state("queued", (start,))
    monkeypatch.setattr(automation, "register_automation_task", lambda *_args, **_kwargs: registered)

    def advance(_task_id, *, progress, **_kwargs):
        progress(start, state("running", (start, SimpleNamespace(status="pending"))))
        progress(partial, state("running", (partial, SimpleNamespace(status="pending"))))
        progress(complete, state("running", (complete,)))
        return state("completed", (complete,))

    monkeypatch.setattr(automation, "advance_automation", advance)
    runner._run_fairy_tale_automatic_production("automatic-task")

    events = runner.get_task_events("automatic-task")
    assert events is not None
    node_events = [event for event in events if event["details"].get("node_id") == "chapter-1:generating_images"]
    assert [event["details"]["event_type"] for event in node_events] == [
        "stage_start",
        "partial",
        "completed",
    ]


def test_automatic_node_failure_emits_explicit_failed_event(tmp_path, monkeypatch) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    runner = WorkbenchTaskRunner(automatic_node_adapter=object())
    with session_scope(database_url) as session:
        create_workbench_task(
            session,
            task_id="automatic-task",
            task_type="fairy_tale_automatic_production",
            input_payload={"autonomous": True, "automation_snapshot": {"project_id": "project-1"}},
            input_summary={"scope": "chapter"},
        )

    from taletoon.picturebook import fairy_tale_automation as automation

    monkeypatch.setattr(automation, "load_automation_task_snapshot", lambda _payload: object())
    monkeypatch.setattr(automation, "load_automation_task_result", lambda _payload: object())
    failed = SimpleNamespace(
        node_id="chapter-1:generating_images",
        node_type="generating_images",
        chapter_key="chapter-1",
        attempts=1,
        status="blocked",
    )
    failed_state = SimpleNamespace(
        task_id="automatic-task",
        status="paused_action_required",
        chapter_cursor="chapter-1",
        completed_nodes=(),
        recovery_targets=(),
        retry_history=[],
        nodes=(failed,),
    )
    monkeypatch.setattr(
        automation,
        "register_automation_task",
        lambda *_args, **_kwargs: failed_state,
    )

    def advance(_task_id, *, progress, **_kwargs):
        progress(failed, failed_state)
        return failed_state

    monkeypatch.setattr(automation, "advance_automation", advance)
    runner._run_fairy_tale_automatic_production("automatic-task")

    events = runner.get_task_events("automatic-task")
    assert events is not None
    failed_event = next(event for event in events if event["details"].get("node_id") == "chapter-1:generating_images")
    assert failed_event["level"] == "error"
    assert failed_event["details"]["event_type"] == "failed"


def test_automatic_controls_persist_state_and_events(tmp_path, monkeypatch) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    runner = WorkbenchTaskRunner()
    monkeypatch.setattr(runner, "_start_fairy_tale_automatic_thread", lambda *_args, **_kwargs: None)
    with session_scope(database_url) as session:
        create_workbench_task(
            session,
            task_id="automatic-task",
            task_type="fairy_tale_automatic_production",
            input_payload={
                "scope": "chapter",
                "series_id": "series-1",
                "chapter_key": "chapter-1",
                "story_version_id": "story-v1",
                "config_hash": "config-v1",
            },
            input_summary={"scope": "chapter", "series_id": "series-1"},
        )
        append_workbench_task_event(session, "automatic-task", "info", "validating", "任务已创建")

    paused = runner.pause_fairy_tale_automatic_production("automatic-task")
    assert paused["status"] == "paused"
    resumed = runner.resume_fairy_tale_automatic_production("automatic-task")
    assert resumed["status"] == "queued"

    with session_scope(database_url) as session:
        task = session.query(WorkbenchTask).filter_by(task_id="automatic-task").one()
        task.result_payload = {
            "automation_result": {
                "recovery_targets": [
                    {"chapter_key": "chapter-1", "node_id": "chapter-1:generating_images", "reason": "asset_state"}
                ]
            }
        }
        task.status = "paused"

    retried = runner.retry_fairy_tale_automatic_production(
        "automatic-task", resume_target="chapter-1:generating_images"
    )
    assert retried["status"] == "queued"
    events = runner.get_task_events("automatic-task")
    assert events is not None
    assert any("暂停" in event["message"] for event in events)
    assert any("继续" in event["message"] for event in events)
    assert any("重试" in event["message"] for event in events)


def test_automatic_unknown_task_returns_normalized_json_error(monkeypatch, tmp_path) -> None:
    _configure_env(monkeypatch, tmp_path)
    response = _create_client().post("/picturebooks/fairy-tale-automatic-production/missing-task/pause")

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")
    assert response.json()["detail"]["code"] == "automatic_task_not_found"
    assert isinstance(response.json()["detail"]["message"], str)
