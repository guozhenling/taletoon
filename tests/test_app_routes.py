from fastapi.testclient import TestClient

from taletoon.api.main import app
from taletoon.api.ui.nav import NAV_ITEMS, SYSTEM_ITEMS
from taletoon.db.session import session_scope
from taletoon.db.workbench_repositories import create_workbench_task


def _client(monkeypatch, tmp_path) -> TestClient:
    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 'app.db'}")
    return TestClient(app)


def test_health(monkeypatch, tmp_path) -> None:
    assert _client(monkeypatch, tmp_path).get("/health").json() == {"status": "ok"}


def test_root_redirects_to_fairy_tale_workbench(monkeypatch, tmp_path) -> None:
    response = _client(monkeypatch, tmp_path).get("/", follow_redirects=False)
    assert response.status_code in {302, 307}
    assert response.headers["location"] == "/picturebooks/fairy-tale-comic/view"


def test_every_nav_page_renders(monkeypatch, tmp_path) -> None:
    client = _client(monkeypatch, tmp_path)
    for _key, _label, href in NAV_ITEMS + SYSTEM_ITEMS:
        response = client.get(href)
        assert response.status_code == 200, href
        assert "<html" in response.text.lower()


def test_unknown_task_returns_404(monkeypatch, tmp_path) -> None:
    assert _client(monkeypatch, tmp_path).get("/workbench/tasks/does-not-exist").status_code == 404


def test_recent_tasks_lists_newest_first_without_events(monkeypatch, tmp_path) -> None:
    client = _client(monkeypatch, tmp_path)
    assert client.get("/workbench/tasks").json() == {"tasks": []}
    with session_scope(f"sqlite+pysqlite:///{tmp_path / 'app.db'}") as session:
        create_workbench_task(session, "task-old", "fairy_tale_episode_plan", {}, {})
        create_workbench_task(session, "task-new", "fairy_tale_character_designs", {}, {})

    tasks = client.get("/workbench/tasks", params={"limit": 5}).json()["tasks"]

    assert [task["task_id"] for task in tasks] == ["task-new", "task-old"]
    assert set(tasks[0]) >= {"task_type", "status", "stage", "submitted_at", "finished_at"}
    assert "events" not in tasks[0]
    assert client.get("/workbench/tasks", params={"limit": 0}).status_code == 422
