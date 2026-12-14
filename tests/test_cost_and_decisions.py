"""Spend is counted per step, and choices for a person are listed apart from faults."""

from __future__ import annotations

from taletoon import usage
from taletoon.db.session import session_scope
from taletoon.picturebook.production_view import build_production_view
from taletoon.workbench.task_summaries import list_task_summaries
from tests.test_script_review import _start


def test_usage_outside_a_step_is_ignored() -> None:
    usage.record("image", "images", 3)  # no step is running: nothing to attribute it to
    with usage.collecting() as used:
        usage.record("image", "images", 2)
        usage.record("tts", "tts_chars", 0)  # zero amounts are not stored
    assert used == [("image", "images", 2.0)]


def test_each_step_records_what_it_used_and_the_page_shows_estimate_and_spend(tmp_path, monkeypatch) -> None:
    from taletoon.db.models import PicturebookProductionNode

    monkeypatch.setenv("PRICE_IMAGE", "0.05")
    database_url, runner, task_id, _project_id, _calls = _start(tmp_path, monkeypatch, confirm=False)
    with session_scope(database_url) as session:
        assert usage.totals(session, task_id) == {}  # the stub steps called no provider

    # run one page step again whose provider client records what it used
    def drawing_step(**_context):
        usage.record("image", "images", 2)
        usage.record("tts", "tts_chars", 120)
        return {"artifact_ids": []}

    runner.register_production_node_handlers({"comic_page_image": drawing_step})
    with session_scope(database_url) as session:
        node = (
            session.query(PicturebookProductionNode)
            .filter_by(parent_task_id=task_id, node_type="comic_page_image")
            .first()
        )
        node.status = "pending"
        node_id = node.id
    runner._execute_production_node(task_id, node_id)
    with session_scope(database_url) as session:
        cost = build_production_view(session, task_id)["cost"]
    assert cost["actual"]["images"] == 2 and cost["actual"]["tts_chars"] == 120
    assert cost["actual"]["cost"] == 0.1 and cost["priced"] is True
    assert cost["estimate"]["pages"] == 3


def test_a_script_waiting_for_confirmation_is_a_decision_not_a_fault(tmp_path, monkeypatch) -> None:
    database_url, _runner, task_id, _project_id, _calls = _start(tmp_path, monkeypatch, confirm=True)
    with session_scope(database_url) as session:
        groups = list_task_summaries(session)
    assert [row["task_id"] for row in groups["decisions"]] == [task_id]
    assert groups["decisions"][0]["decision"] == {"label": "确认剧本", "label_en": "Confirm the script"}
    assert task_id not in [row["task_id"] for row in groups["attention"]]
    assert groups["counts"]["decisions"] == 1
