from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from taletoon.api.fairy_tale_routes import router as fairy_tale_router
from taletoon.db.models import PicturebookProject
from taletoon.db.session import session_scope
from taletoon.picturebook.production_models import normalize_delivery_config
from taletoon.picturebook.production_repositories import create_delivery_variant


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(fairy_tale_router)
    return TestClient(app)


def _seed_project(database_url: str) -> str:
    with session_scope(database_url) as session:
        session.add(
            PicturebookProject(
                project_id="project-stage-api",
                title="童话",
                target_word="",
                generation_mode="fairy_tale_comic_v2",
            )
        )
        variant = create_delivery_variant(
            session,
            "project-stage-api",
            None,
            "zh",
            normalize_delivery_config("zh", {}),
        )
        session.flush()
        return variant.delivery_variant_id


def test_generate_tts_submits_only_tts_stage(tmp_path, monkeypatch) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'db.sqlite'}"
    monkeypatch.setenv("DATABASE_URL", database_url)
    variant_id = _seed_project(database_url)
    calls: list[tuple[str, str, str]] = []

    from taletoon.api import fairy_tale_routes

    monkeypatch.setattr(
        fairy_tale_routes.runner,
        "submit_picturebook_production_job",
        lambda project_id, delivery_variant_id, episode_no=None, production_stage=None: (
            calls.append((project_id, delivery_variant_id, production_stage)) or {"task_id": "task-tts"}
        ),
    )

    response = _client().post(f"/picturebooks/project-stage-api/delivery-variants/{variant_id}/generate-tts")

    assert response.status_code == 200
    assert response.json() == {"task_id": "task-tts"}
    assert calls == [("project-stage-api", variant_id, "tts")]


def test_compose_submits_only_compose_stage(tmp_path, monkeypatch) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'db.sqlite'}"
    monkeypatch.setenv("DATABASE_URL", database_url)
    variant_id = _seed_project(database_url)
    calls: list[str | None] = []

    from taletoon.api import fairy_tale_routes

    monkeypatch.setattr(
        fairy_tale_routes.runner,
        "submit_picturebook_production_job",
        lambda project_id, delivery_variant_id, episode_no=None, production_stage=None: (
            calls.append(production_stage) or {"task_id": "task-compose"}
        ),
    )

    response = _client().post(f"/picturebooks/project-stage-api/delivery-variants/{variant_id}/compose")

    assert response.status_code == 200
    assert response.json() == {"task_id": "task-compose"}
    assert calls == ["compose"]
