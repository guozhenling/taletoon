from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from taletoon.api.fairy_tale_routes import router as fairy_tale_router
from taletoon.api.workbench_routes import router as workbench_router
from taletoon.db.models import PicturebookProject, StoryEpisodeRecord, WorkbenchTask
from taletoon.db.session import session_scope
from taletoon.db.workbench_repositories import create_workbench_task
from taletoon.picturebook.fairy_tale_production import (
    episode_is_production_ready,
    map_episode_to_pages,
    page_ids_for_episode,
)
from taletoon.picturebook.fairy_tale_repositories import confirm_adaptation, create_story_adaptation
from taletoon.picturebook.fairy_tale_service import build_adaptation_draft, build_episode_plan, compute_plan_hash
from taletoon.workbench.serializers import serialize_workbench_task
from tests.conftest import ensure_approved_fairy_tale_catalog, fairy_tale_planning_chat


def _configure_env(monkeypatch, tmp_path) -> str:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'db.sqlite'}"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("RAW_ARCHIVE_DIR", str(tmp_path / "raw"))
    return database_url


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(fairy_tale_router)
    app.include_router(workbench_router)
    return TestClient(app)


def _seed_confirmed_project(database_url: str, project_id: str = "ft-ep-proj") -> tuple[str, int, str]:
    with session_scope(database_url) as session:
        ensure_approved_fairy_tale_catalog(session)
        session.add(
            PicturebookProject(
                project_id=project_id,
                title="三只小猪",
                target_word="",
                age_range="3-5",
                template_id="fairy_tale_comic_v2",
                generation_mode="fairy_tale_comic_v2",
                project_kind="fairy_tale_comic_v2",
                aspect_ratio="9:16",
                status="draft",
            )
        )
        session.flush()
        draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", pacing_preference="serial")
        plan = build_episode_plan(
            draft,
            pacing_preference="serial",
            chat_json_fn=fairy_tale_planning_chat(draft, serial=True),
        )
        record = create_story_adaptation(session, project_id=project_id, draft=plan, plan_hash=compute_plan_hash(plan))
        confirm_adaptation(session, record.adaptation_id)
        for episode in session.query(StoryEpisodeRecord).filter_by(adaptation_id=record.adaptation_id).all():
            episode.status = "confirmed"
        session.flush()
        return record.adaptation_id, plan.episodes[0].episode_no, record.plan_hash


def test_episode_pipeline_mapping_scopes_to_episode_and_records_hash(tmp_path, monkeypatch) -> None:
    db = _configure_env(monkeypatch, tmp_path)
    adaptation_id, ep_no, plan_hash = _seed_confirmed_project(db)
    with session_scope(db) as session:
        pages = map_episode_to_pages(session, project_id="ft-ep-proj", adaptation_id=adaptation_id, episode_no=ep_no)
        assert pages
        ids = page_ids_for_episode(session, project_id="ft-ep-proj", episode_no=ep_no)
        assert {p.page_id for p in pages} == set(ids)
        for p in pages:
            assert (p.data or {}).get("plan_hash") == plan_hash
            assert (p.data or {}).get("fairy_tale_episode_no") == ep_no


def test_episode_production_ready_gate(tmp_path, monkeypatch) -> None:
    db = _configure_env(monkeypatch, tmp_path)
    adaptation_id, ep_no, _ = _seed_confirmed_project(db)
    with session_scope(db) as session:
        assert (
            episode_is_production_ready(session, project_id="ft-ep-proj", adaptation_id=adaptation_id, episode_no=ep_no)
            is True
        )
        # episode that doesn't exist
        assert (
            episode_is_production_ready(session, project_id="ft-ep-proj", adaptation_id=adaptation_id, episode_no=999)
            is False
        )


def test_episode_pipeline_task_endpoint_rejects_unconfirmed(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    client = _client()
    # no project / no confirmed plan -> endpoint should return an error (not 200 success that fires providers)
    resp = client.post(
        "/workbench/tasks/picturebook-episode-pipeline",
        json={"project_id": "no-such", "adaptation_id": "no-such", "episode_no": 1},
    )
    assert resp.status_code in (400, 404, 409, 422)


def test_episode_pipeline_task_submits_for_confirmed_without_real_providers(tmp_path, monkeypatch) -> None:
    db = _configure_env(monkeypatch, tmp_path)
    adaptation_id, ep_no, _ = _seed_confirmed_project(db)
    client = _client()

    # Stub the heavy provider workers so submission succeeds without real image/tts/ffmpeg calls.
    from taletoon.workbench import runner as runner_mod

    monkeypatch.setattr(runner_mod.WorkbenchTaskRunner, "_run_picturebook_images", lambda self, task_id, **kw: None)
    monkeypatch.setattr(runner_mod.WorkbenchTaskRunner, "_run_picturebook_tts", lambda self, task_id, **kw: None)
    monkeypatch.setattr(runner_mod.WorkbenchTaskRunner, "_run_picturebook_video", lambda self, task_id, **kw: None)
    # bypass model-settings readiness checks (no image/tts model configured in tests)
    monkeypatch.setattr(
        "taletoon.workbench.picturebook_support._validate_picturebook_project_ready", lambda *a, **k: None
    )

    resp = client.post(
        "/workbench/tasks/picturebook-episode-pipeline",
        json={"project_id": "ft-ep-proj", "adaptation_id": adaptation_id, "episode_no": ep_no},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["task_id"]
    assert body.get("task_type") == "picturebook_episode_pipeline"


def test_legacy_workbench_task_serialization_keeps_old_flat_shape(tmp_path, monkeypatch) -> None:
    db = _configure_env(monkeypatch, tmp_path)
    with session_scope(db) as session:
        create_workbench_task(
            session,
            task_id="legacy-task",
            task_type="picturebook_episode_pipeline",
            input_payload={"project_id": "ft-ep-proj", "episode_no": 1, "production_scope": "episode"},
            input_summary={"project_id": "ft-ep-proj", "episode_no": 1, "production_scope": "episode"},
        )
        task = session.query(WorkbenchTask).filter_by(task_id="legacy-task").one()
        task.status = "running"
        task.stage = "rendering"
        task.progress_message = "legacy progress"
        task.warnings = [{"code": "legacy", "message": "still readable"}]
        task.result_payload = {"jobs_started": 1, "signals_generated": 2, "persisted": {"episode_no": 1}}
        task.artifacts = {"episode_report_path": "/tmp/old-style/episode-report.md"}
        session.flush()

        serialized = serialize_workbench_task(task)

    assert serialized["task_id"] == "legacy-task"
    assert serialized["task_type"] == "picturebook_episode_pipeline"
    assert serialized["status"] == "running"
    assert serialized["persisted_status"] == "running"
    assert serialized["stage"] == "rendering"
    assert serialized["input_summary"]["episode_no"] == 1
    assert serialized["input_summary"]["production_scope"] == "episode"
    assert serialized["warnings"][0]["message"] == "still readable"
    assert serialized["result_summary"]["persisted"]["episode_no"] == 1
    assert serialized["artifacts"]["episode_report_path"] == "/tmp/old-style/episode-report.md"


def test_stale_hash_blocks_episode_pipeline(tmp_path, monkeypatch) -> None:
    db = _configure_env(monkeypatch, tmp_path)
    adaptation_id, ep_no, _ = _seed_confirmed_project(db)
    # regenerate a newer plan (and confirm it) so the first confirmed one is now stale
    with session_scope(db) as session:
        draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", pacing_preference="serial")
        plan = build_episode_plan(
            draft,
            pacing_preference="serial",
            chat_json_fn=fairy_tale_planning_chat(draft, serial=True),
        )
        rec2 = create_story_adaptation(session, project_id="ft-ep-proj", draft=plan, plan_hash=compute_plan_hash(plan))
        confirm_adaptation(session, rec2.adaptation_id)
        session.flush()
    client = _client()
    resp = client.post(
        "/workbench/tasks/picturebook-episode-pipeline",
        json={"project_id": "ft-ep-proj", "adaptation_id": adaptation_id, "episode_no": ep_no, "plan_hash": "stale"},
    )
    assert resp.status_code in (400, 409)
