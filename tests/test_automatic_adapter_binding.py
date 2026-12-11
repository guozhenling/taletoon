"""Fail-closed binding checks in FairyTaleAutomaticProductionAdapter.run_node.

The adapter must refuse to run (or to report success for) production nodes that
do not belong to the automatic task, its delivery variant, its episode or its
chapter. These tests pin that behaviour.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from taletoon.db.models import (
    PicturebookProductionNode,
    StoryAdaptationRecord,
    StoryEpisodeRecord,
    WorkbenchTask,
)
from taletoon.db.session import session_scope
from taletoon.workbench.automatic_adapter import FairyTaleAutomaticProductionAdapter
from taletoon.workbench.errors import AutomaticTaskNotFoundError


class _FakeRunner:
    def __init__(self, database_url: str, *, outcome: str = "succeeded") -> None:
        self._database_url = database_url
        self._production_node_handlers: dict = {}
        self.executed: list[int] = []
        self._outcome = outcome

    def _checkpoint_production_task(self, task_id: str, *, phase: str) -> None:
        pass

    def _execute_production_node(self, task_id: str, node_id: int, *, raise_on_failure: bool = False) -> None:
        self.executed.append(node_id)
        with session_scope(self._database_url) as session:
            session.get(PicturebookProductionNode, node_id).status = self._outcome

    def _handle_automatic_validating_node(self, **context):  # noqa: ANN003
        return {"context": context}

    def _handle_comic_page_image_node(self, **context):  # noqa: ANN003 - bound nodes never reach it
        raise AssertionError("bound production nodes must run through _execute_production_node")


@pytest.fixture()
def database_url(tmp_path) -> str:
    url = f"sqlite+pysqlite:///{tmp_path / 'adapter.db'}"
    now = datetime.now(UTC)
    with session_scope(url) as session:
        session.add(
            WorkbenchTask(
                task_id="task",
                task_type="fairy_tale_automatic_production",
                status="running",
                stage="generating_images",
                input_payload={"project_id": "project", "delivery_variant_id": "variant", "episode_id": "episode"},
                input_summary={},
                submitted_at=now,
                updated_at=now,
            )
        )
        session.add(StoryAdaptationRecord(adaptation_id="adaptation", project_id="project", source_id="frog_prince"))
        session.add(StoryEpisodeRecord(episode_id="episode", adaptation_id="adaptation", episode_no=1))
    return url


def _node(url: str, *, status: str = "pending", **overrides) -> int:
    values = {
        "parent_task_id": "task",
        "delivery_variant_id": "variant",
        "node_key": "comic_page_image:episode:page-1",
        "node_type": "comic_page_image",
        "idempotency_key": f"key-{overrides.get('node_key', 'default')}-{status}",
        "status": status,
    }
    values.update(overrides)
    with session_scope(url) as session:
        row = PicturebookProductionNode(**values)
        session.add(row)
        session.flush()
        return row.id


def _state(**snapshot) -> SimpleNamespace:
    return SimpleNamespace(task_id="task", snapshot=SimpleNamespace(chapter_locks={}, **snapshot))


def _automatic_node(node_type: str = "generating_images", ids: tuple[int, ...] = ()) -> SimpleNamespace:
    return SimpleNamespace(
        node_type=node_type, node_id=f"{node_type}:1", chapter_key="frog_prince", production_node_ids=ids
    )


def test_runs_pending_nodes_and_skips_succeeded_ones(database_url: str) -> None:
    runner = _FakeRunner(database_url)
    done = _node(database_url, status="succeeded", node_key="comic_page_image:episode:p1")
    pending = _node(database_url, node_key="comic_page_image:episode:p2")

    result = FairyTaleAutomaticProductionAdapter(runner).run_node(_automatic_node(ids=(done, pending)), _state())

    assert runner.executed == [pending]
    assert result == {"production_node_ids": [done, pending], "skipped_production_node_ids": [done]}


def test_node_that_does_not_succeed_is_reported_as_failure(database_url: str) -> None:
    runner = _FakeRunner(database_url, outcome="retryable_failed")
    pending = _node(database_url)

    with pytest.raises(RuntimeError, match="did not succeed: retryable_failed"):
        FairyTaleAutomaticProductionAdapter(runner).run_node(_automatic_node(ids=(pending,)), _state())


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"parent_task_id": "other-task"}, "does not belong to task"),
        ({"delivery_variant_id": "other-variant"}, "different delivery variant"),
        ({"node_type": "tts_segment"}, "unexpected type"),
        ({"node_key": "comic_page_image:other-episode:p1"}, "incompatible episode"),
        ({"status": "running"}, "is not retryable: running"),
    ],
)
def test_rejects_nodes_bound_to_something_else(database_url: str, overrides: dict, message: str) -> None:
    runner = _FakeRunner(database_url)
    node_id = _node(database_url, **overrides)

    with pytest.raises(ValueError, match=message):
        FairyTaleAutomaticProductionAdapter(runner).run_node(_automatic_node(ids=(node_id,)), _state())
    assert runner.executed == []


def test_rejects_node_whose_episode_belongs_to_another_chapter(database_url: str) -> None:
    runner = _FakeRunner(database_url)
    node_id = _node(database_url)
    node = _automatic_node(ids=(node_id,))
    node.chapter_key = "hansel_and_gretel"

    with pytest.raises(ValueError, match="incompatible chapter"):
        FairyTaleAutomaticProductionAdapter(runner).run_node(node, _state())


def test_rejects_node_whose_episode_belongs_to_another_adaptation(database_url: str) -> None:
    runner = _FakeRunner(database_url)
    node_id = _node(database_url)

    with pytest.raises(ValueError, match="incompatible chapter"):
        FairyTaleAutomaticProductionAdapter(runner).run_node(
            _automatic_node(ids=(node_id,)), _state(adaptation_id="other-adaptation")
        )


def test_missing_or_unbound_production_nodes_fail_closed(database_url: str) -> None:
    adapter = FairyTaleAutomaticProductionAdapter(_FakeRunner(database_url))

    with pytest.raises(ValueError, match="missing production_node_ids"):
        adapter.run_node(_automatic_node(ids=()), _state())
    with pytest.raises(ValueError, match="bound production nodes are missing"):
        adapter.run_node(_automatic_node(ids=(999,)), _state())


def test_unknown_stage_and_unregistered_handler_are_rejected(database_url: str) -> None:
    adapter = FairyTaleAutomaticProductionAdapter(_FakeRunner(database_url))

    with pytest.raises(ValueError, match="bind_existing_production_node"):
        adapter.run_node(_automatic_node(node_type="mystery_stage"), _state())
    with pytest.raises(RuntimeError, match="story_plan 未注册"):
        adapter.run_node(_automatic_node(node_type="planning_story"), _state())


def test_missing_task_is_reported(database_url: str) -> None:
    adapter = FairyTaleAutomaticProductionAdapter(_FakeRunner(database_url))
    state = SimpleNamespace(task_id="missing", snapshot=SimpleNamespace(chapter_locks={}))

    with pytest.raises(AutomaticTaskNotFoundError):
        adapter.run_node(_automatic_node(node_type="validating"), state)


def test_planning_stage_receives_task_context(database_url: str) -> None:
    adapter = FairyTaleAutomaticProductionAdapter(_FakeRunner(database_url))

    result = adapter.run_node(_automatic_node(node_type="validating"), _state(project_id="snapshot-project"))

    context = result["context"]
    assert context["task_id"] == context["job_id"] == "task"
    assert context["project_id"] == "snapshot-project"
    assert context["node_type"] == "validating"
    assert context["automatic_stage"] == "validating"
    assert context["delivery_variant_id"] == "variant"
