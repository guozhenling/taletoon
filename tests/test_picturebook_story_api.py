from fastapi import FastAPI
from fastapi.testclient import TestClient

from taletoon.api.picturebook_routes import router as picturebook_router
from taletoon.db.repositories import create_local_video_analysis_run, update_local_video_analysis_run
from taletoon.db.session import session_scope


def _configure_env(monkeypatch, tmp_path) -> str:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'db.sqlite'}"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("RAW_ARCHIVE_DIR", str(tmp_path / "raw"))
    return database_url


def _create_local_video_run(
    database_url: str,
    *,
    run_id: str,
    title: str,
    analysis_status: str = "success",
    parse_status: str = "structured",
    summary_json: dict | None = None,
    storyboard_json: dict | None = None,
    visual_style_json: dict | None = None,
    audio_style_json: dict | None = None,
    generation_assets_json: dict | None = None,
    report_path: str | None = None,
    error_message: str | None = None,
) -> None:
    with session_scope(database_url) as session:
        create_local_video_analysis_run(
            session,
            run_id=run_id,
            source_platform="douyin",
            source_title=title,
            source_note=None,
            tags=[],
            original_filename=f"{run_id}.mp4",
            mime_type="video/mp4",
            file_size_bytes=1024,
            base64_size_bytes=1368,
            local_video_path=None,
            retain_video=False,
            model_provider="mimo",
            model_name="mimo-v2.5",
            fps=2.0,
            media_resolution="default",
            analysis_mode="full",
        )
        update_local_video_analysis_run(
            session,
            run_id,
            analysis_status=analysis_status,
            parse_status=parse_status,
            summary_json=summary_json or {},
            storyboard_json=storyboard_json or {},
            visual_style_json=visual_style_json or {},
            audio_style_json=audio_style_json or {},
            generation_assets_json=generation_assets_json or {},
            report_path=report_path,
            error_message=error_message,
        )


def _create_client() -> TestClient:
    app = FastAPI()
    app.include_router(picturebook_router)
    return TestClient(app)


def test_story_project_create_plan_sources_and_quality_flow(tmp_path, monkeypatch) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    _create_local_video_run(
        database_url,
        run_id="run-a",
        title="Warm Garden Story",
        summary_json={"core_template": "问题开场 -> 冒险 -> 收尾"},
        storyboard_json={"shots": [{"summary": "森林入口"}]},
        visual_style_json={"style_summary": "warm watercolor storybook"},
        audio_style_json={"voice": "gentle narrator", "tempo": "medium"},
        generation_assets_json={"character_prompt": "Original rabbit explorer."},
        report_path="/tmp/run-a.md",
    )
    _create_local_video_run(
        database_url,
        run_id="run-b",
        title="Soft Hill Story",
        summary_json={"core_template": "提问开场 -> 解法演示"},
        storyboard_json={"shots": [{"summary": "山坡远景"}]},
        visual_style_json={"style_summary": "soft pastel storybook"},
        audio_style_json={"voice": "gentle narrator", "tempo": "medium"},
        generation_assets_json={"character_prompt": "Original squirrel guide."},
        report_path="/tmp/run-b.md",
    )

    client = _create_client()

    created = client.post(
        "/picturebooks",
        json={
            "title": "小熊找苹果",
            "target_word": "apple",
            "target_word_cn": "苹果",
            "generation_mode": "story_narrative_v1",
            "template_id": "story_narrative_v1",
            "source_local_video_run_ids": ["run-a", "run-b"],
            "primary_source_local_video_run_id": "run-a",
            "topic_name": "小熊找苹果",
            "topic_brief": "小熊在花园里寻找苹果并学会分享。",
            "primary_learning_word": "brave",
            "target_vocabulary": ["bear", "apple", "garden"],
            "target_duration_seconds": 45,
            "page_count": 8,
        },
    )

    assert created.status_code == 200
    project = created.json()["project"]
    project_id = project["project_id"]
    assert project["generation_mode"] == "story_narrative_v1"
    assert project["source_report_ids"] == ["run-a", "run-b"]
    assert project["primary_source_report_id"] == "run-a"
    assert project["story_brief"]["topic_name"] == "小熊找苹果"
    assert project["story_brief"]["primary_learning_word"] == "brave"
    assert project["target_word"] == "brave"

    local_sources = client.get("/picturebooks/sources/local-video", params={"limit": 10, "offset": 0})
    assert local_sources.status_code == 200
    sources_payload = local_sources.json()
    assert sources_payload["total"] == 2
    assert [item["title"] for item in sources_payload["sources"]] == ["Soft Hill Story", "Warm Garden Story"]
    assert sources_payload["sources"][0]["display_name"] == "Soft Hill Story"
    assert sources_payload["sources"][0]["filename"] == "run-b.mp4"
    assert sources_payload["sources"][0]["status"] == "success"
    assert sources_payload["sources"][0]["run_id"] == "run-b"

    planned = client.post(
        f"/picturebooks/{project_id}/plan",
        json={
            "target_word": "apple",
            "target_word_cn": "苹果",
            "generation_mode": "story_narrative_v1",
            "template_id": "story_narrative_v1",
            "source_local_video_run_ids": ["run-a", "run-b"],
            "primary_source_local_video_run_id": "run-a",
            "topic_name": "小熊找苹果",
            "topic_brief": "小熊在花园里寻找苹果并学会分享。",
            "primary_learning_word": "brave",
            "target_vocabulary": ["bear", "apple", "garden"],
            "target_duration_seconds": 45,
            "page_count": 8,
        },
    )

    assert planned.status_code == 200
    planned_payload = planned.json()
    assert len(planned_payload["pages"]) == 8
    assert planned_payload["project"]["generation_mode"] == "story_narrative_v1"
    assert planned_payload["project"]["target_word"] == "brave"
    assert planned_payload["project"]["source_report_ids"] == ["run-a", "run-b"]
    assert planned_payload["project"]["primary_source_report_id"] == "run-a"
    assert planned_payload["project"]["continuity_bible"]
    assert planned_payload["sources"]["aggregated"]["primary_style"]["run_id"] == "run-a"
    assert [item["run_id"] for item in planned_payload["sources"]["reports"]] == ["run-a", "run-b"]

    selected_sources = client.get(f"/picturebooks/{project_id}/sources")
    assert selected_sources.status_code == 200
    selected_payload = selected_sources.json()
    assert selected_payload["project_id"] == project_id
    assert [item["run_id"] for item in selected_payload["reports"]] == ["run-a", "run-b"]
    assert selected_payload["aggregated"]["story_patterns"]["core_template"] == "问题开场 -> 冒险 -> 收尾"

    quality = client.get(f"/picturebooks/{project_id}/quality")
    assert quality.status_code == 200
    quality_payload = quality.json()
    assert quality_payload["project_id"] == project_id
    assert "continuity_issues" in quality_payload
    assert "script_issues" in quality_payload
    assert "prompt_issues" in quality_payload
    assert isinstance(quality_payload["has_blocking_issues"], bool)


def test_picturebook_story_api_returns_readable_errors_for_missing_source_and_project(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    client = _create_client()

    created = client.post(
        "/picturebooks",
        json={
            "title": "故事绘本",
            "target_word": "apple",
            "generation_mode": "story_narrative_v1",
            "template_id": "story_narrative_v1",
            "source_local_video_run_ids": ["missing-run"],
            "primary_source_local_video_run_id": "missing-run",
            "primary_learning_word": "apple",
            "target_vocabulary": ["garden"],
            "page_count": 8,
        },
    )
    assert created.status_code == 200
    project_id = created.json()["project"]["project_id"]

    planned = client.post(
        f"/picturebooks/{project_id}/plan",
        json={
            "target_word": "apple",
            "generation_mode": "story_narrative_v1",
            "template_id": "story_narrative_v1",
            "source_local_video_run_ids": ["missing-run"],
            "primary_source_local_video_run_id": "missing-run",
            "primary_learning_word": "apple",
            "target_vocabulary": ["garden"],
            "page_count": 8,
        },
    )
    assert planned.status_code == 400
    assert "本地视频拆解记录不存在" in planned.json()["detail"]

    sources = client.get(f"/picturebooks/{project_id}/sources")
    assert sources.status_code == 400
    assert "本地视频拆解记录不存在" in sources.json()["detail"]

    missing_quality = client.get("/picturebooks/pb_missing/quality")
    assert missing_quality.status_code == 404
    assert missing_quality.json()["detail"] == "绘本项目不存在。"


def test_picturebook_story_api_keeps_legacy_plan_requests_working(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    client = _create_client()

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
    payload = planned.json()
    assert len(payload["pages"]) == 4
    assert payload["project"]["generation_mode"] == "legacy"
    assert payload["project"]["source_report_ids"] == []
    assert payload.get("sources") == {"reports": [], "aggregated": {}}
