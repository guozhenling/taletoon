"""Script confirmation: nothing is drawn until a person has read and confirmed the script."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from taletoon.config import Settings
from taletoon.db.base import Base
from taletoon.db.models import PicturebookProductionNode, StoryAdaptationRecord, StoryboardFrameRecord
from taletoon.db.session import session_scope
from taletoon.picturebook.cost import estimate_production, pages_for_frames
from taletoon.picturebook.production_models import normalize_fairy_tale_creative_settings
from taletoon.picturebook.production_view import build_production_view
from taletoon.workbench.automatic_support import FairyTaleAutomaticProviderSeams
from taletoon.workbench.runner import WorkbenchTaskRunner
from tests.test_fairy_tale_autonomous_runner import _seed_autonomous_story_fixture


def _runner(database_url: str, calls: list[str], **seams) -> WorkbenchTaskRunner:
    runner = WorkbenchTaskRunner(
        settings=Settings(database_url=database_url),
        automatic_provider_seams=FairyTaleAutomaticProviderSeams(**seams) if seams else None,
    )

    def stub(**context):
        calls.append(str(context["node_type"]))
        return {"artifact_ids": [f"stub-{context['node_key']}"]}

    runner.register_production_node_handlers(
        {
            node_type: stub
            for node_type in (
                "cover_generation",
                "channel_intro",
                "comic_page_image",
                "tts_segment",
                "subtitle_timeline",
                "video_compose",
                "quality_check",
            )
        }
    )
    return runner


def _start(tmp_path, monkeypatch, *, confirm: bool, **seams):
    database_url = f"sqlite+pysqlite:///{tmp_path / 'script-review.db'}"
    monkeypatch.setenv("DATABASE_URL", database_url)
    Base.metadata.create_all(create_engine(database_url, future=True))
    with session_scope(database_url) as session:
        project_id, _ = _seed_autonomous_story_fixture(session)
        # the story plan writes storyboard frames; this fixture seeds pages directly
        for frame_no, text in enumerate(
            ["Three pigs leave home.", "The wolf blows the straw house down.", "The brick house stands firm."], 1
        ):
            session.add(
                StoryboardFrameRecord(
                    frame_id=f"frame-{frame_no}", episode_id="episode-1", frame_no=frame_no, narration=text
                )
            )
    calls: list[str] = []
    runner = _runner(database_url, calls, **seams)
    task = runner.submit_fairy_tale_autonomous_job(
        project_id,
        "three_little_pigs",
        normalize_fairy_tale_creative_settings({"pacing": "relaxed"}),
        confirm_script=confirm,
    )
    assert runner.wait_for_completion(task["task_id"], timeout=60)
    return database_url, runner, task["task_id"], project_id, calls


def test_production_stops_before_any_image_and_shows_the_script(tmp_path, monkeypatch) -> None:
    database_url, _runner_, task_id, _project_id, calls = _start(tmp_path, monkeypatch, confirm=True)
    assert calls == []  # no image, narration or video step ran
    with session_scope(database_url) as session:
        statuses = {
            node.node_type: node.status
            for node in session.query(PicturebookProductionNode).filter_by(parent_task_id=task_id)
        }
        view = build_production_view(session, task_id)
    assert statuses["script_review"] == "blocked"
    assert statuses["character_design"] in {"pending", "blocked"}  # waiting on the confirmation
    assert "comic_page_image" not in statuses
    assert view["state"] == "attention"
    assert view["headline"]["title"] == "剧本已写好，等你确认"
    assert view["actions"]["continue"] is False  # the card has its own two buttons
    review = view["issue"]["script_review"]
    lines = [line["narration"] for episode in review["episodes"] for line in episode["lines"]]
    assert lines == ["Three pigs leave home.", "The wolf blows the straw house down.", "The brick house stands firm."]
    assert review["estimate"]["pages"] == 3  # three frames: three single-panel pages
    assert any(row["kind"] == "decision" and row["text"] == "剧本已写好，等你确认" for row in view["activity"])


def test_confirming_the_script_starts_the_paid_steps_and_finishes(tmp_path, monkeypatch) -> None:
    from taletoon.api import production_routes
    from taletoon.api.main import create_app

    database_url, runner, task_id, _project_id, calls = _start(tmp_path, monkeypatch, confirm=True)
    monkeypatch.setattr(production_routes, "runner", runner)
    response = TestClient(create_app()).post(f"/picturebooks/productions/{task_id}/script/confirm")
    assert response.status_code == 200
    assert runner.wait_for_completion(task_id, timeout=60)
    assert runner.get_task(task_id)["persisted_status"] == "succeeded"
    assert "comic_page_image" in calls and "video_compose" in calls
    # a second confirm has nothing to confirm
    assert TestClient(create_app()).post(f"/picturebooks/productions/{task_id}/script/confirm").status_code == 409


def test_regenerating_the_script_plans_the_story_again(tmp_path, monkeypatch) -> None:
    from taletoon.api import production_routes
    from taletoon.api.main import create_app

    planned: list[int] = []

    def planning_chat(_messages, **_kwargs):
        planned.append(1)
        raise RuntimeError("planning model offline in this test")

    database_url, runner, task_id, project_id, calls = _start(
        tmp_path, monkeypatch, confirm=True, planning_chat_json=planning_chat
    )
    assert planned == []  # the fixture's plan was used the first time
    monkeypatch.setattr(production_routes, "runner", runner)
    assert TestClient(create_app()).post(f"/picturebooks/productions/{task_id}/script/regenerate").status_code == 200
    assert runner.wait_for_completion(task_id, timeout=60)
    with session_scope(database_url) as session:
        current = session.query(StoryAdaptationRecord).filter_by(project_id=project_id, is_current=True).count()
    assert planned  # the story was planned again
    assert current == 0
    assert calls == []  # still nothing drawn


def test_a_production_without_confirmation_runs_straight_through(tmp_path, monkeypatch) -> None:
    _database_url, runner, task_id, _project_id, calls = _start(tmp_path, monkeypatch, confirm=False)
    assert runner.get_task(task_id)["persisted_status"] == "succeeded"
    assert "comic_page_image" in calls


def test_the_estimate_follows_the_page_layout_and_prices(monkeypatch) -> None:
    assert [pages_for_frames(n) for n in (4, 5, 8, 29)] == [1, 2, 2, 8]
    plain = estimate_production(frames_per_episode=[29], characters=6, narration_chars=1000)
    assert plain == {
        "pages": 8,
        "character_sheets": 6,
        "images": 6 + 8 + 2,
        "narration_chars": 2000,
        "reviews": 8,
        "cost": None,
        "currency": "USD",
        "priced": False,
    }
    monkeypatch.setenv("PRICE_IMAGE", "0.04")
    monkeypatch.setenv("PRICE_TTS_PER_1K_CHARS", "0.016")
    monkeypatch.setenv("PRICE_REVIEW", "0.002")
    priced = estimate_production(frames_per_episode=[29], characters=6, narration_chars=1000)
    assert priced["cost"] == round(16 * 0.04 + 2 * 0.016 + 8 * 0.002, 2)


def test_new_productions_ask_for_confirmation_by_default(monkeypatch) -> None:
    monkeypatch.delenv("SCRIPT_CONFIRMATION", raising=False)
    assert Settings().script_confirmation is True
