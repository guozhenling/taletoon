from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from pydantic import ValidationError
import pytest

from taletoon.picturebook.repositories import serialize_project
from taletoon.picturebook.schemas import PicturebookCreateRequest, PicturebookPlanRequest


def test_story_mode_fields_parse_on_create_and_plan_requests() -> None:
    create_request = PicturebookCreateRequest(
        title="故事绘本",
        target_word="adventure",
        generation_mode="story_narrative_v1",
        source_local_video_run_ids=["run-1", "run-2"],
        primary_source_local_video_run_id="run-2",
        topic_name="Forest Adventure",
        topic_brief="A short bedtime story about courage.",
        primary_learning_word="brave",
        target_vocabulary=["forest", "friend"],
        target_duration_seconds=45,
    )
    plan_request = PicturebookPlanRequest(
        target_word="adventure",
        generation_mode="story_narrative_v1",
        source_local_video_run_ids=["run-1", "run-2"],
        primary_source_local_video_run_id="run-2",
        topic_name="Forest Adventure",
        topic_brief="A short bedtime story about courage.",
        primary_learning_word="brave",
        target_vocabulary=["forest", "friend"],
        target_duration_seconds=45,
    )

    assert create_request.generation_mode == "story_narrative_v1"
    assert create_request.source_local_video_run_ids == ["run-1", "run-2"]
    assert create_request.primary_source_local_video_run_id == "run-2"
    assert create_request.primary_learning_word == "brave"
    assert create_request.target_vocabulary == ["forest", "friend"]
    assert create_request.target_duration_seconds == 45
    assert plan_request.generation_mode == "story_narrative_v1"


def test_legacy_requests_stay_compatible_without_new_fields() -> None:
    create_request = PicturebookCreateRequest(title="土豆绘本", target_word="potato", target_word_cn="土豆")
    plan_request = PicturebookPlanRequest(target_word="potato", target_word_cn="土豆")

    assert create_request.generation_mode == "legacy"
    assert create_request.source_local_video_run_ids == []
    assert create_request.primary_source_local_video_run_id is None
    assert create_request.target_vocabulary == []
    assert create_request.target_duration_seconds is None
    assert plan_request.generation_mode == "legacy"
    assert plan_request.source_local_video_run_ids == []


@pytest.mark.parametrize("request_cls", [PicturebookCreateRequest, PicturebookPlanRequest])
def test_simple_theme_mode_requires_learning_word_or_vocabulary(request_cls) -> None:
    kwargs = {
        "target_word": "theme",
        "generation_mode": "simple_theme_v1",
        "primary_learning_word": "   ",
        "target_vocabulary": ["   "],
    }
    if request_cls is PicturebookCreateRequest:
        kwargs["title"] = "主题绘本"

    with pytest.raises(ValidationError):
        request_cls(**kwargs)


@pytest.mark.parametrize("request_cls", [PicturebookCreateRequest, PicturebookPlanRequest])
def test_source_report_ids_are_limited_to_five(request_cls) -> None:
    kwargs = {
        "target_word": "theme",
        "source_local_video_run_ids": ["1", "2", "3", "4", "5", "6"],
    }
    if request_cls is PicturebookCreateRequest:
        kwargs["title"] = "主题绘本"

    with pytest.raises(ValidationError):
        request_cls(**kwargs)


@pytest.mark.parametrize("request_cls", [PicturebookCreateRequest, PicturebookPlanRequest])
def test_primary_source_report_must_belong_to_selected_sources(request_cls) -> None:
    kwargs = {
        "target_word": "theme",
        "source_local_video_run_ids": ["run-1", "run-2"],
        "primary_source_local_video_run_id": "run-3",
    }
    if request_cls is PicturebookCreateRequest:
        kwargs["title"] = "主题绘本"

    with pytest.raises(ValidationError):
        request_cls(**kwargs)


@pytest.mark.parametrize("request_cls", [PicturebookCreateRequest, PicturebookPlanRequest])
def test_blank_primary_source_report_id_normalizes_to_none(request_cls) -> None:
    kwargs = {
        "target_word": "theme",
        "primary_source_local_video_run_id": "   ",
    }
    if request_cls is PicturebookCreateRequest:
        kwargs["title"] = "主题绘本"

    request = request_cls(**kwargs)

    assert request.primary_source_local_video_run_id is None


@pytest.mark.parametrize("request_cls", [PicturebookCreateRequest, PicturebookPlanRequest])
@pytest.mark.parametrize("duration", [14, 91])
def test_target_duration_seconds_must_stay_in_supported_range(request_cls, duration: int) -> None:
    kwargs = {
        "target_word": "theme",
        "target_duration_seconds": duration,
    }
    if request_cls is PicturebookCreateRequest:
        kwargs["title"] = "主题绘本"

    with pytest.raises(ValidationError):
        request_cls(**kwargs)


def test_serialize_project_backfills_defaults_for_legacy_rows_missing_new_fields() -> None:
    legacy_row = SimpleNamespace(
        project_id="pb_legacy",
        title="旧绘本",
        target_word="potato",
        target_word_cn="土豆",
        age_range="3-5",
        template_id="object_intro_4_shots",
        source_type="manual",
        source_ref_id=None,
        aspect_ratio="9:16",
        status="draft",
        character_bible=None,
        style_bible=None,
        safety_rules=None,
        settings=None,
        report_path=None,
        final_video_path=None,
        asset_bundle_path=None,
        created_at=datetime(2026, 7, 26, tzinfo=UTC),
        updated_at=datetime(2026, 7, 26, tzinfo=UTC),
    )

    payload = serialize_project(legacy_row)

    assert payload["generation_mode"] == "legacy"
    assert payload["source_report_ids"] == []
    assert payload["primary_source_report_id"] is None
    assert payload["story_brief"] == {}
    assert payload["continuity_bible"] == {}
