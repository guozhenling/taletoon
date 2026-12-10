from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from taletoon.api.story_library_routes import router
from taletoon.db.models import (
    PicturebookAsset,
    PicturebookPage,
    PicturebookProject,
    StoryLibraryDocument,
    StoryLibraryProjectLink,
)
from taletoon.db.session import session_scope


def test_odyssey_detail_exposes_series_summary_chapters_source_and_workbench_link(tmp_path, monkeypatch) -> None:
    client = _client(tmp_path, monkeypatch)
    with session_scope(f"sqlite+pysqlite:///{tmp_path / 'story-library.sqlite'}") as session:
        from taletoon.story_library.seed_service import seed_public_domain_catalog

        seed_public_domain_catalog(session)

    response = client.get("/story-library/items/odyssey")

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["version"]["full_text"] == ""
    assert payload["series"]["series_key"] == "odyssey"
    assert payload["series"]["summary"]
    assert len(payload["series"]["chapters"]) == 12
    assert [chapter["chapter_no"] for chapter in payload["series"]["chapters"]] == list(range(1, 13))
    assert payload["series"]["source_attribution"]
    assert payload["series"]["workbench_url"] == "/picturebooks/fairy-tale-comic/view?series=odyssey"


def _client(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 'story-library.sqlite'}")
    monkeypatch.chdir(tmp_path)
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_original_story_draft_defaults_author_and_does_not_call_model(tmp_path, monkeypatch) -> None:
    client = _client(tmp_path, monkeypatch)
    response = client.post(
        "/story-library/items",
        json={"story_type": "original", "title_zh": "月亮邮差", "summary": "小兔给森林送月亮信。"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["author_or_source"] == "我"
    assert response.json()["status"] == "draft"


def test_catalog_lists_imported_public_domain_stories_without_making_them_producible(tmp_path, monkeypatch) -> None:
    client = _client(tmp_path, monkeypatch)
    from taletoon.story_library.seed_service import seed_public_domain_catalog

    with session_scope(f"sqlite+pysqlite:///{tmp_path / 'story-library.sqlite'}") as session:
        seed_public_domain_catalog(session)

    response = client.get("/story-library/catalog", params={"collection": "grimm", "page_size": 100})

    assert response.status_code == 200, response.text
    payload = response.json()
    assert len(payload["items"]) >= 15
    assert all(item["origin_kind"] == "seeded_public_domain" for item in payload["items"])
    assert all(
        item["production_eligible"] is False for item in payload["items"] if item["story_id"] != "little_red_cap"
    )


def test_document_upload_accepts_txt_and_delete_requires_exact_title(tmp_path, monkeypatch) -> None:
    client = _client(tmp_path, monkeypatch)
    story = client.post(
        "/story-library/items", json={"story_type": "public_domain", "title_zh": "小红帽", "summary": "去看外婆"}
    ).json()
    uploaded = client.post(
        f"/story-library/items/{story['story_id']}/documents", files={"file": ("red.txt", "完整原文", "text/plain")}
    )
    assert uploaded.status_code == 200, uploaded.text
    assert (
        client.request(
            "DELETE", f"/story-library/items/{story['story_id']}", json={"confirm_title": "错误"}
        ).status_code
        == 409
    )
    assert (
        client.request("DELETE", f"/story-library/items/{story['story_id']}", json={"confirm_title": "小红帽"}).json()[
            "deleted"
        ]
        is True
    )


def test_provided_full_text_mode_can_be_created_then_completed_by_upload(tmp_path, monkeypatch) -> None:
    client = _client(tmp_path, monkeypatch)
    response = client.post(
        "/story-library/items",
        json={
            "story_type": "public_domain",
            "title_zh": "青蛙王子",
            "summary": "公主许下承诺，王子恢复身份。",
            "source_mode": "provided_full_text",
        },
    )
    assert response.status_code == 200, response.text
    story_id = response.json()["story_id"]
    upload = client.post(
        f"/story-library/items/{story_id}/documents",
        files={"file": ("frog.txt", "完整的公版故事原文", "text/plain")},
    )
    assert upload.status_code == 200, upload.text


def test_permanent_delete_removes_linked_project_rows_and_output(tmp_path, monkeypatch) -> None:
    client = _client(tmp_path, monkeypatch)
    story = client.post(
        "/story-library/items", json={"story_type": "original", "title_zh": "月亮邮差", "summary": "一封月亮信"}
    ).json()
    project_id = "pb_story_library_delete"
    output = tmp_path / "outputs" / "picturebooks" / project_id
    output.mkdir(parents=True)
    (output / "video.mp4").write_bytes(b"video")
    with session_scope(f"sqlite+pysqlite:///{tmp_path / 'story-library.sqlite'}") as session:
        session.add(PicturebookProject(project_id=project_id, title="月亮邮差短片", target_word="moon"))
        session.add(
            PicturebookPage(
                page_id="pg_story_library_delete",
                project_id=project_id,
                page_no=1,
                english_sentence="Moon",
                tts_text="Moon",
                visual_prompt="moon",
            )
        )
        session.add(
            PicturebookAsset(
                asset_id="pa_story_library_delete",
                project_id=project_id,
                page_id="pg_story_library_delete",
                asset_type="video",
                path=str(output / "video.mp4"),
            )
        )
        session.add(
            StoryLibraryProjectLink(
                story_id=story["story_id"], version_id=story["current_version_id"], project_id=project_id
            )
        )
    response = client.request("DELETE", f"/story-library/items/{story['story_id']}", json={"confirm_title": "月亮邮差"})
    assert response.status_code == 200, response.text
    assert not output.exists()
    with session_scope(f"sqlite+pysqlite:///{tmp_path / 'story-library.sqlite'}") as session:
        assert session.query(PicturebookProject).filter_by(project_id=project_id).count() == 0
        assert session.query(PicturebookPage).filter_by(project_id=project_id).count() == 0
        assert session.query(PicturebookAsset).filter_by(project_id=project_id).count() == 0


def test_review_submission_returns_observable_text_only_task(tmp_path, monkeypatch) -> None:
    client = _client(tmp_path, monkeypatch)
    story = client.post(
        "/story-library/items", json={"story_type": "original", "title_zh": "月亮邮差", "summary": "一封月亮信"}
    ).json()
    monkeypatch.setattr(
        "taletoon.workbench.runner.runner.submit_story_library_review",
        lambda *, story_id: {
            "task_id": "task_story_review",
            "task_type": "story_library_review",
            "input_summary": {"story_id": story_id},
        },
    )
    response = client.post(f"/story-library/items/{story['story_id']}/review")
    assert response.status_code == 200, response.text
    assert response.json()["task_type"] == "story_library_review"
    assert response.json()["input_summary"] == {"story_id": story["story_id"]}


def test_story_history_and_rejection_are_available(tmp_path, monkeypatch) -> None:
    client = _client(tmp_path, monkeypatch)
    story = client.post(
        "/story-library/items", json={"story_type": "original", "title_zh": "月亮邮差", "summary": "第一版"}
    ).json()
    updated = client.patch(f"/story-library/items/{story['story_id']}", json={"summary": "第二版"})
    assert updated.status_code == 200, updated.text
    history = client.get(f"/story-library/items/{story['story_id']}/versions")
    assert history.status_code == 200, history.text
    assert [row["version_no"] for row in history.json()["versions"]] == [2, 1]
    rejected = client.post(f"/story-library/items/{story['story_id']}/reject", json={"reason": "请补充原文来源"})
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["status"] == "rejected"
    assert client.post(f"/story-library/items/{story['story_id']}/reject", json={"reason": ""}).status_code == 422


def test_deletion_preview_reports_linked_project_titles(tmp_path, monkeypatch) -> None:
    client = _client(tmp_path, monkeypatch)
    story = client.post(
        "/story-library/items", json={"story_type": "original", "title_zh": "月亮邮差", "summary": "一封月亮信"}
    ).json()
    with session_scope(f"sqlite+pysqlite:///{tmp_path / 'story-library.sqlite'}") as session:
        session.add(PicturebookProject(project_id="pb_preview", title="月亮邮差短片", target_word="moon"))
        session.add(
            StoryLibraryProjectLink(
                story_id=story["story_id"], version_id=story["current_version_id"], project_id="pb_preview"
            )
        )
    preview = client.get(f"/story-library/items/{story['story_id']}/deletion-preview")
    assert preview.status_code == 200, preview.text
    assert preview.json()["projects"] == [{"project_id": "pb_preview", "title": "月亮邮差短片"}]


def test_revision_can_reuse_an_uploaded_document(tmp_path, monkeypatch) -> None:
    client = _client(tmp_path, monkeypatch)
    story = client.post(
        "/story-library/items", json={"story_type": "original", "title_zh": "月亮邮差", "summary": "第一版"}
    ).json()
    uploaded = client.post(
        f"/story-library/items/{story['story_id']}/documents", files={"file": ("story.txt", "完整原文", "text/plain")}
    ).json()
    response = client.patch(
        f"/story-library/items/{story['story_id']}", json={"summary": "第二版", "document_id": uploaded["document_id"]}
    )
    assert response.status_code == 200, response.text
    detail = client.get(f"/story-library/items/{story['story_id']}").json()
    assert detail["version"]["content_input_mode"] == "uploaded_document"
    with session_scope(f"sqlite+pysqlite:///{tmp_path / 'story-library.sqlite'}") as session:
        assert session.query(StoryLibraryDocument).filter_by(version_id=detail["version"]["version_id"]).count() == 1


def test_uploaded_document_is_rejected_when_version_has_pasted_text(tmp_path, monkeypatch) -> None:
    client = _client(tmp_path, monkeypatch)
    story = client.post(
        "/story-library/items",
        json={"story_type": "original", "title_zh": "月亮邮差", "summary": "概要", "full_text": "完整原文"},
    ).json()
    response = client.post(
        f"/story-library/items/{story['story_id']}/documents", files={"file": ("story.txt", "另一份原文", "text/plain")}
    )
    assert response.status_code == 422
    assert "二选一" in response.json()["detail"]
