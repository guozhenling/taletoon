from __future__ import annotations

from typing import Any

from taletoon.picturebook.prompt_builder import PROMPT_VERSION, build_picturebook_image_prompt
from taletoon.picturebook.schemas import PicturebookPageDraft, PicturebookPlan, PicturebookPlanRequest

_DEFAULT_STORY_ROLES = (
    "title",
    "scene",
    "problem",
    "first_action",
    "change",
    "resolution_action",
    "result",
    "review",
)

_ROLE_GOALS = {
    "title": "标题/人物登场",
    "scene": "场景建立",
    "problem": "问题出现",
    "first_action": "第一次行动",
    "change": "变化/障碍",
    "resolution_action": "解决行动",
    "result": "结果与情绪",
    "reflection": "故事反思",
    "celebration": "庆祝与表达",
    "review": "复习/跟读",
}


def _reference_report_ids(source_reference: dict | None) -> list[str]:
    if not source_reference:
        return []
    reports = source_reference.get("source_reports") or []
    return [str(report.get("run_id")) for report in reports if report.get("run_id")]


def _style_summary(source_reference: dict | None) -> str:
    if not source_reference:
        return ""
    primary_style = source_reference.get("primary_style") or {}
    common_patterns = source_reference.get("common_patterns") or {}
    return str(
        primary_style.get("style_summary") or ", ".join(common_patterns.get("style_summaries") or []) or ""
    ).strip()


def _negative_prompt(source_reference: dict | None) -> str:
    if not source_reference:
        return "no scary mood, no copied character, no watermark, no logo, no unsafe objects"
    constraints = source_reference.get("generation_constraints") or {}
    return str(
        constraints.get("negative_prompt")
        or "No copied face, voice, watermark, logo, exact room, exact outfit, or exact shot sequence."
    )


def _format_time(seconds: int) -> str:
    minutes, remainder = divmod(max(seconds, 0), 60)
    return f"{minutes}:{remainder:02d}"


def _time_range(index: int, page_count: int, total_seconds: int) -> str:
    start = round(index * total_seconds / page_count)
    end = round((index + 1) * total_seconds / page_count)
    return f"{_format_time(start)}-{_format_time(end)}"


def _story_page_count(request: PicturebookPlanRequest) -> int:
    if request.page_count == 4:
        return 8
    return min(max(request.page_count, 7), 10)


def _topic_title(request: PicturebookPlanRequest, learning_word: str) -> str:
    return request.topic_name or f"Little Bear Learns {learning_word.title()}"


def _target_vocabulary(request: PicturebookPlanRequest, learning_word: str) -> list[str]:
    words = [learning_word]
    words.extend(request.target_vocabulary)
    words.extend([request.target_word])
    ordered: list[str] = []
    for word in words:
        cleaned = word.strip().lower()
        if cleaned and cleaned not in ordered:
            ordered.append(cleaned)
    return ordered[:4]


def _join_words(words: list[str]) -> str:
    if not words:
        return ""
    if len(words) == 1:
        return words[0]
    return f"{', '.join(words[:-1])}, and {words[-1]}"


def _review_chinese(words: list[str], learning_word: str, learning_word_cn: str) -> str:
    translated = [f"{word}（{learning_word_cn}）" if word == learning_word else word for word in words]
    return f"一起说：{_join_words(translated)}。"


def _state(location: str, emotion: str, goal: str) -> dict[str, str]:
    return {"location": location, "emotion": emotion, "goal": goal}


def _story_specs(
    title: str,
    learning_word: str,
    vocabulary: list[str],
    learning_word_cn: str,
) -> list[dict[str, Any]]:
    object_word = next((word for word in vocabulary if word != learning_word), "friend")
    review_words = _join_words(vocabulary)
    return [
        {
            "role": "title",
            "beat": f"introduce {title}",
            "english": f"Little Bear is {learning_word}.",
            "chinese": f"小熊很{learning_word_cn}。",
            "camera": "storybook title card, little bear faces the viewer in a sunny garden",
            "action": "Little Bear waves while the red scarf moves gently.",
            "emotion": "curious",
            "previous": _state("garden gate", "calm", "meet the hero"),
            "next": _state("garden path", "curious", "enter the story"),
        },
        {
            "role": "scene",
            "beat": "set the garden scene",
            "english": "The garden is quiet.",
            "chinese": "花园很安静。",
            "camera": "wide garden shot with the same apple tree, path, and soft morning light",
            "action": "Little Bear walks slowly and looks around.",
            "emotion": "peaceful",
            "previous": _state("garden path", "curious", "enter the story"),
            "next": _state("apple tree", "focused", "notice the goal"),
        },
        {
            "role": "problem",
            "beat": f"{object_word} is missing",
            "english": f"Where is the {object_word}?",
            "chinese": f"{object_word}在哪里？",
            "camera": "medium shot near the apple tree with an empty basket",
            "action": "Little Bear points to the empty basket.",
            "emotion": "worried",
            "previous": _state("apple tree", "focused", "notice the goal"),
            "next": _state("garden path", "determined", "start looking"),
        },
        {
            "role": "first_action",
            "beat": "ask a friend for help",
            "english": "Bear asks a friend for help.",
            "chinese": "小熊请朋友帮忙。",
            "camera": "two-character medium shot on the same garden path",
            "action": "Little Bear and a small bird look under safe garden leaves.",
            "emotion": "hopeful",
            "previous": _state("garden path", "determined", "start looking"),
            "next": _state("leaf pile", "hopeful", "search together"),
        },
        {
            "role": "change",
            "beat": "a windy obstacle changes the plan",
            "english": "Oh no, the wind blows.",
            "chinese": "糟糕，风吹起来了。",
            "camera": "dynamic shot with leaves moving while the red scarf stays visible",
            "action": "Little Bear holds the scarf and keeps walking.",
            "emotion": "surprised",
            "previous": _state("leaf pile", "hopeful", "search together"),
            "next": _state("small bridge", "brave", "keep trying"),
        },
        {
            "role": "resolution_action",
            "beat": "use bravery to solve the problem",
            "english": f"Bear is {learning_word} and tries again.",
            "chinese": f"小熊很{learning_word_cn}，再试一次。",
            "camera": "close medium shot, bear safely reaches beside the apple tree",
            "action": "Little Bear carefully lifts a leaf and finds the clue.",
            "emotion": "brave",
            "previous": _state("small bridge", "brave", "keep trying"),
            "next": _state("apple tree", "excited", "find the answer"),
        },
        {
            "role": "result",
            "beat": "the goal is found",
            "english": f"Here is the {object_word}!",
            "chinese": f"{object_word}找到了！",
            "camera": "happy reveal shot beside the same apple tree and basket",
            "action": "Little Bear smiles and shares with the friend.",
            "emotion": "happy",
            "previous": _state("apple tree", "excited", "find the answer"),
            "next": _state("garden picnic", "proud", "celebrate"),
        },
        {
            "role": "review",
            "beat": f"review {review_words}",
            "english": f"Say {review_words}.",
            "chinese": _review_chinese(vocabulary, learning_word, learning_word_cn),
            "camera": "final review card style scene with bear, friend, and garden objects",
            "action": "Little Bear points to each review object and invites the viewer to repeat.",
            "emotion": "proud",
            "previous": _state("garden picnic", "proud", "celebrate"),
            "next": _state("garden picnic", "warm", "review complete"),
        },
    ]


def _trim_specs(specs: list[dict[str, Any]], page_count: int) -> list[dict[str, Any]]:
    if page_count >= len(specs):
        selected = specs[:page_count]
    else:
        keep_middle = max(page_count - 2, 0)
        selected = [specs[0], *specs[1 : 1 + keep_middle], specs[-1]]

    # Short variants may remove the result page; reconnect each retained beat.
    for index in range(1, len(selected)):
        selected[index]["previous"] = selected[index - 1]["next"]
    return selected


def _extended_story_specs(vocabulary: list[str]) -> list[dict[str, Any]]:
    return [
        {
            "role": "reflection",
            "beat": "pause and remember the helpful choice",
            "english": "We can help our friends.",
            "chinese": "我们可以帮助朋友。",
            "camera": "gentle close medium shot under the same apple tree",
            "action": "Little Bear and the friend look at the found object and nod together.",
            "emotion": "grateful",
            "previous": _state("garden picnic", "proud", "celebrate"),
            "next": _state("garden picnic", "grateful", "remember the lesson"),
        },
        {
            "role": "celebration",
            "beat": "celebrate the shared solution",
            "english": "We did it together!",
            "chinese": "我们一起做到了！",
            "camera": "wide joyful garden shot with the same characters and soft sunlight",
            "action": "Little Bear and the friend share a gentle high five.",
            "emotion": "joyful",
            "previous": _state("garden picnic", "grateful", "remember the lesson"),
            "next": _state("garden picnic", "warm", "review complete"),
        },
    ]


def _with_prompt_sections(plan: PicturebookPlan) -> PicturebookPlan:
    for page in plan.pages:
        prompt = build_picturebook_image_prompt(plan, page)
        page.data = {
            **(page.data or {}),
            "provider_prompt_version": PROMPT_VERSION,
            "prompt_sections": prompt.sections,
        }
    return plan


def build_story_plan(request: PicturebookPlanRequest, source_reference: dict | None) -> PicturebookPlan:
    learning_word = (request.primary_learning_word or request.target_word).strip().lower()
    title = _topic_title(request, learning_word)
    vocabulary = _target_vocabulary(request, learning_word)
    page_count = _story_page_count(request)
    total_seconds = request.target_duration_seconds or 60
    reference_report_ids = _reference_report_ids(source_reference)
    style_summary = _style_summary(source_reference)
    negative_prompt = _negative_prompt(source_reference)
    continuity_constraints = [
        "same little bear with a red scarf",
        "same sunny garden and apple tree",
        "same warm preschool storybook style",
        "do not copy exact reference characters, rooms, voices, logos, or shot sequence",
    ]

    base_visual = (
        "original continuous toddler English story picturebook, little bear protagonist with a red scarf, "
        "sunny garden, apple tree, warm safe preschool mood, no text inside image"
    )
    if style_summary:
        base_visual += f", adapted abstract style pattern: {style_summary}"

    learning_word_cn = (
        request.target_word_cn
        if request.target_word == learning_word
        else {"brave": "勇敢", "happy": "开心"}.get(learning_word, learning_word)
    ).strip()
    story_specs = _story_specs(title, learning_word, vocabulary, learning_word_cn)
    if page_count > len(story_specs):
        story_specs = story_specs[:-1] + _extended_story_specs(vocabulary) + story_specs[-1:]

    pages = []
    for index, spec in enumerate(_trim_specs(story_specs, page_count)):
        pages.append(
            PicturebookPageDraft(
                page_no=index + 1,
                time_range=_time_range(index, page_count, total_seconds),
                learning_goal=_ROLE_GOALS[spec["role"]],
                english_sentence=spec["english"],
                chinese_gloss=spec["chinese"],
                tts_text=spec["english"],
                visual_prompt=f"{base_visual}. Scene role: {spec['role']}. {spec['camera']}.",
                camera_prompt=spec["camera"],
                action_prompt=spec["action"],
                negative_prompt=negative_prompt,
                data={
                    "source": "story_narrative_v1",
                    "target_word": learning_word,
                    "target_word_cn": request.target_word_cn,
                    "topic_name": title,
                    "scene_role": spec["role"],
                    "story_beat": spec["beat"],
                    "learning_targets": vocabulary,
                    "previous_state": spec["previous"],
                    "next_state": spec["next"],
                    "continuity_constraints": continuity_constraints,
                    "reference_report_ids": reference_report_ids,
                    "emotion": spec["emotion"],
                    "quality_checks": {
                        "page_count_range": "7-10",
                        "target_duration_seconds": total_seconds,
                        "has_previous_state": bool(spec["previous"]),
                        "has_next_state": bool(spec["next"]),
                    },
                },
            )
        )

    plan = PicturebookPlan(
        character_bible={
            "protagonist": "Little Bear, an original preschool bear character",
            "fixed_features": "red scarf, rounded ears, gentle eyes, child-safe proportions",
            "supporting_friend": "small original garden friend, simple shape, no copied reference identity",
            "continuity": "keep bear face, scarf, body shape, scale, and friendly emotion consistent across pages",
        },
        style_bible={
            "template_id": "story_narrative_v1",
            "story_title": title,
            "art_direction": "warm original toddler storybook illustration",
            "style_reference": style_summary,
            "layout": "vertical 9:16 continuous story pages with subtitle-safe lower area",
        },
        safety_rules={
            "age": request.age_range,
            "language": "one short preschool English sentence per page",
            "continuity": "each page must preserve previous_state to next_state narrative logic",
            "image_text": "model image should contain no text; the app overlays verified subtitles later",
        },
        pages=pages,
        bgm_prompt="gentle bedtime story ukulele, light xylophone, soft page-turn feeling, low volume",
        voice_prompt="gentle original narrator voice, warm preschool pacing, clear English repetition",
        negative_prompt=negative_prompt,
    )
    return _with_prompt_sections(plan)
