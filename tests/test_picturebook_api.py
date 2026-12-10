from fastapi.testclient import TestClient

from taletoon.api.main import create_app


def test_picturebook_project_create_plan_and_detail(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 'test.db'}")
    client = TestClient(create_app())

    created = client.post(
        "/picturebooks",
        json={"title": "土豆绘本", "target_word": "potato", "target_word_cn": "土豆", "page_count": 4},
    )
    assert created.status_code == 200
    project_id = created.json()["project"]["project_id"]

    planned = client.post(
        f"/picturebooks/{project_id}/plan",
        json={"target_word": "potato", "target_word_cn": "土豆", "page_count": 4},
    )
    assert planned.status_code == 200
    assert len(planned.json()["pages"]) == 4

    detail = client.get(f"/picturebooks/{project_id}")
    assert detail.status_code == 200
    assert detail.json()["project"]["title"] == "土豆绘本"
    assert detail.json()["pages"][0]["data"]["provider_prompt_version"] == "picturebook_gpt_image_2_v1"
    assert "prompt_sections" in detail.json()["pages"][0]["data"]


def test_picturebook_crayon_template_and_subtitle_style_flow(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 'test.db'}")
    client = TestClient(create_app())

    subtitle_style = {"mode": "bilingual_integrated", "position": "top_left"}
    created = client.post(
        "/picturebooks",
        json={
            "title": "土豆绘本",
            "target_word": "potato",
            "target_word_cn": "土豆",
            "page_count": 5,
            "template_id": "crayon_object_learning_v1",
            "subtitle_style": subtitle_style,
        },
    )
    assert created.status_code == 200
    project_id = created.json()["project"]["project_id"]

    planned = client.post(
        f"/picturebooks/{project_id}/plan",
        json={
            "target_word": "potato",
            "target_word_cn": "土豆",
            "page_count": 5,
            "template_id": "crayon_object_learning_v1",
            "subtitle_style": subtitle_style,
        },
    )

    assert planned.status_code == 200
    data = planned.json()
    assert data["project"]["template_id"] == "crayon_object_learning_v1"
    assert data["project"]["style_bible"]["subtitle_style"] == subtitle_style
    assert data["pages"][0]["data"]["subtitle_style"] == subtitle_style
    assert "top-left subtitle safe area" in data["pages"][0]["data"]["prompt_sections"]["composition"]["layout"]


def test_picturebook_view_page_loads(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 'test.db'}")
    client = TestClient(create_app())

    response = client.get("/picturebooks/view")

    assert response.status_code == 200
    assert "绘本短视频" in response.text
    assert "/workbench/tasks/picturebook-full-pipeline" in response.text
    assert "outputs/picturebooks/" in response.text
    assert "查看完整图片 Prompt" in response.text
    assert "复制完整 Prompt" in response.text
    assert "角色一致性" in response.text
    assert "文字策略" in response.text
    assert "手绘蜡笔绘本" in response.text
    assert "双语融入画面左上角" in response.text
    assert "本地 BGM 路径" in response.text


def test_picturebook_list_can_filter_generation_mode(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 'test.db'}")
    client = TestClient(create_app())
    created = client.post("/picturebooks", json={"title": "土豆绘本", "target_word": "potato"})
    assert created.status_code == 200
    fairy = client.post("/picturebooks/fairy-tale-projects", json={"source_id": "three_little_pigs"})
    assert fairy.status_code == 200

    response = client.get("/picturebooks?generation_mode=legacy")

    assert response.status_code == 200
    assert [item["generation_mode"] for item in response.json()["projects"]] == ["legacy"]
