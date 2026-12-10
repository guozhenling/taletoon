"""Characterisation tests for the storyboard batch request / retry paths."""

from __future__ import annotations

from taletoon.picturebook.fairy_tale_service import build_adaptation_draft, build_episode_plan
from tests.test_fairy_tale_episode_planning import _planning_chat


def _draft():
    return build_adaptation_draft(
        source_id="three_little_pigs", age_range="3-5", pacing_preference="long", chat_json_fn=None
    )


def test_storyboard_model_error_requires_revision_and_reports_telemetry() -> None:
    draft = _draft()
    good_chat = _planning_chat(draft, serial=False)
    events: list[dict] = []

    def chat(messages, **kwargs):  # noqa: ANN001
        if '"episodes"' in messages[-1]["content"]:
            return good_chat(messages, **kwargs)
        raise TimeoutError("provider timed out")

    plan = build_episode_plan(draft, pacing_preference="long", chat_json_fn=chat, telemetry_callback=events.append)

    assert plan.status == "storyboard_revision_required"
    assert plan.error.code == "storyboard_llm_failed"
    assert "provider timed out" in plan.error.message
    batch_events = [e for e in events if e["request_kind"] == "storyboard_batch"]
    assert batch_events == [batch_events[0]]
    assert batch_events[0]["outcome"] == "failed"
    assert batch_events[0]["error_type"] == "TimeoutError"


def test_unparseable_storyboard_response_is_retried_with_repair_request() -> None:
    draft = _draft()
    good_chat = _planning_chat(draft, serial=False)
    events: list[dict] = []
    prompts: list[str] = []
    calls = {"batch": 0}

    def chat(messages, **kwargs):  # noqa: ANN001
        if '"episodes"' in messages[-1]["content"]:
            return good_chat(messages, **kwargs)
        calls["batch"] += 1
        prompts.append(messages[-1]["content"])
        if calls["batch"] == 1:
            return {"not_frames": []}
        return good_chat(messages, **kwargs)

    plan = build_episode_plan(draft, pacing_preference="long", chat_json_fn=chat, telemetry_callback=events.append)

    assert plan.status == "storyboard_ready"
    assert "repair_request" not in prompts[0]
    assert "repair_request" in prompts[1]
    first, second = [e for e in events if e["request_kind"] == "storyboard_batch"][:2]
    assert (first["attempt"], first["outcome"]) == (1, "failed")
    assert first["error_code"]
    assert (second["attempt"], second["outcome"]) == (2, "succeeded")
