"""The story logic must reach the viewer through the narration the video reads aloud."""

from __future__ import annotations

from taletoon.picturebook.fairy_tale_catalog import get_fairy_tale_source
from taletoon.picturebook.fairy_tale_models import (
    FairyTaleSource,
    KeyDetail,
    SourceCharacter,
    SourceStoryBeat,
    StoryboardFrameDraft,
    StoryMapNode,
    StorySourceReviewStatus,
)
from taletoon.picturebook.fairy_tale_prompts import SOURCE_TEXT_PROMPT_LIMIT, build_adaptation_prompt
from taletoon.picturebook.fairy_tale_quality import evaluate_adaptation_quality
from taletoon.picturebook.fairy_tale_service import (
    _adaptation_from_llm,
    _build_v3_contract,
    _expand_narrative_beats,
    build_adaptation_draft,
    build_episode_plan,
)
from taletoon.picturebook.story_clarity import ensure_comprehensible, narration_states, unstated_must_say
from taletoon.workbench.issue_catalog import explain_failure
from tests.conftest import fairy_tale_planning_chat, storyboard_request

PLANT = "After seven years the old olives had gone rotten, so the friend bought fresh olives to replace them."
CLUE = "The child judge tastes the olives and finds them fresh and good."
INFERENCE = "Olives never keep more than three years, so fresh olives prove someone replaced them and opened the jar."
QUESTION = "How did they find out the friend had cheated?"


def _frame(no: int, narration: str, beat: str = "b7", narrative: str = "nb_07_reveal") -> StoryboardFrameDraft:
    return StoryboardFrameDraft(
        frame_no=no,
        story_beat_id=beat,
        narrative_beat_id=narrative,
        visual_action="The child judge holds up an olive.",
        narration=narration,
        subtitle_text=narration,
    )


def _ali_story_map() -> list[StoryMapNode]:
    return [
        StoryMapNode(beat_id="b1", summary="Ali leaves gold under olives with a friend.", order=1),
        StoryMapNode(
            beat_id="b4",
            summary="The friend takes the gold and swaps the olives.",
            order=2,
            key_details=[KeyDetail(role="setup", text=PLANT)],
        ),
        StoryMapNode(beat_id="b5", summary="Ali loses his case before the qadi.", order=3),
        StoryMapNode(
            beat_id="b7",
            summary="A child judge exposes the trick.",
            order=4,
            key_details=[
                KeyDetail(role="clue", text=CLUE),
                KeyDetail(role="inference", text=INFERENCE, question=QUESTION),
            ],
        ),
        StoryMapNode(beat_id="b9", summary="The friend confesses and Ali gets his gold.", order=5),
    ]


# ------------------------------------------------------------- planning input


def test_adaptation_prompt_carries_the_full_text_and_asks_for_key_details() -> None:
    payload = {"source_id": "ali", "beats": [{"beat_id": "b1", "summary": "s", "order": 1}]}
    messages = build_adaptation_prompt(
        {**payload, "source_text": "the topmost olives were rotten"},
        age_range="6-8",
        narration_language="en",
        pacing_preference="auto",
    )
    user = messages[-1]["content"]
    assert "the topmost olives were rotten" in user
    assert '"key_details"' in user and "inference" in user and "question" in user

    too_long = build_adaptation_prompt(
        {**payload, "source_text": "x" * (SOURCE_TEXT_PROMPT_LIMIT + 1)},
        age_range="6-8",
        narration_language="en",
        pacing_preference="auto",
    )[-1]["content"]
    assert "已审核原文全文" not in too_long


def test_key_details_reach_the_story_map_and_the_fact_ledger() -> None:
    source = FairyTaleSource(
        source_id="ali",
        story_key="ali",
        title_zh="阿里",
        title_en="Ali",
        source_family="test",
        public_domain_review_status=StorySourceReviewStatus.REVIEWED,
        source_beats=[
            SourceStoryBeat(beat_id="b1", summary="one", order=1),
            SourceStoryBeat(beat_id="b2", summary="two", order=2),
        ],
        characters=[SourceCharacter(character_id="ali", name="Ali", role="hero", goal="get gold")],
        source_text="full text",
    )
    raw = {
        "full_synopsis": "s",
        "story_map": [
            {
                "beat_id": "b1",
                "summary": "one",
                "order": 1,
                "key_details": [{"role": "setup", "text": PLANT}, "bad", {}],
            },
            {
                "beat_id": "b2",
                "summary": "two",
                "order": 2,
                "key_details": [{"role": "inference", "text": INFERENCE, "question": QUESTION}],
            },
        ],
        "character_bible": [{"character_id": "ali", "name": "Ali", "goal": "g", "role": "hero"}],
    }
    draft = _adaptation_from_llm(raw, source, "6-8", "en", "auto")
    assert [d.text for d in draft.story_map[0].key_details] == [PLANT]
    facts = {fact.source_beat_id: fact for fact in draft.story_fact_ledger}
    assert facts["b2"].key_details[0].question == QUESTION
    assert "source_text" not in source.model_dump()
    assert {beat.narrative_beat_id for beat in draft.narrative_beats} >= {"nb_02_reveal"}


def test_frames_go_where_the_reasoning_is() -> None:
    beats = {beat.narrative_beat_id: beat for beat in _expand_narrative_beats(_ali_story_map())}
    # a plain transition in the middle loses its setup scene
    assert "nb_03_setup" not in beats and {"nb_03_action", "nb_03_reaction"} <= set(beats)
    # the clue beat gets a reveal scene that states the reasoning
    assert list(k for k in beats if k.startswith("nb_04_")) == [
        "nb_04_setup",
        "nb_04_action",
        "nb_04_reveal",
        "nb_04_reaction",
    ]
    assert beats["nb_04_action"].must_say == [CLUE]
    assert beats["nb_04_reveal"].must_say == [INFERENCE]
    assert beats["nb_02_action"].must_say == [PLANT]
    # the first and last beats keep their full shape
    assert "nb_01_setup" in beats and "nb_05_epilogue" in beats


def test_stories_without_key_details_keep_three_scenes_per_beat() -> None:
    plain = [StoryMapNode(beat_id=f"b{i}", summary=f"s{i}", order=i) for i in range(1, 4)]
    assert len(_expand_narrative_beats(plain)) == 3 * 3 + 2


# ------------------------------------------------------------- narration checks


def test_vague_narration_does_not_state_the_clue() -> None:
    assert not narration_states(INFERENCE, "The child judge spotted a clue and asked an olive merchant for help.")
    assert narration_states(
        INFERENCE,
        "Olives only keep for three years, so these fresh olives proved someone had replaced them.",
    )
    unclear = unstated_must_say(
        [_frame(1, "The olives gave the caliph an important clue.")], {"nb_07_reveal": [INFERENCE]}
    )
    assert unclear and unclear[0]["reason"] == "narration_missing_key_detail"


class _Checker:
    """Narration-only viewer, grader and narration doctor, scripted."""

    def __init__(self, *, fixable: bool) -> None:
        self.fixable = fixable
        self.calls: list[str] = []

    def __call__(self, messages, **_kwargs):  # noqa: ANN001
        system, user = messages[0]["content"], messages[-1]["content"]
        if system.startswith("You are a child watching"):
            self.calls.append("viewer")
            understood = "three years" in user
            return {
                "answers": [
                    {
                        "no": 1,
                        "answer": "The olives were too fresh to be seven years old." if understood else "NOT STATED",
                        "frame_nos": [2],
                    }
                ]
            }
        if system.startswith("You grade"):
            self.calls.append("judge")
            passed = "too fresh" in user
            return {
                "verdicts": [{"no": 1, "passed": passed, "missing": "" if passed else "say olives keep three years"}]
            }
        self.calls.append("repair")
        text = (
            "Olives only keep for three years, so these fresh olives proved someone had replaced them."
            if self.fixable
            else ""
        )
        return {"frames": [{"frame_no": 2, "narration": text}]}


def test_unclear_narration_is_rewritten_once_and_passes() -> None:
    frames = [
        _frame(1, "The child tasted an olive.", narrative="nb_07_action"),
        _frame(2, "The child judge spotted a clue."),
    ]
    checker = _Checker(fixable=True)
    repaired, report = ensure_comprehensible(frames, _ali_story_map(), checker)
    assert report["status"] == "passed" and report["repaired"] is True
    assert "three years" in repaired[1].narration and repaired[1].subtitle_text == repaired[1].narration
    assert repaired[0] == frames[0]
    assert checker.calls == ["viewer", "judge", "repair", "viewer", "judge"]


def test_narration_that_stays_unclear_blocks_the_plan_with_a_plain_issue() -> None:
    frames = [_frame(1, "The child judge spotted a clue.")]
    _frames, report = ensure_comprehensible(frames, _ali_story_map(), _Checker(fixable=False))
    assert report["status"] == "failed" and report["questions"][0]["question"] == QUESTION

    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    plan = build_episode_plan(draft, chat_json_fn=fairy_tale_planning_chat(draft, serial=False))
    plan = plan.model_copy(
        update={
            "generation_diagnostics": {
                **plan.generation_diagnostics,
                "comprehension": {"status": "failed", "episodes": [{"episode_no": 1, **report}]},
            }
        }
    )
    issues = evaluate_adaptation_quality(plan)["issues"]
    issue = next(issue for issue in issues if issue["code"] == "story.logic_unclear")
    assert QUESTION in issue["message"]
    assert explain_failure(issue["message"], node_type="story_plan").code == "story_logic_unclear"


def test_checker_outage_never_loses_the_storyboard() -> None:
    def broken(_messages, **_kwargs):  # noqa: ANN001
        raise RuntimeError("gateway down")

    frames = [_frame(1, "x")]
    kept, report = ensure_comprehensible(frames, _ali_story_map(), broken)
    assert kept == frames and report["status"] == "unavailable"


# ------------------------------------------------------------- end to end


def test_storyboard_asks_again_for_frames_that_skip_their_key_detail() -> None:
    draft = build_adaptation_draft(source_id="three_little_pigs", age_range="3-5", chat_json_fn=None)
    story_map = list(draft.story_map)
    middle = len(story_map) // 2
    story_map[middle] = story_map[middle].model_copy(
        update={
            "key_details": [
                KeyDetail(role="clue", text="The wolf finds the brick house far too strong to blow down."),
                KeyDetail(
                    role="inference",
                    text="Strong bricks keep the wolf out, so careful work keeps the pigs safe.",
                    question="Why could the wolf not get into the brick house?",
                ),
            ]
        }
    )
    narrative_beats = _expand_narrative_beats(story_map)
    contract = _build_v3_contract(
        get_fairy_tale_source("three_little_pigs"),
        narrative_beats,
        {"story_map": [node.model_dump() for node in story_map]},
    )
    draft = draft.model_copy(update={"story_map": story_map, "narrative_beats": narrative_beats, **contract})
    base = fairy_tale_planning_chat(draft, serial=False)
    requests: list[dict] = []
    checks: list[str] = []

    def chat(messages, **kwargs):  # noqa: ANN001
        system = messages[0]["content"]
        if system.startswith("You are a child watching"):
            checks.append("viewer")
            return {"answers": [{"no": 1, "answer": "The bricks were too strong for the wolf.", "frame_nos": [1]}]}
        if system.startswith("You grade"):
            checks.append("judge")
            return {"verdicts": [{"no": 1, "passed": True, "missing": ""}]}
        reply = base(messages, **kwargs)
        if "frames" not in reply:
            return reply
        payload = storyboard_request(messages)
        requests.append(payload)
        must_say = {unit["narrative_beat_id"]: unit.get("must_say") or [] for unit in payload["narrative_units"]}
        for frame in reply["frames"]:
            wanted = must_say.get(frame["narrative_beat_id"])
            if wanted:
                # first answer is vague; the repair answer states the detail
                frame["narration"] = (
                    " ".join(wanted) if "repair_request" in payload else "Something important happened."
                )
        return reply

    plan = build_episode_plan(draft, chat_json_fn=chat)
    assert plan.status == "storyboard_ready", plan.error
    repairs = [p for p in requests if "repair_request" in p]
    assert repairs and repairs[0]["repair_request"]["rejected_frames"][0]["reason"] == "narration_missing_key_detail"
    reveal = next(frame for frame in plan.episodes[0].frames if frame.narrative_beat_id.endswith("_reveal"))
    assert "careful work keeps the pigs safe" in reveal.narration
    assert plan.generation_diagnostics["comprehension"]["status"] == "passed"
    assert checks == ["viewer", "judge"]
