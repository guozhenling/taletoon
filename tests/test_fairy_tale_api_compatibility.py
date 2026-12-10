from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from taletoon.api.fairy_tale_routes import router as fairy_tale_router
from taletoon.api.picturebook_routes import router as picturebook_router
from taletoon.api.workbench_routes import ComicEpisodePipelineRequest
from taletoon.db.models import PicturebookDeliveryVariant, PicturebookProject
from taletoon.db.session import session_scope
from taletoon.picturebook.configuration import get_mode_config, validate_mode_payload


def _configure_env(monkeypatch, tmp_path) -> str:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'db.sqlite'}"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("RAW_ARCHIVE_DIR", str(tmp_path / "raw"))
    return database_url


def _create_client() -> TestClient:
    app = FastAPI()
    app.include_router(fairy_tale_router)
    app.include_router(picturebook_router)
    return TestClient(app)


def test_legacy_story_preview_api_still_works(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    client = _create_client()
    resp = client.post(
        "/picturebooks/story-preview",
        json={
            "generation_mode": "story_narrative_v1",
            "story_template_id": "three_little_pigs",
            "target_word": "safe",
            "age_range": "3-5",
            "page_count": 7,
        },
    )
    assert resp.status_code == 200, resp.text


def test_mode_config_matrix_keeps_legacy_modes_and_adds_fairy_tale() -> None:
    # legacy modes unchanged
    legacy = get_mode_config("story_narrative_v1")
    assert "topic_brief" in legacy.required_fields
    simple = get_mode_config("simple_theme_v1")
    assert "primary_learning_word" in simple.optional_fields

    # fairy_tale_comic_v2 mode exists and forbids teaching fields
    ft = get_mode_config("fairy_tale_comic_v2")
    forbidden = {"target_word", "learning_pattern", "learning_vocabulary", "target_duration_seconds", "page_count"}
    assert forbidden.isdisjoint(ft.allowed_fields)


def test_legacy_comic_episode_request_keeps_old_subtitle_fields() -> None:
    request = ComicEpisodePipelineRequest(
        project_id="project",
        adaptation_id="adaptation",
        visual_version_id="visual",
        episode_no=1,
        subtitle_mode="bilingual_burned_in",
        subtitle_style="movie_bottom",
        subtitle_position="bottom_safe",
        subtitle_font_size="medium",
    )

    assert request.subtitle_mode == "bilingual"
    assert request.subtitle_style == "movie_bottom"
    assert request.subtitle_position == "bottom_safe"
    assert request.subtitle_font_size == "medium"


def test_validate_mode_payload_rejects_teaching_fields_for_fairy_tale() -> None:
    import pytest

    with pytest.raises(ValueError, match="不支持字段"):
        validate_mode_payload(
            "fairy_tale_comic_v2",
            {"source_id": "three_little_pigs", "age_range": "3-5", "target_word": "house"},
        )


def test_openapi_loads_fairy_tale_routes(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    client = _create_client()
    schema = client.get("/openapi.json").json()
    paths = schema["paths"]
    assert "/picturebooks/fairy-tale-sources" in paths
    assert "/picturebooks/fairy-tale-projects" in paths


def test_legacy_delivery_variant_keeps_burned_in_snapshot_and_artifacts_addressable(
    tmp_path,
    monkeypatch,
) -> None:
    database_url = _configure_env(monkeypatch, tmp_path)
    legacy_video = tmp_path / "legacy-final.mp4"
    legacy_subtitle = tmp_path / "legacy-burned-in.srt"
    legacy_video.write_bytes(b"historical video")
    legacy_subtitle.write_text("1\n00:00:00,000 --> 00:00:01,000\nOld subtitle\n", encoding="utf-8")
    with session_scope(database_url) as session:
        session.add(
            PicturebookProject(
                project_id="legacy-project",
                title="旧童话",
                target_word="",
                generation_mode="fairy_tale_comic_v2",
            )
        )
        session.add(
            PicturebookDeliveryVariant(
                delivery_variant_id="legacy-en",
                project_id="legacy-project",
                base_variant_id=None,
                language="en",
                status="succeeded",
                script_version=1,
                production_config_snapshot_json={
                    "subtitle_mode": "bilingual_burned_in",
                    "voice": "alloy",
                    "speed": 0.9,
                },
                config_hash="legacy-config",
                asset_reuse_policy_json={},
                output_manifest_json={
                    "episodes": {
                        "1": {
                            "nodes": {
                                "video_compose": {
                                    "output_paths": {
                                        "video": str(legacy_video),
                                        "subtitle": str(legacy_subtitle),
                                    }
                                }
                            }
                        }
                    }
                },
            )
        )

    response = _create_client().get("/picturebooks/legacy-project/delivery-variants/legacy-en")

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["config_snapshot"]["subtitle_mode"] == "bilingual_burned_in"
    assert payload["output_manifest"]["episodes"]["1"]["nodes"]["video_compose"]["output_paths"] == {
        "video": str(legacy_video),
        "subtitle": str(legacy_subtitle),
    }
    assert legacy_video.read_bytes() == b"historical video"
    assert legacy_subtitle.exists()


def test_legacy_production_job_resume_and_retry_routes_remain_available(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    from taletoon.api import fairy_tale_routes

    legacy_task = {
        "task_id": "legacy-job",
        "input_summary": {"project_id": "legacy-project"},
        "status": "paused",
    }
    monkeypatch.setattr(fairy_tale_routes.runner, "get_task", lambda _task_id: legacy_task)
    monkeypatch.setattr(
        fairy_tale_routes.runner,
        "resume_picturebook_production_job",
        lambda _task_id: legacy_task | {"status": "running"},
    )
    monkeypatch.setattr(
        fairy_tale_routes.runner,
        "retry_picturebook_production_job",
        lambda _task_id: legacy_task | {"status": "running"},
    )
    client = _create_client()

    resumed = client.post("/picturebooks/legacy-project/production-jobs/legacy-job/resume")
    retried = client.post("/picturebooks/legacy-project/production-jobs/legacy-job/retry-failed")

    assert resumed.status_code == 200, resumed.text
    assert retried.status_code == 200, retried.text
    assert resumed.json()["status"] == "running"
    assert retried.json()["status"] == "running"


def test_fairy_tale_source_picker_reads_seeded_story_library(tmp_path, monkeypatch) -> None:
    _configure_env(monkeypatch, tmp_path)
    client = _create_client()

    response = client.get("/picturebooks/fairy-tale-sources")

    assert response.status_code == 200, response.text
    payload = response.json()
    source = next(item for item in payload["sources"] if item["source_id"] == "three_little_pigs")
    assert source["origin_kind"] == "seeded_public_domain"
    assert source["story_library_id"] == "three_little_pigs"


def test_source_resolver_rejects_mismatched_approved_version(db_session) -> None:
    from taletoon.story_library.seed_service import seed_public_domain_catalog
    from taletoon.story_library.source_resolver import resolve_story_library_source

    seed_public_domain_catalog(db_session)
    try:
        resolve_story_library_source(db_session, "aladdin_lamp", approved_version_id="wrong-version")
    except ValueError as exc:
        assert "版本" in str(exc)
    else:
        raise AssertionError("mismatched approved version must be rejected")


def test_seeded_story_with_reviewed_version_is_resolvable(db_session) -> None:
    from taletoon.db.models import StoryLibraryItem, StoryLibraryReview
    from taletoon.story_library.seed_service import seed_public_domain_catalog
    from taletoon.story_library.source_resolver import resolve_story_library_source

    seed_public_domain_catalog(db_session)
    item = db_session.query(StoryLibraryItem).filter_by(story_id="second_old_man_and_dogs").one()
    item.status = "approved"
    item.is_active = True
    item.approved_version_id = item.current_version_id
    review = db_session.query(StoryLibraryReview).filter_by(version_id=item.current_version_id).one()
    review.fidelity_result_json = {"production_eligible": True, "blockers": [], "advisories": []}
    review.blocking_issues_json = []

    source = resolve_story_library_source(db_session, item.story_id)

    assert source is not None
    assert source.title_zh == "老人和两条黑狗"
    assert source.default_edition_label
