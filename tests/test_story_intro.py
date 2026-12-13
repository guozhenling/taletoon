from __future__ import annotations

from taletoon.picturebook.story_intro import CACHE_KEY, build_intro_prompt, clean_intro, ensure_story_intro

GOOD = {
    "title_en": "Ali Cogia and the Jar of Olives",
    "hook_en": "In Baghdad, a merchant trusts his friend with a jar of olives hiding a thousand gold coins.",
    "hook_zh": "巴格达的商人阿里，把藏着一千枚金币的橄榄罐托付给了朋友。",
}
SYNOPSIS = "Ali Cogia, a merchant in Baghdad, hides gold under olives and leaves the jar with a friend."


def _ensure(snapshot, chat):  # noqa: ANN001
    return ensure_story_intro(
        snapshot,
        title_zh="商人阿里·科吉亚",
        title_en="The Story of Ali Colia",
        synopsis=SYNOPSIS,
        age_range="3-5",
        chat=chat,
    )


def test_prompt_forbids_stock_openings_and_spoilers() -> None:
    user = build_intro_prompt(title_zh="t", title_en="t", synopsis=SYNOPSIS, age_range="3-5")[-1]["content"]
    assert "once upon a time" in user and "遥远的国度" in user
    assert "must not reveal how the story ends" in user
    assert SYNOPSIS in user


def test_stock_openings_wrong_scripts_and_overlong_lines_are_dropped() -> None:
    assert clean_intro(GOOD) == GOOD
    assert (
        clean_intro(
            {
                "title_en": "商人阿里",
                "hook_en": "Long ago, in a faraway land, there lived a merchant.",
                "hook_zh": "很久以前，在遥远的国度里，住着一个商人。",
            }
        )
        == {}
    )
    assert "hook_en" not in clean_intro({"hook_en": "word " * 40})
    assert "hook_zh" not in clean_intro({"hook_zh": "Ali in Baghdad"})
    assert clean_intro("not json") == {}


def test_intro_is_generated_once_and_cached_on_the_adaptation() -> None:
    calls = []

    def chat(messages, **_kwargs):  # noqa: ANN001
        calls.append(messages)
        return GOOD

    intro, snapshot = _ensure({"contract_hash": "h"}, chat)
    assert intro == GOOD and snapshot["contract_hash"] == "h" and snapshot[CACHE_KEY]["hook_zh"] == GOOD["hook_zh"]
    again, unchanged = _ensure(snapshot, chat)
    assert again == GOOD and unchanged is None and len(calls) == 1


def test_a_failed_or_missing_model_falls_back_without_caching() -> None:
    def broken(_messages, **_kwargs):  # noqa: ANN001
        raise RuntimeError("gateway down")

    assert _ensure({}, broken) == ({}, None)
    assert _ensure({}, None) == ({}, None)
    assert _ensure({}, lambda *_a, **_k: {"hook_en": "Once upon a time..."}) == ({}, None)


def test_channel_intro_uses_the_library_title_and_caches_the_hook_on_the_adaptation(db_session) -> None:  # noqa: ANN001
    from taletoon.db.models import PicturebookProject, StoryAdaptationRecord, StoryLibraryItem
    from taletoon.picturebook.fairy_tale_intro_package import build_channel_intro_text
    from taletoon.workbench.task_runner.media_nodes import channel_intro_story_text

    db_session.add(
        PicturebookProject(
            project_id="p1",
            title="童话漫画-商人阿里·科吉亚",
            target_word="",
            target_word_cn="",
            age_range="3-5",
            story_library_id="ali_cogia",
            story_brief={"source_id": "ali_cogia"},
        )
    )
    db_session.add(
        StoryLibraryItem(
            story_id="ali_cogia",
            story_type="public_domain",
            title_zh="商人阿里·科吉亚",
            title_en="The Story of Ali Colia",
        )
    )
    adaptation = StoryAdaptationRecord(
        adaptation_id="a1",
        project_id="p1",
        source_id="ali_cogia",
        full_synopsis=SYNOPSIS,
        story_contract_snapshot_json={"contract_hash": "h"},
    )
    db_session.add(adaptation)
    db_session.flush()
    project = db_session.query(PicturebookProject).one()
    seen = []

    def chat(messages, **_kwargs):  # noqa: ANN001
        seen.append(messages[-1]["content"])
        return GOOD

    title_zh, title_en, _summary, intro = channel_intro_story_text(
        db_session, project=project, adaptation=adaptation, source=None, chat=chat
    )
    assert (title_zh, title_en) == ("商人阿里·科吉亚", "The Story of Ali Colia")
    assert "The Story of Ali Colia" in seen[0]  # the model is told the old title so it can fix it
    assert intro == GOOD
    assert db_session.get(StoryAdaptationRecord, adaptation.id).story_contract_snapshot_json["intro"]["hook_en"]
    text = build_channel_intro_text(title_en, story_summary=SYNOPSIS, language="en", intro=intro)
    assert "Ali Cogia and the Jar of Olives" in text and "faraway" not in text

    # later runs reuse the cached line without asking again
    channel_intro_story_text(db_session, project=project, adaptation=adaptation, source=None, chat=chat)
    assert len(seen) == 1
