from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import threading

from fastapi import FastAPI
from fastapi.testclient import TestClient

from taletoon.api.fairy_tale_routes import router as fairy_tale_router
from taletoon.api.picturebook_routes import router as picturebook_router
from taletoon.api.workbench_routes import router as workbench_router
from taletoon.db.models import (
    AutonomousProductionSubmission,
    FairyTaleComicPage,
    FairyTaleComicPanel,
    FairyTaleVisualVersion,
    PicturebookAsset,
    PicturebookProject,
)
from taletoon.db.session import session_scope
from taletoon.picturebook.comic_asset_repository import comic_asset_metadata
from taletoon.picturebook.fairy_tale_repositories import confirm_adaptation, create_story_adaptation
from taletoon.picturebook.fairy_tale_service import build_adaptation_draft, build_episode_plan, compute_plan_hash
from taletoon.story_library.repositories import create_review, create_story_draft
from taletoon.story_library.schemas import StoryLibraryCreateRequest
from taletoon.story_library.service import approve_story


def _configure_env(monkeypatch, tmp_path) -> str:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'db.sqlite'}"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("RAW_ARCHIVE_DIR", str(tmp_path / "raw"))
    return database_url


def _configure_production_models(monkeypatch) -> None:
    for name, value in {
        "LLM_API_KEY": "test-llm",
        "IMAGE_API_KEY": "test-image",
        "IMAGE_CANVAS_SIZE": "1920x1080",
        "TTS_API_KEY": "test-tts",
        "MULTIMODAL_ENABLED": "true",
        "MULTIMODAL_BASE_URL": "https://multimodal.test/v1",
        "MULTIMODAL_API_KEY": "test-multimodal",
    }.items():
        monkeypatch.setenv(name, value)


def _create_client() -> TestClient:
    app = FastAPI()
    # fairy-tale router first so static /fairy-tale-* paths win over /{project_id}.
    app.include_router(fairy_tale_router)
    app.include_router(workbench_router)
    app.include_router(picturebook_router)
    return TestClient(app)


def test_voice_catalog_and_preview_routes_never_invoke_provider(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    from taletoon.picturebook.schemas import AudioBytesResult
    from taletoon.picturebook.voice_catalog import seed_fairy_tale_voice_previews

    seed_fairy_tale_voice_previews(
        provider=lambda *_args: AudioBytesResult(
            audio_bytes=b"cached-preview", duration_ms=500, mime_type="audio/mpeg", extension=".mp3"
        )
    )

    provider_calls = 0

    def fail_if_called(*_args):
        nonlocal provider_calls
        provider_calls += 1
        raise AssertionError("paid TTS called")

    monkeypatch.setattr("taletoon.picturebook.voice_catalog._default_tts_provider", fail_if_called)
    client = _create_client()
    catalog_response = client.get("/picturebooks/fairy-tale-voices")
    preview_response = client.get("/picturebooks/fairy-tale-voices/coral/preview")

    assert catalog_response.status_code == 200, catalog_response.text
    voices = catalog_response.json()["voices"]
    assert {item["language"] for item in voices} == {"en", "zh"}
    assert all(item["preview_url"] and item["preview_available"] for item in voices)
    assert preview_response.status_code == 200, preview_response.text
    assert preview_response.content == b"cached-preview"
    assert provider_calls == 0


def test_unknown_voice_preview_returns_404(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    response = _create_client().get("/picturebooks/fairy-tale-voices/unknown/preview")

    assert response.status_code == 404


def test_traversal_voice_preview_returns_404(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    response = _create_client().get("/picturebooks/fairy-tale-voices/..%2Foutside/preview")

    assert response.status_code == 404


def test_known_unseeded_voice_preview_returns_409(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    response = _create_client().get("/picturebooks/fairy-tale-voices/chloe/preview")

    assert response.status_code == 409


def test_comic_page_api_serializes_failure_diagnostics_and_retry_target(tmp_path, monkeypatch) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    with session_scope(database_url) as session:
        session.add(
            PicturebookProject(
                project_id="project",
                title="童话",
                target_word="",
                generation_mode="fairy_tale_comic_v2",
            )
        )
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        raw_path = tmp_path / "raw.png"
        raw_path.write_bytes(b"raw")
        session.add(
            PicturebookAsset(
                asset_id="raw-asset",
                project_id="project",
                asset_type="raw_image",
                path=str(raw_path),
                asset_metadata=comic_asset_metadata(
                    adaptation_id="adaptation",
                    visual_version_id="visual",
                    comic_page_id="page",
                    asset_role="raw_image",
                    actual_size=[1024, 1024],
                    audit_status="failed",
                    audit_code="image_aspect_ratio_mismatch",
                ),
            )
        )
        session.add(
            FairyTaleComicPage(
                comic_page_id="page",
                episode_id="episode",
                visual_version_id="visual",
                page_no=1,
                layout_template="landscape_quad_v2",
                canvas_aspect_ratio="16:9",
                panel_aspect_ratio="16:9",
                status="confirmed",
                prompt_asset_id="prompt",
                reference_asset_ids_json=["hero-sheet"],
                visual_audit_json={
                    "status": "failed",
                    "code": "image_aspect_ratio_mismatch",
                    "canvas_contract": {"requested_size": "1920x1080", "render_size": [1920, 1080]},
                    "reference_set_hash": "refs-v1",
                },
            )
        )
        session.add(
            FairyTaleComicPanel(
                panel_id="panel",
                comic_page_id="page",
                panel_no=1,
                character_ids_json=["hero"],
                action="主角出现",
                state_snapshot_json={
                    "character_contract": {
                        "required_character_ids": ["hero"],
                        "forbidden_character_ids": [],
                    }
                },
            )
        )

    response = _create_client().get("/picturebooks/project/comic-pages", params={"visual_version_id": "visual"})
    assert response.status_code == 200, response.text
    page = response.json()["comic_pages"][0]
    assert page["canvas_contract"]["requested_size"] == "1920x1080"
    assert page["required_character_ids"] == ["hero"]
    assert page["forbidden_character_ids"] == []
    assert page["reference_asset_ids"] == ["hero-sheet"]
    assert page["reference_set_hash"] == "refs-v1"
    assert page["raw_image_asset"]["asset_id"] == "raw-asset"
    assert page["raw_image_asset"]["width"] == 1024
    assert page["image_audit"]["code"] == "image_aspect_ratio_mismatch"
    assert page["retry_eligible"] is True


def test_legacy_comic_page_is_readable_as_unverified_without_mutating_file(tmp_path, monkeypatch) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    legacy_path = tmp_path / "legacy.png"
    legacy_path.write_bytes(b"historical")
    with session_scope(database_url) as session:
        session.add(
            PicturebookProject(
                project_id="project",
                title="旧绘本",
                target_word="",
                generation_mode="fairy_tale_comic_v2",
            )
        )
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual",
                project_id="project",
                adaptation_id="adaptation",
                version_no=1,
                style_preset="storybook_comic_v1",
                status="approved",
                design_spec_json={},
            )
        )
        session.add(
            PicturebookAsset(
                asset_id="legacy-image",
                project_id="project",
                asset_type="image",
                path=str(legacy_path),
                asset_metadata={},
            )
        )
        session.add(
            FairyTaleComicPage(
                comic_page_id="page",
                episode_id="episode",
                visual_version_id="visual",
                page_no=1,
                status="confirmed",
                image_asset_id="legacy-image",
                visual_audit_json={},
            )
        )

    page = (
        _create_client()
        .get("/picturebooks/project/comic-pages", params={"visual_version_id": "visual"})
        .json()["comic_pages"][0]
    )
    assert page["image_audit"]["status"] == "legacy_unverified"
    assert page["retry_eligible"] is False
    assert legacy_path.read_bytes() == b"historical"


def _api_storyboard_frames(beat_ids: list[str]) -> list[dict]:
    frames = []
    for index, beat_id in enumerate(beat_ids, start=1):
        phases = ("setup", "action", "reaction")
        if index == len(beat_ids):
            phases = (*phases, "resolution", "epilogue")
        for phase in phases:
            frames.append(
                {
                    "frame_no": len(frames) + 1,
                    "story_beat_id": beat_id,
                    "narrative_beat_id": f"nb_{index:02d}_{phase}",
                    "source_beat_ids": [beat_id],
                    "source_fact_ids": [beat_id],
                    "narrative_bridge_ids": [f"bridge_{index:03d}"],
                    "required_character_ids": ["pig_1"],
                    "forbidden_character_ids": [],
                    "named_actor_ids": ["pig_1"],
                    "background_extras": "none",
                    "scene_role": "story_action",
                    "characters_on_screen": [{"character_id": "pig_1", "name": "Pip"}],
                    "visible_characters": ["pig_1"],
                    "location": "fairy tale setting",
                    "visual_action": f"{beat_id} action",
                    "narration": f"{beat_id} action",
                    "subtitle_text": f"{beat_id} action",
                    "camera_direction": "landscape medium shot",
                    "image_prompt": {"prompt": "landscape 16:9", "negative": "extra character"},
                    "tts_style": {"voice": "alloy", "speed": 1.0},
                    "previous_state": {"cause": "before"},
                    "next_state": {"effect": "after"},
                    "causal_link": {"cause": "before", "effect": "after"},
                }
            )
    return frames


def _planning_chat(draft):  # noqa: ANN001
    beat_ids = [beat.beat_id for beat in draft.story_map]

    def chat(messages, **_kwargs):  # noqa: ANN001
        if '"episodes"' in messages[-1]["content"]:
            return {
                "episodes": [
                    {
                        "episode_no": 1,
                        "title": "完整故事",
                        "start_story_beat_id": beat_ids[0],
                        "end_story_beat_id": beat_ids[-1],
                        "summary": "完整故事",
                        "opening_state": {},
                        "closing_state": {},
                        "ending_type": "final_resolution",
                        "is_final_episode": True,
                    }
                ]
            }
        return {"frames": _api_storyboard_frames(beat_ids)}

    return chat


def _create_confirmed_storyboard_project(
    client: TestClient,
    database_url: str,
    *,
    project_pacing_preference: str,
    adaptation_pacing_preference: str | None = None,
) -> tuple[str, str, str]:
    project = client.post(
        "/picturebooks/fairy-tale-projects",
        json={"source_id": "three_little_pigs", "age_range": "3-5", "pacing_preference": project_pacing_preference},
    )
    assert project.status_code == 200, project.text
    project_id = project.json()["project_id"]
    with session_scope(database_url) as session:
        draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5")
        draft = build_episode_plan(
            draft,
            pacing_preference=adaptation_pacing_preference or project_pacing_preference,
            chat_json_fn=_planning_chat(draft),
        )
        plan_hash = compute_plan_hash(draft)
        record = create_story_adaptation(session, project_id=project_id, draft=draft, plan_hash=plan_hash)
        confirm_adaptation(session, record.adaptation_id)
        return project_id, record.adaptation_id, plan_hash


def test_fairy_tale_sources_returns_reviewed_catalog(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    client = _create_client()
    resp = client.get("/picturebooks/fairy-tale-sources")
    assert resp.status_code == 200
    data = resp.json()
    assert any(s["source_id"] == "three_little_pigs" for s in data["sources"])
    three = next(s for s in data["sources"] if s["source_id"] == "three_little_pigs")
    assert three["public_domain_review_status"] == "reviewed"
    assert three["summary"]
    assert len(three["summary"]) <= 140
    assert three["character_count"] == len(three["characters"])
    assert three["source_beat_count"] == len(three["source_beats"])
    assert three["production_eligible"] is True
    assert three["source_beats"]


def test_voice_catalog_offers_voices_without_cached_previews(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    voices = _create_client().get("/picturebooks/fairy-tale-voices").json()["voices"]

    assert {item["language"] for item in voices} == {"en", "zh"}
    assert all(item["preview_available"] is False and item["preview_url"] == "" for item in voices)


def test_autonomous_production_refuses_to_start_without_required_models(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    for name in ("LLM_API_KEY", "IMAGE_API_KEY", "TTS_API_KEY", "OPENAI_API_KEY", "MULTIMODAL_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    response = _create_client().post(
        "/picturebooks/fairy-tale-projects/autonomous-production",
        json={"source_id": "three_little_pigs", "settings": {"pacing": "brisk"}},
    )

    assert response.status_code == 400
    detail = response.json()["detail"]
    for label in ("文本模型", "图片模型", "图片尺寸", "多模态模型", "配音模型"):
        assert label in detail


def test_autonomous_production_returns_redacted_canonical_parent_task(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    _configure_production_models(monkeypatch)
    client = _create_client()
    payload = {
        "source_id": "three_little_pigs",
        "idempotency_key": "autonomous-three-little-pigs",
        "settings": {
            "pacing": "brisk",
            "english_voice": {"voice": "alloy"},
        },
    }

    first = client.post("/picturebooks/fairy-tale-projects/autonomous-production", json=payload)
    second = client.post("/picturebooks/fairy-tale-projects/autonomous-production", json=payload)
    different_settings = client.post(
        "/picturebooks/fairy-tale-projects/autonomous-production",
        json={**payload, "settings": {"pacing": "relaxed"}},
    )
    different_source = client.post(
        "/picturebooks/fairy-tale-projects/autonomous-production",
        json={**payload, "source_id": "little_red_cap"},
    )
    removed_field = client.post(
        "/picturebooks/fairy-tale-projects/autonomous-production",
        json={"source_id": "three_little_pigs", "settings": {"page_count": 8}},
    )
    credential_field = client.post(
        "/picturebooks/fairy-tale-projects/autonomous-production",
        json={
            "source_id": "three_little_pigs",
            "settings": {"english_voice": {"voice": "alloy", "api_key": "do-not-expose"}},
        },
    )

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert first.json()["task_id"] == second.json()["task_id"]
    assert first.json()["project_id"] == second.json()["project_id"]
    assert len(first.json()) == 3
    assert different_settings.status_code == 409
    assert different_source.status_code == 409
    assert removed_field.status_code == 400
    assert credential_field.status_code == 200
    assert "do-not-expose" not in credential_field.text


def test_concurrent_autonomous_api_requests_create_one_project_and_task(tmp_path, monkeypatch) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    _configure_production_models(monkeypatch)
    from taletoon.api import fairy_tale_routes

    _create_client().get("/picturebooks/fairy-tale-sources")
    monkeypatch.setattr(
        fairy_tale_routes.runner,
        "_start_picturebook_production_thread",
        lambda *_args, **_kwargs: None,
    )
    request = fairy_tale_routes.AutonomousProductionRequest(
        source_id="three_little_pigs",
        settings={"pacing": "brisk"},
        idempotency_key="concurrent-autonomous-project",
    )
    barrier = threading.Barrier(2)

    def submit() -> dict:
        barrier.wait(timeout=60)
        return fairy_tale_routes.create_autonomous_fairy_tale_production(request)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: submit(), range(2)))

    assert {result["task_id"] for result in results} == {results[0]["task_id"]}
    assert {result["project_id"] for result in results} == {results[0]["project_id"]}
    with session_scope(database_url) as session:
        assert session.query(PicturebookProject).filter_by(generation_mode="fairy_tale_comic_v2").count() == 1
        assert session.query(AutonomousProductionSubmission).count() == 1


def test_fairy_tale_sources_searches_aliases_and_returns_canonical_detail(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    client = _create_client()

    search = client.get("/picturebooks/fairy-tale-sources", params={"query": "小红帽"})
    assert search.status_code == 200, search.text
    source = search.json()["sources"][0]
    assert source["source_id"] == "little_red_cap"
    assert source["default_edition_label"]

    detail = client.get("/picturebooks/fairy-tale-sources/little_red_cap")
    assert detail.status_code == 200, detail.text
    detail_source = detail.json()["source"]
    assert detail_source["story_contract"]["conflict_motive"]
    assert detail_source["summary"]
    assert detail_source["production_eligible"] is True
    assert detail_source["characters"]
    assert detail_source["source_beats"]


def test_fairy_tale_projects_lists_resumable_project_metadata(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    client = _create_client()
    created = client.post("/picturebooks/fairy-tale-projects", json={"source_id": "three_little_pigs"})
    assert created.status_code == 200

    response = client.get("/picturebooks/fairy-tale-projects")

    assert response.status_code == 200, response.text
    project = next(item for item in response.json()["projects"] if item["project_id"] == created.json()["project_id"])
    assert project["source_id"] == "three_little_pigs"
    assert project["generation_mode"] == "fairy_tale_comic_v2"


def test_production_status_returns_each_episode_for_confirmed_plan(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    from taletoon.picturebook.fairy_tale_repositories import confirm_adaptation, create_story_adaptation
    from taletoon.picturebook.fairy_tale_service import build_adaptation_draft, build_episode_plan, compute_plan_hash

    client = _create_client()
    project_id = client.post("/picturebooks/fairy-tale-projects", json={"source_id": "three_little_pigs"}).json()[
        "project_id"
    ]
    with session_scope(f"sqlite+pysqlite:///{tmp_path / 'db.sqlite'}") as session:
        draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5")
        plan = build_episode_plan(draft, pacing_preference="serial", chat_json_fn=_planning_chat(draft))
        record = create_story_adaptation(session, project_id=project_id, draft=plan, plan_hash=compute_plan_hash(plan))
        confirm_adaptation(session, record.adaptation_id)
    response = client.get(f"/picturebooks/fairy-tale-projects/{project_id}/production-status")
    assert response.status_code == 200, response.text
    assert response.json()["episodes"]
    assert all(item["ready"] for item in response.json()["episodes"])
    assert response.json()["effective_pacing_preference"] == "serial"
    assert response.json()["effective_production_scope"] == "episode"


def test_production_status_uses_confirmed_adaptation_pacing_for_effective_scope(tmp_path, monkeypatch) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    client = _create_client()
    project_id, _, _ = _create_confirmed_storyboard_project(
        client,
        database_url,
        project_pacing_preference="serial",
        adaptation_pacing_preference="long",
    )

    response = client.get(f"/picturebooks/fairy-tale-projects/{project_id}/production-status")

    assert response.status_code == 200, response.text
    assert response.json()["effective_pacing_preference"] == "long"
    assert response.json()["effective_production_scope"] == "full_story"


def test_picturebook_asset_preview_serves_only_controlled_output_assets(tmp_path, monkeypatch) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    project_dir = tmp_path / "outputs" / "picturebooks" / "project" / "comic-v1" / "characters"
    project_dir.mkdir(parents=True)
    image_path = project_dir / "frog-default-turnaround.png"
    image_path.write_bytes(b"preview-image")
    outside_path = tmp_path / "outside.png"
    outside_path.write_bytes(b"outside")

    with session_scope(database_url) as session:
        session.add(PicturebookProject(project_id="project", title="青蛙王子", target_word=""))
        session.add(
            PicturebookAsset(
                asset_id="safe-asset",
                project_id="project",
                asset_type="image",
                path=str(image_path),
                mime_type="image/png",
            )
        )
        session.add(
            PicturebookAsset(
                asset_id="unsafe-asset",
                project_id="project",
                asset_type="image",
                path=str(outside_path),
                mime_type="image/png",
            )
        )

    client = _create_client()
    safe = client.get("/picturebooks/assets/safe-asset/file")
    unsafe = client.get("/picturebooks/assets/unsafe-asset/file")

    assert safe.status_code == 200, safe.text
    assert safe.content == b"preview-image"
    assert unsafe.status_code == 404


def test_approved_original_story_is_selectable_and_project_keeps_version_snapshot(tmp_path, monkeypatch) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    with session_scope(database_url) as session:
        item = create_story_draft(
            session,
            StoryLibraryCreateRequest(
                story_type="original",
                title_zh="月亮邮差",
                summary="小兔送月亮信",
                source_mode="author_full_text",
                full_text="小兔带着一封月亮信穿过森林，最终把信安全送到朋友手中。",
            ),
        )
        create_review(
            session,
            item.current_version_id,
            {
                "risk_level": "low",
                "characters": [{"character_id": "rabbit", "name": "小兔", "role": "主角", "goal": "送信"}],
                "required_beats": [{"beat_id": "start", "title": "开始", "summary": "小兔出发"}],
                "story_map": [{"beat_id": "start", "summary": "小兔出发并安全送信", "order": 1}],
                "fidelity_result": {"production_eligible": True, "blockers": [], "advisories": []},
            },
        )
        item.status = "review_ready"
        approve_story(session, item.story_id)
        story_id, version_id = item.story_id, item.current_version_id
    client = _create_client()
    sources = client.get("/picturebooks/fairy-tale-sources", params={"query": "月亮"}).json()["sources"]
    assert any(source["source_id"] == story_id and source["origin_kind"] == "original" for source in sources)
    detail = client.get(f"/picturebooks/fairy-tale-sources/{story_id}")
    assert detail.status_code == 200, detail.text
    project = client.post("/picturebooks/fairy-tale-projects", json={"source_id": story_id})
    assert project.status_code == 200, project.text
    assert project.json()["story_library_version_id"] == version_id


def test_create_project_rejects_teaching_fields_with_422(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    client = _create_client()
    # passing forbidden teaching/limit fields must 422 with the field name
    for field, value in [
        ("target_word", "house"),
        ("learning_pattern", "This house is strong."),
        ("learning_vocabulary", ["house", "brick"]),
        ("target_duration_seconds", 45),
        ("page_count", 8),
    ]:
        payload = {"source_id": "three_little_pigs", "age_range": "3-5"}
        payload[field] = value
        resp = client.post("/picturebooks/fairy-tale-projects", json=payload)
        assert resp.status_code == 422, field


def test_full_flow_sources_draft_plan_storyboard_accept(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    from taletoon.api import fairy_tale_routes
    from taletoon.picturebook.fairy_tale_catalog import get_fairy_tale_source

    beat_ids = [beat.beat_id for beat in get_fairy_tale_source("three_little_pigs").source_beats]

    def chat_json(messages, **kwargs):  # noqa: ANN001, ANN003
        prompt = messages[-1]["content"]
        if "来源:" in prompt:
            return {
                "full_synopsis": "完整故事",
                "story_map": [
                    {"beat_id": item, "summary": item, "order": index} for index, item in enumerate(beat_ids, 1)
                ],
                "character_bible": [],
            }
        if "pacing_preference" in prompt:
            return {
                "episodes": [
                    {
                        "episode_no": 1,
                        "title": "上集",
                        "start_story_beat_id": beat_ids[0],
                        "end_story_beat_id": beat_ids[8],
                        "summary": "前半段",
                        "opening_state": {},
                        "closing_state": {},
                        "ending_type": "hook",
                        "is_final_episode": False,
                    },
                    {
                        "episode_no": 2,
                        "title": "下集",
                        "start_story_beat_id": beat_ids[9],
                        "end_story_beat_id": beat_ids[-1],
                        "summary": "后半段",
                        "opening_state": {},
                        "closing_state": {},
                        "ending_type": "final_resolution",
                        "is_final_episode": True,
                    },
                ]
            }
        return {"frames": _api_storyboard_frames(beat_ids)}

    monkeypatch.setattr(fairy_tale_routes, "_runtime_chat_json", chat_json)
    client = _create_client()

    # create project (no teaching fields)
    create = client.post(
        "/picturebooks/fairy-tale-projects",
        json={"source_id": "three_little_pigs", "age_range": "3-5", "pacing_preference": "serial"},
    )
    assert create.status_code == 200, create.text
    project_id = create.json()["project_id"]

    # story draft uses an explicit, complete LLM fixture.
    draft = client.post(f"/picturebooks/{project_id}/story-draft", json={"pacing_preference": "serial"})
    assert draft.status_code == 200, draft.text
    body = draft.json()
    assert body["story_map"]
    assert body["quality_result"]["blocked"] is False

    # episode plan
    plan = client.post(f"/picturebooks/{project_id}/episode-plan", json={"pacing_preference": "serial"})
    assert plan.status_code == 200, plan.text
    plan_body = plan.json()
    assert len(plan_body["episodes"]) >= 2
    plan_hash = plan_body["plan_hash"]
    adaptation_id = plan_body["adaptation_id"]

    # read storyboard
    sb = client.get(f"/picturebooks/{project_id}/storyboard")
    assert sb.status_code == 200, sb.text
    assert sb.json()["episodes"]

    # accept plan
    accept = client.post(
        f"/picturebooks/{project_id}/storyboard/accept",
        json={"adaptation_id": adaptation_id, "plan_hash": plan_hash},
    )
    assert accept.status_code == 200, accept.text
    assert accept.json()["status"] == "confirmed"


def test_runtime_routes_use_configured_json_chat_for_story_and_storyboards(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    from taletoon.api import fairy_tale_routes
    from taletoon.picturebook.fairy_tale_catalog import get_fairy_tale_source

    calls = []
    beat_ids = [beat.beat_id for beat in get_fairy_tale_source("three_little_pigs").source_beats]

    def chat_json(messages, **kwargs):  # noqa: ANN001, ANN003
        calls.append(messages)
        prompt = messages[-1]["content"]
        if "source_id" in prompt or "来源:" in prompt:
            return {
                "full_synopsis": "三只小猪学会合作，安全住进砖屋。",
                "story_map": [
                    {"beat_id": key, "summary": key, "order": index} for index, key in enumerate(beat_ids, 1)
                ],
                "character_bible": [{"character_id": "pig_1", "name": "Pip", "role": "builder", "goal": "安全的家"}],
            }
        if "story_map" in prompt:
            return {
                "episodes": [
                    {
                        "episode_no": 1,
                        "title": "完整故事",
                        "start_story_beat_id": beat_ids[0],
                        "end_story_beat_id": beat_ids[-1],
                        "summary": "完整故事",
                        "opening_state": {},
                        "closing_state": {},
                        "ending_type": "final_resolution",
                        "is_final_episode": True,
                    }
                ]
            }
        return {"frames": _api_storyboard_frames(beat_ids)}

    monkeypatch.setattr(fairy_tale_routes, "_runtime_chat_json", chat_json)
    client = _create_client()
    project_id = client.post("/picturebooks/fairy-tale-projects", json={"source_id": "three_little_pigs"}).json()[
        "project_id"
    ]
    assert client.post(f"/picturebooks/{project_id}/story-draft", json={}).status_code == 200
    assert client.post(f"/picturebooks/{project_id}/episode-plan", json={}).status_code == 200
    assert len(calls) >= 2


def test_episode_plan_task_returns_immediately_and_persists_result(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    from taletoon.api import fairy_tale_routes
    from taletoon.picturebook.fairy_tale_catalog import get_fairy_tale_source
    from taletoon.workbench.runner import runner

    beat_ids = [beat.beat_id for beat in get_fairy_tale_source("three_little_pigs").source_beats]

    def chat_json(messages, **kwargs):  # noqa: ANN001, ANN003
        prompt = messages[-1]["content"]
        if "来源:" in prompt:
            return {
                "full_synopsis": "完整故事",
                "story_map": [
                    {"beat_id": item, "summary": item, "order": index} for index, item in enumerate(beat_ids, 1)
                ],
                "character_bible": [],
            }
        if "pacing_preference" in prompt:
            return {
                "episodes": [
                    {
                        "episode_no": 1,
                        "title": "完整故事",
                        "start_story_beat_id": beat_ids[0],
                        "end_story_beat_id": beat_ids[-1],
                        "summary": "完整故事",
                        "opening_state": {},
                        "closing_state": {},
                        "ending_type": "final_resolution",
                        "is_final_episode": True,
                    }
                ]
            }
        return {"frames": _api_storyboard_frames(beat_ids)}

    monkeypatch.setattr(fairy_tale_routes, "_runtime_chat_json", chat_json)
    client = _create_client()
    project_id = client.post("/picturebooks/fairy-tale-projects", json={"source_id": "three_little_pigs"}).json()[
        "project_id"
    ]
    assert client.post(f"/picturebooks/{project_id}/story-draft", json={}).status_code == 200

    response = client.post(f"/picturebooks/{project_id}/episode-plan-task", json={})

    assert response.status_code == 200, response.text
    task = response.json()
    assert task["task_type"] == "fairy_tale_episode_plan"
    assert task["task_id"]
    assert runner.wait_for_completion(task["task_id"], timeout=60)
    finished = runner.get_task(task["task_id"])
    assert finished["status"] == "succeeded", finished
    assert finished["result_summary"]["episode_count"] == 1
    events = runner.get_task_events(task["task_id"])
    messages = [event["message"] for event in events]
    assert any("调用模型生成分集边界" in message for message in messages)
    assert any("逐集生成分镜" in message for message in messages)
    assert any("校验并保存" in message for message in messages)
    assert client.get(f"/picturebooks/{project_id}/storyboard").json()["episodes"]


def test_episode_plan_task_preserves_stable_revision_status_on_planning_failure(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    from taletoon.api import fairy_tale_routes
    from taletoon.picturebook.fairy_tale_catalog import get_fairy_tale_source
    from taletoon.workbench.runner import runner

    beat_ids = [beat.beat_id for beat in get_fairy_tale_source("three_little_pigs").source_beats]

    def chat_json(messages, **kwargs):  # noqa: ANN001, ANN003
        prompt = messages[-1]["content"]
        if "来源:" in prompt:
            return {
                "full_synopsis": "完整故事",
                "story_map": [
                    {"beat_id": item, "summary": item, "order": index} for index, item in enumerate(beat_ids, 1)
                ],
                "character_bible": [],
            }
        if "pacing_preference" in prompt:
            return {
                "episodes": [
                    {
                        "episode_no": 1,
                        "title": "完整故事",
                        "start_story_beat_id": beat_ids[0],
                        "end_story_beat_id": beat_ids[-1],
                        "summary": "完整故事",
                        "opening_state": {},
                        "closing_state": {},
                        "ending_type": "final_resolution",
                        "is_final_episode": True,
                    }
                ]
            }
        return {"frames": []}

    monkeypatch.setattr(fairy_tale_routes, "_runtime_chat_json", chat_json)
    client = _create_client()
    project_id = client.post("/picturebooks/fairy-tale-projects", json={"source_id": "three_little_pigs"}).json()[
        "project_id"
    ]
    assert client.post(f"/picturebooks/{project_id}/story-draft", json={}).status_code == 200

    task = client.post(f"/picturebooks/{project_id}/episode-plan-task", json={}).json()
    assert runner.wait_for_completion(task["task_id"], timeout=60)
    finished = runner.get_task(task["task_id"])

    assert finished["status"] == "failed"
    assert finished["error_code"] == "storyboard_density_insufficient"
    assert finished["error_payload"]["status"] == "storyboard_revision_required"
    assert finished["error_payload"]["remediation"]


def test_story_draft_surfaces_planning_failure_instead_of_persisting_fallback(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    from taletoon.api import fairy_tale_routes

    monkeypatch.setattr(
        fairy_tale_routes,
        "_runtime_chat_json",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("provider unavailable")),
    )
    client = _create_client()
    project_id = client.post("/picturebooks/fairy-tale-projects", json={"source_id": "little_red_cap"}).json()[
        "project_id"
    ]

    response = client.post(f"/picturebooks/{project_id}/story-draft", json={})

    assert response.status_code == 422
    assert "未创建可生产的降级计划" in response.json()["detail"]


def test_episode_plan_returns_contract_revision_error_without_persisting_empty_plan(tmp_path, monkeypatch) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    from taletoon.api import fairy_tale_routes
    from taletoon.picturebook.fairy_tale_catalog import get_fairy_tale_source
    from taletoon.picturebook.fairy_tale_repositories import get_latest_adaptation

    beat_ids = [beat.beat_id for beat in get_fairy_tale_source("three_little_pigs").source_beats]

    def chat_json(messages, **_kwargs):  # noqa: ANN001
        prompt = messages[-1]["content"]
        if "来源:" in prompt:
            return {
                "full_synopsis": "完整故事",
                "story_map": [
                    {"beat_id": beat_id, "summary": beat_id, "order": index}
                    for index, beat_id in enumerate(beat_ids, start=1)
                ],
                "character_bible": [],
            }
        if '"episodes"' in prompt:
            return {
                "episodes": [
                    {
                        "episode_no": 1,
                        "title": "完整故事",
                        "start_story_beat_id": beat_ids[0],
                        "end_story_beat_id": beat_ids[-1],
                        "summary": "完整故事",
                        "opening_state": {},
                        "closing_state": {},
                        "ending_type": "final_resolution",
                        "is_final_episode": True,
                    }
                ]
            }
        return {"frames": []}

    monkeypatch.setattr(fairy_tale_routes, "_runtime_chat_json", chat_json)
    client = _create_client()
    project_id = client.post("/picturebooks/fairy-tale-projects", json={"source_id": "three_little_pigs"}).json()[
        "project_id"
    ]
    assert client.post(f"/picturebooks/{project_id}/story-draft", json={}).status_code == 200

    response = client.post(f"/picturebooks/{project_id}/episode-plan", json={})

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "storyboard_density_insufficient"
    assert response.json()["detail"]["status"] == "storyboard_revision_required"
    with session_scope(database_url) as session:
        assert get_latest_adaptation(session, project_id).version == 1


def test_accept_rejects_unconfirmed_and_stale_hash(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    client = _create_client()
    create = client.post(
        "/picturebooks/fairy-tale-projects",
        json={"source_id": "three_little_pigs", "age_range": "3-5"},
    )
    project_id = create.json()["project_id"]
    client.post(f"/picturebooks/{project_id}/story-draft", json={})

    # accept with a bogus hash before any plan exists -> readable error
    accept = client.post(
        f"/picturebooks/{project_id}/storyboard/accept",
        json={"adaptation_id": "bogus", "plan_hash": "stale-hash"},
    )
    assert accept.status_code in (400, 404, 409)

    # nonexistent project
    accept_missing = client.post(
        "/picturebooks/no-such-project/storyboard/accept",
        json={"adaptation_id": "x", "plan_hash": "y"},
    )
    assert accept_missing.status_code in (400, 404, 409)


def test_accept_rejects_a_persisted_fidelity_failure(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    client = _create_client()
    project_id = client.post("/picturebooks/fairy-tale-projects", json={"source_id": "three_little_pigs"}).json()[
        "project_id"
    ]
    from taletoon.db.models import PicturebookProject
    from taletoon.picturebook.fairy_tale_repositories import create_story_adaptation
    from taletoon.picturebook.fairy_tale_service import build_adaptation_draft, build_episode_plan, compute_plan_hash

    with session_scope(f"sqlite+pysqlite:///{tmp_path / 'db.sqlite'}") as session:
        draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5")
        draft = build_episode_plan(draft, chat_json_fn=_planning_chat(draft))
        draft = draft.model_copy(
            update={"fidelity_result": {"production_eligible": False, "blockers": [{"code": "fidelity.test"}]}}
        )
        record = create_story_adaptation(
            session, project_id=project_id, draft=draft, plan_hash=compute_plan_hash(draft)
        )
        adaptation_id, plan_hash = record.adaptation_id, record.plan_hash
        session.query(PicturebookProject).filter_by(project_id=project_id).one()
    response = client.post(
        f"/picturebooks/{project_id}/storyboard/accept", json={"adaptation_id": adaptation_id, "plan_hash": plan_hash}
    )
    assert response.status_code == 400
    assert "忠实性" in response.json()["detail"]


def test_quality_gate_error_includes_rule_code_and_location() -> None:
    from taletoon.api.fairy_tale_routes import _quality_gate_error

    error = _quality_gate_error(
        {
            "issues": [
                {
                    "code": "quality.fact_ledger_incomplete",
                    "message": "事实账本必须覆盖完整故事地图",
                    "beat_id": "arrival",
                }
            ],
        },
        None,
    )

    assert error.status_code == 400
    assert "quality.fact_ledger_incomplete" in error.detail
    assert "节点 arrival" in error.detail


def test_create_project_rejects_unreviewed_or_unknown_source(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    client = _create_client()
    resp = client.post(
        "/picturebooks/fairy-tale-projects",
        json={"source_id": "does_not_exist", "age_range": "3-5"},
    )
    assert resp.status_code in (400, 422)


def test_fairy_tale_project_request_defaults_to_landscape_output() -> None:
    from taletoon.api.fairy_tale_routes import FairyTaleProjectCreateRequest

    assert FairyTaleProjectCreateRequest(source_id="story").aspect_ratio == "16:9"


def test_series_api_path_is_registered_alongside_legacy_fairy_tale_routes(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    response = _create_client().get("/picturebooks/fairy-tale-series/missing/overview")
    assert response.status_code != 405


def test_comic_full_story_request_forwards_scope_without_episode_no(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    from taletoon.api.workbench_routes import runner

    client = _create_client()
    captured = {}

    def fake_submit(**kwargs):
        captured.update(kwargs)
        return {"task_id": "task", "task_type": "fairy_tale_comic_episode_pipeline"}

    monkeypatch.setattr(runner, "submit_fairy_tale_comic_episode_pipeline", fake_submit)

    response = client.post(
        "/workbench/tasks/fairy-tale-comic-episode-pipeline",
        json={
            "project_id": "project",
            "adaptation_id": "adaptation",
            "visual_version_id": "visual",
            "production_scope": "full_story",
        },
    )

    assert response.status_code == 200, response.text
    assert captured["production_scope"] == "full_story"
    assert captured["episode_no"] is None


def test_comic_page_retry_route_forwards_page_identity_without_replanning(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    from taletoon.api.workbench_routes import runner

    captured = {}

    def fake_retry(**kwargs):
        captured.update(kwargs)
        return {"task_id": "task", "task_type": "fairy_tale_comic_page_retry"}

    monkeypatch.setattr(runner, "submit_fairy_tale_comic_page_retry", fake_retry)
    response = _create_client().post(
        "/workbench/tasks/fairy-tale-comic-page-retry",
        json={
            "project_id": "project",
            "adaptation_id": "adaptation",
            "visual_version_id": "visual",
            "episode_id": "episode",
            "comic_page_id": "page",
            "plan_hash": "hash",
        },
    )

    assert response.status_code == 200, response.text
    assert captured == {
        "project_id": "project",
        "adaptation_id": "adaptation",
        "visual_version_id": "visual",
        "episode_id": "episode",
        "comic_page_id": "page",
        "plan_hash": "hash",
    }


def test_comic_request_rejects_invalid_production_scope(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    client = _create_client()

    response = client.post(
        "/workbench/tasks/fairy-tale-comic-episode-pipeline",
        json={
            "project_id": "project",
            "adaptation_id": "adaptation",
            "episode_no": 1,
            "visual_version_id": "visual",
            "production_scope": "all_episodes",
        },
    )

    assert response.status_code == 422
    assert "production_scope" in response.text


def test_full_story_request_accepts_missing_episode_no_for_auto_project(tmp_path, monkeypatch) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    from taletoon.api.workbench_routes import runner

    client = _create_client()
    project_id, adaptation_id, plan_hash = _create_confirmed_storyboard_project(
        client,
        database_url,
        project_pacing_preference="auto",
    )
    captured = {}

    def fake_submit(**kwargs):
        captured.update(kwargs)
        return {"task_id": "task", "task_type": kwargs["task_type"]}

    monkeypatch.setattr(runner, "_submit", fake_submit)

    response = client.post(
        "/workbench/tasks/picturebook-episode-pipeline",
        json={
            "project_id": project_id,
            "adaptation_id": adaptation_id,
            "plan_hash": plan_hash,
            "production_scope": "full_story",
        },
    )

    assert response.status_code == 200, response.text
    assert captured["input_payload"]["production_scope"] == "full_story"
    assert captured["worker_kwargs"]["episode_no"] == 1
    assert captured["input_summary"]["production_scope"] == "full_story"
    assert captured["kickoff_details"]["production_scope"] == "full_story"


def test_episode_scope_request_still_requires_episode_no(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    client = _create_client()

    response = client.post(
        "/workbench/tasks/picturebook-episode-pipeline",
        json={
            "project_id": "project",
            "adaptation_id": "adaptation",
            "production_scope": "episode",
        },
    )

    assert response.status_code == 422
    assert "episode_no" in response.text


def test_full_story_scope_rejects_serial_project_with_clear_error(tmp_path, monkeypatch) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    client = _create_client()
    project_id, adaptation_id, plan_hash = _create_confirmed_storyboard_project(
        client,
        database_url,
        project_pacing_preference="serial",
    )

    response = client.post(
        "/workbench/tasks/picturebook-episode-pipeline",
        json={
            "project_id": project_id,
            "adaptation_id": adaptation_id,
            "plan_hash": plan_hash,
            "production_scope": "full_story",
        },
    )

    assert response.status_code == 409
    assert "serial" in response.json()["detail"]
    assert "episode" in response.json()["detail"]


def test_full_story_scope_rejects_non_final_single_episode_plan(tmp_path, monkeypatch) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    client = _create_client()
    project_id, adaptation_id, plan_hash = _create_confirmed_storyboard_project(
        client,
        database_url,
        project_pacing_preference="auto",
    )

    with session_scope(database_url) as session:
        from taletoon.db.models import StoryEpisodeRecord

        episode = session.query(StoryEpisodeRecord).filter_by(adaptation_id=adaptation_id).one()
        episode.is_final_episode = False
        episode.ending_type = "phase_resolution"

    response = client.post(
        "/workbench/tasks/picturebook-episode-pipeline",
        json={
            "project_id": project_id,
            "adaptation_id": adaptation_id,
            "plan_hash": plan_hash,
            "production_scope": "full_story",
        },
    )

    assert response.status_code == 409
    assert "is_final_episode=True" in response.json()["detail"]
    assert "重新生成" in response.json()["detail"]


def test_legacy_episode_payload_without_production_scope_still_submits(tmp_path, monkeypatch) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    from taletoon.api.workbench_routes import runner

    client = _create_client()
    project_id, adaptation_id, plan_hash = _create_confirmed_storyboard_project(
        client,
        database_url,
        project_pacing_preference="serial",
    )
    captured = {}

    def fake_submit(**kwargs):
        captured.update(kwargs)
        return {"task_id": "task", "task_type": kwargs["task_type"]}

    monkeypatch.setattr(runner, "_submit", fake_submit)

    response = client.post(
        "/workbench/tasks/picturebook-episode-pipeline",
        json={
            "project_id": project_id,
            "adaptation_id": adaptation_id,
            "episode_no": 1,
            "plan_hash": plan_hash,
        },
    )

    assert response.status_code == 200, response.text
    assert captured["worker_kwargs"]["episode_no"] == 1


def test_full_story_request_uses_confirmed_adaptation_pacing_over_project_brief(tmp_path, monkeypatch) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    from taletoon.api.workbench_routes import runner

    client = _create_client()
    project_id, adaptation_id, plan_hash = _create_confirmed_storyboard_project(
        client,
        database_url,
        project_pacing_preference="serial",
        adaptation_pacing_preference="long",
    )
    captured = {}

    def fake_submit(**kwargs):
        captured.update(kwargs)
        return {"task_id": "task", "task_type": kwargs["task_type"]}

    monkeypatch.setattr(runner, "_submit", fake_submit)

    response = client.post(
        "/workbench/tasks/picturebook-episode-pipeline",
        json={
            "project_id": project_id,
            "adaptation_id": adaptation_id,
            "plan_hash": plan_hash,
            "production_scope": "full_story",
        },
    )

    assert response.status_code == 200, response.text
    assert captured["worker_kwargs"]["production_scope"] == "full_story"
    assert captured["worker_kwargs"]["episode_no"] == 1
