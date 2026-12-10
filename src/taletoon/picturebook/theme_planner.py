from __future__ import annotations

from typing import Any

from taletoon.picturebook.prompt_builder import PROMPT_VERSION, build_picturebook_image_prompt
from taletoon.picturebook.schemas import PicturebookPageDraft, PicturebookPlan, PicturebookPlanRequest

_COLOR_CN = {
    "red": "红色",
    "yellow": "黄色",
    "blue": "蓝色",
    "green": "绿色",
    "orange": "橙色",
    "purple": "紫色",
    "pink": "粉色",
    "brown": "棕色",
    "black": "黑色",
    "white": "白色",
}


def _reference_report_ids(source_reference: dict | None) -> list[str]:
    if not source_reference:
        return []
    reports = source_reference.get("source_reports") or []
    return [str(report.get("run_id")) for report in reports if report.get("run_id")]


def _style_summary(source_reference: dict | None) -> str:
    if not source_reference:
        return ""
    common_patterns = source_reference.get("common_patterns") or {}
    primary_style = source_reference.get("primary_style") or {}
    return str(
        primary_style.get("style_summary") or ", ".join(common_patterns.get("style_summaries") or []) or ""
    ).strip()


def _negative_prompt(source_reference: dict | None) -> str:
    if not source_reference:
        return "no scary mood, no copied character, no watermark, no logo, no unsafe objects"
    constraints = source_reference.get("generation_constraints") or {}
    return str(constraints.get("negative_prompt") or "No watermark, logo, copied face, or copied voice.")


def _format_time(seconds: int) -> str:
    minutes, remainder = divmod(max(seconds, 0), 60)
    return f"{minutes}:{remainder:02d}"


def _time_range(index: int, page_count: int, total_seconds: int) -> str:
    start = round(index * total_seconds / page_count)
    end = round((index + 1) * total_seconds / page_count)
    return f"{_format_time(start)}-{_format_time(end)}"


def _theme_page_count(request: PicturebookPlanRequest, vocabulary_count: int) -> int:
    if request.page_count == 4:
        return min(max(vocabulary_count + 2, 5), 8)
    return min(max(request.page_count, vocabulary_count + 2, 5), 8)


def _ordered_vocabulary(request: PicturebookPlanRequest) -> list[str]:
    words = []
    if request.primary_learning_word:
        words.append(request.primary_learning_word)
    words.extend(request.target_vocabulary)
    ordered: list[str] = []
    for word in words:
        cleaned = word.strip().lower()
        if cleaned and cleaned not in ordered:
            ordered.append(cleaned)
    return ordered


def _join_words(words: list[str]) -> str:
    if not words:
        return ""
    if len(words) == 1:
        return words[0]
    return f"{', '.join(words[:-1])}, and {words[-1]}"


def _word_cn(word: str) -> str:
    return _COLOR_CN.get(word, word)


def _state(page_no: int, focus: str, progress: str) -> dict[str, Any]:
    return {"page": str(page_no), "focus": focus, "progress": progress}


def _theme_specs(topic_name: str, vocabulary: list[str], page_count: int) -> list[dict[str, Any]]:
    review_words = _join_words(vocabulary)
    specs: list[dict[str, Any]] = [
        {
            "role": "theme_intro",
            "goal": "主题引入",
            "beat": f"introduce {topic_name}",
            "english": f"Look at {topic_name}.",
            "chinese": f"来看{topic_name}。",
            "camera": "bright opening page with simple child-safe theme objects",
            "action": "The mascot opens a picture card and invites the viewer to look.",
            "targets": vocabulary,
        }
    ]
    object_slots = max(page_count - 2, 1)
    for word in vocabulary[:object_slots]:
        specs.append(
            {
                "role": "target_word",
                "goal": "主题词练习",
                "beat": f"practice {word}",
                "english": f"I see {word}.",
                "chinese": f"我看见{_word_cn(word)}。",
                "camera": f"single clear {word} theme object centered for toddler recognition",
                "action": f"The mascot points to the {word} object while keeping the page simple.",
                "targets": [word],
            }
        )
    while len(specs) < page_count - 1:
        word = vocabulary[(len(specs) - 1) % len(vocabulary)]
        specs.append(
            {
                "role": "sentence_practice",
                "goal": "句式重复练习",
                "beat": f"repeat I see pattern with {word}",
                "english": f"I see {word}.",
                "chinese": f"我看见{_word_cn(word)}。",
                "camera": f"repeat practice card with the {word} object and a friendly mascot",
                "action": "The mascot taps the rhythm for repeat-after-me practice.",
                "targets": [word],
            }
        )
    specs.append(
        {
            "role": "review",
            "goal": "复习/跟读",
            "beat": f"review {review_words}",
            "english": f"Say {review_words}.",
            "chinese": f"一起说：{review_words}。",
            "camera": "final review page showing all target objects as large simple icons",
            "action": "The mascot points to each target word in order and pauses for repetition.",
            "targets": vocabulary,
        }
    )
    return specs[:page_count]


def _with_prompt_sections(plan: PicturebookPlan) -> PicturebookPlan:
    for page in plan.pages:
        prompt = build_picturebook_image_prompt(plan, page)
        page.data = {
            **(page.data or {}),
            "provider_prompt_version": PROMPT_VERSION,
            "prompt_sections": prompt.sections,
        }
    return plan


def build_theme_plan(request: PicturebookPlanRequest, source_reference: dict | None) -> PicturebookPlan:
    vocabulary = _ordered_vocabulary(request)
    topic_name = request.topic_name or request.target_word or "Theme Words"
    page_count = _theme_page_count(request, len(vocabulary))
    total_seconds = request.target_duration_seconds or min(max(page_count * 5, 15), 45)
    reference_report_ids = _reference_report_ids(source_reference)
    style_summary = _style_summary(source_reference)
    negative_prompt = _negative_prompt(source_reference)
    continuity_constraints = [
        "same friendly learning mascot",
        "same bright classroom card layout",
        "same sentence pattern: I see {word}.",
        "no copied reference character, watermark, logo, face, or voice",
    ]
    base_visual = (
        "simple toddler English theme picturebook, friendly original mascot, bright classroom cards, "
        "large clear object, uncluttered background, no text inside image"
    )
    if style_summary:
        base_visual += f", adapted abstract style pattern: {style_summary}"

    pages = []
    for index, spec in enumerate(_theme_specs(topic_name, vocabulary, page_count)):
        previous_focus = "start" if index == 0 else pages[-1].data["next_state"]["focus"]
        next_focus = "review complete" if index == page_count - 1 else "continue vocabulary practice"
        previous_progress = "before" if index == 0 else "after"
        pages.append(
            PicturebookPageDraft(
                page_no=index + 1,
                time_range=_time_range(index, page_count, total_seconds),
                learning_goal=spec["goal"],
                english_sentence=spec["english"],
                chinese_gloss=spec["chinese"],
                tts_text=spec["english"],
                visual_prompt=f"{base_visual}. Page role: {spec['role']}. {spec['camera']}.",
                camera_prompt=spec["camera"],
                action_prompt=spec["action"],
                negative_prompt=negative_prompt,
                data={
                    "source": "simple_theme_v1",
                    "target_word": spec["targets"][0] if spec["targets"] else vocabulary[0],
                    "target_word_cn": _word_cn(spec["targets"][0]) if spec["targets"] else _word_cn(vocabulary[0]),
                    "topic_name": topic_name,
                    "scene_role": spec["role"],
                    "story_beat": spec["beat"],
                    "learning_targets": spec["targets"],
                    "previous_state": _state(index, previous_focus, previous_progress),
                    "next_state": _state(index + 1, next_focus, "after"),
                    "continuity_constraints": continuity_constraints,
                    "reference_report_ids": reference_report_ids,
                    "quality_checks": {
                        "covered_vocabulary": vocabulary,
                        "sentence_pattern": "I see {word}.",
                        "review_page": spec["role"] == "review",
                        "english_chinese_count_match": True,
                    },
                },
            )
        )

    plan = PicturebookPlan(
        character_bible={
            "mascot": "same friendly original learning mascot",
            "fixed_features": "round face, soft expression, simple child-safe proportions",
            "continuity": "keep mascot, classroom cards, object scale, and subtitle-safe layout consistent",
        },
        style_bible={
            "template_id": "simple_theme_v1",
            "topic_name": topic_name,
            "art_direction": "bright simple toddler English theme picturebook",
            "style_reference": style_summary,
            "layout": "vertical 9:16, one large target object per page, clean subtitle area",
        },
        safety_rules={
            "age": request.age_range,
            "language": "repeatable preschool sentence pattern with target vocabulary coverage",
            "image_text": "model image should contain no text; the app overlays verified subtitles later",
        },
        pages=pages,
        bgm_prompt="light xylophone and soft claps for toddler vocabulary practice, low volume",
        voice_prompt="warm guided preschool English voice, clear repeat-after-me pacing",
        negative_prompt=negative_prompt,
    )
    return _with_prompt_sections(plan)
