"""Can a viewer follow the story from what the finished video actually says?

The finished video reads only each frame's narration aloud (dialogue is never
voiced or subtitled), so the story logic must live in the narration. Two checks
guard that:

* ``unstated_must_say`` — a cheap, deterministic check that each frame's
  narration mentions the key details assigned to it. It only triggers a
  targeted storyboard repair; it never fails a plan on its own, because a good
  paraphrase can use other words.
* ``ensure_comprehensible`` — the real gate. A model that sees *only* the
  narration answers the plan's comprehension questions ("How did they find out
  the friend had cheated?"); a second call compares those answers with the
  expected reasoning. Failed questions get one narration rewrite of the fewest
  frames, then one more check. The outcome is recorded for the quality gate.
"""

from __future__ import annotations

from collections.abc import Callable
import json
import re
from typing import Any

from taletoon.picturebook.fairy_tale_models import StoryboardFrameDraft, StoryMapNode

ChatJsonFn = Callable[..., Any]

COMPREHENSION_PROMPT_VERSION = "story_comprehension_v1"
_COVERAGE_THRESHOLD = 0.34
_COVERAGE_MIN_HITS = 4
_MAX_NARRATION_WORDS = 45

_STOPWORDS = frozenset(
    """
    a an the and or but so to of in on at for from by with into onto over under than then that this these those
    he she it they them his her its their him we you i me my our your was were is are be been being had has have
    did does do not no yes all any some one ones there here when where what who whom which why how very just only
    also too again still even ever never would could should will can may might must shall about after before
    because while as if each every both own same other such more most much many few out up down off once
    """.split()
)


def _stem(word: str) -> str:
    for suffix in ("ing", "ed", "es", "s"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def _content_words(text: str) -> set[str]:
    return {
        _stem(word)
        for word in re.findall(r"[a-z0-9]+", str(text or "").lower())
        if len(word) >= 3 and word not in _STOPWORDS
    }


def narration_states(detail: str, narration: str) -> bool:
    """Whether the narration plausibly states the detail (shared content words)."""
    wanted = _content_words(detail)
    if not wanted:
        return True
    hits = len(wanted & _content_words(narration))
    return hits >= _COVERAGE_MIN_HITS or hits / len(wanted) >= _COVERAGE_THRESHOLD


def unstated_must_say(
    frames: list[StoryboardFrameDraft], must_say_by_narrative_id: dict[str, list[str]]
) -> list[dict[str, Any]]:
    """Frames whose narration leaves out a detail it must state, with a reason for the repair request."""
    unclear: list[dict[str, Any]] = []
    for frame in frames:
        missing = [
            detail
            for detail in must_say_by_narrative_id.get(frame.narrative_beat_id, [])
            if not narration_states(detail, frame.narration)
        ]
        if missing:
            unclear.append(
                {
                    "narrative_beat_id": frame.narrative_beat_id,
                    "reason": "narration_missing_key_detail",
                    "message": "这一格的 narration 没有讲出 must_say 的内容，观众听不懂后面的剧情。",
                    "must_say": missing,
                    "previous_narration": frame.narration,
                }
            )
    return unclear


def comprehension_questions(story_map: list[StoryMapNode]) -> list[dict[str, str]]:
    """One question per inference detail that carries one, with the reasoning a viewer should give."""
    questions: list[dict[str, str]] = []
    for node in story_map:
        context = [detail.text for detail in node.key_details if detail.role in {"setup", "clue"}]
        for detail in node.key_details:
            if detail.role == "inference" and detail.question.strip():
                questions.append(
                    {
                        "beat_id": node.beat_id,
                        "question": detail.question.strip(),
                        "expected": " ".join([*context, detail.text]).strip(),
                    }
                )
    return questions


def _setup_details(story_map: list[StoryMapNode]) -> list[str]:
    return [detail.text for node in story_map for detail in node.key_details if detail.role in {"setup", "clue"}]


def _viewer_messages(narration: list[dict[str, Any]], questions: list[dict[str, str]]) -> list[dict[str, str]]:
    system = (
        "You are a child watching a short story video. You hear ONLY the narration lines below, nothing else. "
        "Answer each question using only what the narration says. Do not use your own knowledge of the story. "
        'If the narration does not say it, answer exactly "NOT STATED". Output strict JSON only.'
    )
    user = (
        "Narration, in order:\n"
        + "\n".join(f"[{line['frame_no']}] {line['text']}" for line in narration)
        + "\n\nQuestions:\n"
        + "\n".join(f"{index}. {item['question']}" for index, item in enumerate(questions, start=1))
        + '\n\nJSON schema: {"answers": [{"no": int, "answer": str, "frame_nos": [int]}]}'
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _judge_messages(questions: list[dict[str, str]], answers: dict[int, str]) -> list[dict[str, str]]:
    system = (
        "You grade whether a viewer understood a story. For each question compare the viewer's answer with the "
        "expected reasoning. Pass it only when the answer contains the key evidence and the conclusion drawn from it; "
        "a vague answer such as 'they found a clue' fails. Wording may differ. Output strict JSON only."
    )
    rows = [
        {
            "no": index,
            "question": item["question"],
            "expected_reasoning": item["expected"],
            "viewer_answer": answers.get(index, "NOT STATED"),
        }
        for index, item in enumerate(questions, start=1)
    ]
    user = (
        json.dumps(rows, ensure_ascii=False, indent=1)
        + '\nJSON schema: {"verdicts": [{"no": int, "passed": bool, "missing": str}]}'
        + "\nmissing: in plain English, what the narration still needs to say (empty when passed)."
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _repair_messages(
    frames: list[StoryboardFrameDraft], failures: list[dict[str, Any]], setup_details: list[str]
) -> list[dict[str, str]]:
    system = (
        "You are a children's story script doctor. The finished video reads only the narration of each frame aloud. "
        "Viewers could not answer the questions below from the narration. Rewrite the narration of as FEW frames as "
        "possible so the evidence and the reasoning are stated clearly and in order: plant the setup facts where they "
        "happen, and state the clue and the conclusion where they are revealed. Keep each rewritten narration natural, "
        f"simple English for young children, at most {_MAX_NARRATION_WORDS} words, matching what the frame shows. "
        "Do not change frames that are already fine. Output strict JSON only."
    )
    user = (
        "Frames:\n"
        + json.dumps(
            [
                {"frame_no": frame.frame_no, "shows": frame.visual_action, "narration": frame.narration}
                for frame in frames
            ],
            ensure_ascii=False,
            indent=1,
        )
        + "\nSetup facts and clues that must be heard:\n"
        + json.dumps(setup_details, ensure_ascii=False)
        + "\nQuestions the narration failed to answer:\n"
        + json.dumps(failures, ensure_ascii=False, indent=1)
        + '\nJSON schema: {"frames": [{"frame_no": int, "narration": str}]}'
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _ask(chat: ChatJsonFn, messages: list[dict[str, str]], key: str) -> list[dict[str, Any]]:
    raw = chat(messages)
    items = raw.get(key) if isinstance(raw, dict) else None
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def check_comprehension(
    frames: list[StoryboardFrameDraft], questions: list[dict[str, str]], chat: ChatJsonFn
) -> list[dict[str, Any]]:
    """Ask a narration-only viewer each question and grade the answers."""
    narration = [{"frame_no": frame.frame_no, "text": frame.narration} for frame in frames if frame.narration]
    answers = {
        number: str(item.get("answer") or "").strip()
        for item in _ask(chat, _viewer_messages(narration, questions), "answers")
        if (number := _int(item.get("no"))) is not None
    }
    verdicts = {
        number: item
        for item in _ask(chat, _judge_messages(questions, answers), "verdicts")
        if (number := _int(item.get("no"))) is not None
    }
    results = []
    for index, item in enumerate(questions, start=1):
        verdict = verdicts.get(index, {})
        answer = answers.get(index, "NOT STATED")
        passed = verdict.get("passed") is True and answer.upper() != "NOT STATED"
        results.append(
            {
                "question": item["question"],
                "expected": item["expected"],
                "answer": answer,
                "passed": passed,
                "missing": "" if passed else str(verdict.get("missing") or "旁白没有讲出这个推理"),
            }
        )
    return results


def _apply_repair(frames: list[StoryboardFrameDraft], rewrites: list[dict[str, Any]]) -> list[StoryboardFrameDraft]:
    by_no = {
        number: " ".join(str(item.get("narration") or "").split())
        for item in rewrites
        if (number := _int(item.get("frame_no"))) is not None and str(item.get("narration") or "").strip()
    }
    repaired = []
    for frame in frames:
        text = by_no.get(frame.frame_no)
        if not text or len(text.split()) > _MAX_NARRATION_WORDS * 2:
            repaired.append(frame)
            continue
        update: dict[str, Any] = {"narration": text, "narration_word_count": len(text.split())}
        if not frame.subtitle_text or frame.subtitle_text.strip() == frame.narration.strip():
            update["subtitle_text"] = text
        repaired.append(frame.model_copy(update=update))
    return repaired


def ensure_comprehensible(
    frames: list[StoryboardFrameDraft],
    story_map: list[StoryMapNode],
    chat: ChatJsonFn,
) -> tuple[list[StoryboardFrameDraft], dict[str, Any]]:
    """Check the episode's narration; rewrite once if a question fails. Returns (frames, report)."""
    scoped_beats = {frame.story_beat_id for frame in frames}
    questions = [item for item in comprehension_questions(story_map) if item["beat_id"] in scoped_beats]
    if not questions:
        return frames, {"status": "not_applicable", "prompt_version": COMPREHENSION_PROMPT_VERSION}
    try:
        results = check_comprehension(frames, questions, chat)
        repaired = False
        failures = [item for item in results if not item["passed"]]
        if failures:
            rewrites = _ask(
                chat,
                _repair_messages(
                    frames,
                    [{"question": f["question"], "expected": f["expected"], "missing": f["missing"]} for f in failures],
                    _setup_details([node for node in story_map if node.beat_id in scoped_beats]),
                ),
                "frames",
            )
            candidate = _apply_repair(frames, rewrites)
            if candidate != frames:
                frames, repaired = candidate, True
                results = check_comprehension(frames, questions, chat)
    except Exception as exc:  # the check is a reviewer, never a reason to lose the storyboard
        return frames, {
            "status": "unavailable",
            "message": f"旁白可理解性检查没能完成：{exc}",
            "prompt_version": COMPREHENSION_PROMPT_VERSION,
        }
    passed = all(item["passed"] for item in results)
    return frames, {
        "status": "passed" if passed else "failed",
        "repaired": repaired,
        "questions": results,
        "prompt_version": COMPREHENSION_PROMPT_VERSION,
    }


__all__ = [
    "COMPREHENSION_PROMPT_VERSION",
    "check_comprehension",
    "comprehension_questions",
    "ensure_comprehensible",
    "narration_states",
    "unstated_must_say",
]
