from fastapi import FastAPI
from fastapi.testclient import TestClient

from taletoon.api.picturebook_routes import router


def test_story_template_catalog_and_plan_preview(tmp_path, monkeypatch):
    database_url = f"sqlite+pysqlite:///{tmp_path / 'db.sqlite'}"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", database_url)
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    templates = client.get("/picturebooks/story-templates")
    assert templates.status_code == 200
    assert {item["story_id"] for item in templates.json()["templates"]} >= {
        "three_little_pigs",
        "little_red_riding_hood",
        "ugly_duckling",
    }
    detail = client.get("/picturebooks/story-templates/three_little_pigs")
    assert detail.status_code == 200
    assert detail.json()["template"]["title_zh"] == "三只小猪"

    preview = client.post(
        "/picturebooks/story-preview",
        json={
            "generation_mode": "story_narrative_v1",
            "story_template_id": "three_little_pigs",
            "target_word": "safe",
            "age_range": "3-5",
            "page_count": 10,
        },
    )
    assert preview.status_code == 200
    assert preview.json()["quality"]["blocking"] is False
    assert len(preview.json()["pages"]) == 10
