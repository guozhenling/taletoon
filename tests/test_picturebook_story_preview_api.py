from fastapi import FastAPI
from fastapi.testclient import TestClient

from taletoon.api.picturebook_routes import router


def test_project_story_preview_is_saved_without_creating_assets(tmp_path, monkeypatch):
    database_url = f"sqlite+pysqlite:///{tmp_path / 'db.sqlite'}"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", database_url)
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)

    created = client.post(
        "/picturebooks",
        json={
            "title": "三只小猪",
            "target_word": "strong",
            "page_count": 10,
            "generation_mode": "story_narrative_v1",
            "template_id": "story_narrative_v1",
        },
    )
    assert created.status_code == 200
    project_id = created.json()["project"]["project_id"]

    preview = client.post(
        f"/picturebooks/{project_id}/story-preview",
        json={
            "generation_mode": "story_narrative_v1",
            "story_template_id": "three_little_pigs",
            "target_word": "strong",
            "age_range": "3-5",
            "page_count": 10,
        },
    )
    assert preview.status_code == 200
    payload = preview.json()
    assert payload["project_id"] == project_id
    assert payload["plan_hash"]
    assert len(payload["pages"]) == 10

    saved = client.get(f"/picturebooks/{project_id}/story-preview")
    assert saved.status_code == 200
    assert saved.json()["plan_hash"] == payload["plan_hash"]
    assert saved.json()["assets"] == []
