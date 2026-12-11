"""Story review v2: chunking, system IDs, source lint gating, evidence checks, JSON mode."""

import json

import httpx

from taletoon.config import Settings
from taletoon.db.session import session_scope
from taletoon.llm.client import chat
from taletoon.story_library.repositories import create_story_draft, latest_review
from taletoon.story_library.review import (
    REVIEW_PROMPT_VERSION,
    character_id_for,
    coerce_review_output,
    split_source,
    unverified_evidence,
)
from taletoon.story_library.schemas import StoryLibraryCreateRequest
from taletoon.story_library.service import StoryLibraryStateError, approve_story, run_review

SHORT_TEXT = (
    "Once a fisherman cast his net into the sea. He drew up a copper jar sealed with lead. "
    "When he opened it, a genie rose out of the smoke and threatened him. "
    "The fisherman tricked the genie back into the jar."
)

V2_OUTPUT = {
    "risk_level": "medium",
    "risks": [{"issue": "威胁杀人", "original": "魔鬼要杀渔夫", "suggestion": "改为吓唬"}],
    "beats": [
        {
            "summary": "渔夫撒网捞到铜瓶",
            "characters": ["Fisherman"],
            "evidence": "He drew up a copper jar sealed with lead",
        },
        {"summary": "魔鬼出瓶威胁渔夫", "characters": ["Genie"], "evidence": "a genie rose out of the smoke"},
        {
            "summary": "渔夫骗魔鬼回瓶",
            "characters": ["Fisherman", "Genie"],
            "evidence": "The fisherman tricked the genie",
        },
    ],
    "characters": [
        {"name": "渔夫", "aliases": ["Fisherman"], "role": "主角", "goal": "活下来"},
        {"name": "Genie", "aliases": ["魔鬼"], "role": "反派", "goal": "复仇"},
    ],
    "ending": "魔鬼被重新封进瓶里",
    "blocking_issues": [],
}


def _story(session, text: str):
    return create_story_draft(
        session,
        StoryLibraryCreateRequest(
            story_type="public_domain",
            title_zh="渔夫与魔鬼",
            summary="渔夫智斗魔鬼。",
            source_mode="provided_full_text",
            full_text=text,
        ),
    )


def test_v2_output_gets_system_ids_and_chained_narrative_beats(tmp_path) -> None:
    calls = []
    with session_scope(f"sqlite+pysqlite:///{tmp_path / 'r.sqlite'}") as session:
        story = _story(session, SHORT_TEXT)

        def fake(messages):
            calls.append(messages)
            return V2_OUTPUT

        run_review(session, story.story_id, fake, model_snapshot={"model": "m", "max_tokens": 8000})
        review = latest_review(session, story.current_version_id)

        assert [b["beat_id"] for b in review.source_beats_json] == ["story_beat_01", "story_beat_02", "story_beat_03"]
        assert [c["character_id"] for c in review.character_bible_json] == ["fisherman", "genie"]
        assert review.risk_findings_json[0]["issue"] == "威胁杀人"
        assert review.completeness_check_json["ending"] == "魔鬼被重新封进瓶里"
        assert review.episode_suggestions_json == [] and review.text_storyboard_json == []
        assert review.narrative_beats_json[1]["cause"] == "渔夫撒网捞到铜瓶"
        assert review.narrative_beats_json[2]["effect"] == "魔鬼被重新封进瓶里"
        assert "前一剧情状态" not in json.dumps(review.narrative_beats_json, ensure_ascii=False)
        assert review.prompt_version == REVIEW_PROMPT_VERSION
        assert review.model_config_snapshot_json == {"model": "m", "max_tokens": 8000}
        assert review.diagnostics_json["chunk_count"] == 1
        assert review.diagnostics_json["unverified_evidence"] == 0

    assert len(calls) == 1
    user_payload = json.loads(calls[0][1]["content"])  # JSON, not a Python repr
    assert user_payload["source_text"] == SHORT_TEXT
    assert "episode_suggestions" not in calls[0][0]["content"]


def test_long_source_is_read_in_chunks_then_merged(tmp_path) -> None:
    paragraph = "The fisherman walked along the shore and thought about the sea. " * 30
    text = "\n\n".join(f"Part {n}. {paragraph}" for n in range(12))
    assert len(split_source(text)) > 1
    calls = []
    with session_scope(f"sqlite+pysqlite:///{tmp_path / 'r.sqlite'}") as session:
        story = _story(session, text)

        def fake(messages):
            calls.append(json.loads(messages[1]["content"]))
            if "fragment" in calls[-1]:
                return {"events": [{"summary": f"段落{calls[-1]['fragment']['index']}"}], "characters": []}
            return {**V2_OUTPUT, "beats": V2_OUTPUT["beats"][:1]}

        run_review(session, story.story_id, fake)
        chunk_count = latest_review(session, story.current_version_id).diagnostics_json["chunk_count"]

    chunk_calls = [c for c in calls if "fragment" in c]
    assert len(chunk_calls) == len(split_source(text))
    assert all(len(c["fragment"]["text"]) <= 12_000 for c in chunk_calls)
    final = calls[-1]
    assert "source_text" not in final  # the merge step sees notes, not the whole text
    assert [n["fragment"] for n in final["notes_from_source_fragments"]] == list(range(1, len(chunk_calls) + 1))
    assert chunk_count == len(chunk_calls)


def test_source_with_several_stories_is_blocked_without_calling_the_model(tmp_path) -> None:
    collection = "\n\n".join(
        f"THE STORY OF THE {name}\n\nOnce upon a time there was a {name.lower()}." for name in ("KING", "QUEEN", "FOX")
    )
    with session_scope(f"sqlite+pysqlite:///{tmp_path / 'r.sqlite'}") as session:
        story = _story(session, collection)

        def fail(_messages):
            raise AssertionError("model must not be called for a blocked source")

        run_review(session, story.story_id, fail)
        review = latest_review(session, story.current_version_id)
        assert review.risk_level == "high"
        assert review.blocking_issues_json[0]["code"] == "source.multiple_stories"
        try:
            approve_story(session, story.story_id)
        except StoryLibraryStateError:
            pass
        else:
            raise AssertionError("a blocked source must not be approvable")


def test_quotes_missing_from_source_are_reported() -> None:
    beats = [
        {"beat_id": "story_beat_01", "evidence": "He drew up a copper jar"},
        {"beat_id": "story_beat_02", "evidence": "The princess danced with a dragon all night"},
    ]
    missing = unverified_evidence(beats, SHORT_TEXT)
    assert [m["beat_id"] for m in missing] == ["story_beat_02"]


def test_character_ids_are_stable_and_ascii() -> None:
    assert character_id_for("渔夫", ["Fisherman"]) == "fisherman"
    assert character_id_for("Harun al-Rashid", []) == "harun_al_rashid"
    assert character_id_for("公主", []) == character_id_for("公主", [])
    assert character_id_for("公主", []).startswith("char_")


def test_coercion_repairs_string_items_and_defaults_risk_level() -> None:
    data = coerce_review_output({"required_beats": ["金球掉井里"], "characters": ["公主"]})
    assert data["required_beats"] == [{"summary": "金球掉井里"}]
    assert data["characters"] == [{"name": "公主"}]
    assert data["risk_level"] == "medium"


def test_json_mode_sends_response_format_and_falls_back_on_400() -> None:
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sent.append(body)
        if "response_format" in body:
            return httpx.Response(400, json={"error": "unsupported"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    settings = Settings(llm_api_key="k", llm_base_url="https://llm.test/v1/chat/completions")
    assert (
        chat(
            [{"role": "user", "content": "x"}],
            json_mode=True,
            settings=settings,
            transport=httpx.MockTransport(handler),
        )
        == "{}"
    )
    assert sent[0]["response_format"] == {"type": "json_object"}
    assert "response_format" not in sent[1]
