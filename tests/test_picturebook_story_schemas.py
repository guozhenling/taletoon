from __future__ import annotations

from pydantic import ValidationError
import pytest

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
