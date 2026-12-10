from __future__ import annotations

import json

from taletoon.picturebook.age_adaptation import resolve_age_adaptation
from taletoon.picturebook.custom_story import CustomStoryInput, build_custom_story_blueprint
from taletoon.picturebook.prompt_builder import PROMPT_VERSION, build_picturebook_image_prompt
from taletoon.picturebook.schemas import PicturebookPageDraft, PicturebookPlan, PicturebookPlanRequest
from taletoon.picturebook.story_library import get_story_template


def _time_range(index: int, count: int, total: int) -> str:
    start = round(index * total / count)
    end = round((index + 1) * total / count)
    return f"{start // 60}:{start % 60:02d}-{end // 60}:{end % 60:02d}"


def _sentence(template, beat, request, policy) -> str:
    pattern = request.learning_pattern or template.recommended_learning.pattern
    if beat.beat_id == "review":
        return pattern
    sentences = {
        "setup": "We are together.",
        "desire": "We have a plan.",
        "inciting_incident": "Oh no, a problem!",
        "attempt_one": "We try again.",
        "failure_one": "That does not work.",
        "attempt_two": "We work together.",
        "failure_two": "The problem is still here.",
        "turning_point": "We make a kind choice.",
        "resolution": "We are safe and happy.",
    }
    sentence = sentences.get(beat.beat_id, beat.action)
    return " ".join(sentence.split()[: policy.max_sentence_words]).rstrip(".!?") + "."


def build_fairy_tale_plan(request: PicturebookPlanRequest, source_reference: dict | None) -> PicturebookPlan:
    if request.story_template_id:
        template = get_story_template(request.story_template_id)
    elif request.custom_story_brief:
        try:
            custom_input = CustomStoryInput.model_validate(json.loads(request.custom_story_brief))
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError("custom_story_brief 必须是有效的自定义故事 JSON") from exc
        template = build_custom_story_blueprint(custom_input)
    else:
        raise ValueError("连续故事需要 story_template_id 或 custom_story_brief")
    policy = resolve_age_adaptation(request.age_range)
    beats = list(template.required_beats)
    if request.page_count < len(beats):
        # Compress the canonical arc evenly while retaining setup and review.
        indexes = [round(index * (len(beats) - 1) / (request.page_count - 1)) for index in range(request.page_count)]
        beats = [beats[index] for index in indexes]
    elif request.page_count > len(beats):
        optional = list(template.optional_beats)
        beats.extend(optional[: request.page_count - len(beats)])
    while len(beats) < request.page_count:
        source = beats[-2] if len(beats) > 1 else beats[-1]
        beats.insert(
            -1,
            source.model_copy(
                update={
                    "beat_id": f"{source.beat_id}_detail_{len(beats)}",
                    "beat_type": "detail",
                    "purpose": "强化故事画面与语言复习",
                    "action": f"A closer story moment: {source.action}",
                    "expected_change": source.expected_change,
                }
            ),
        )
    total = request.target_duration_seconds or max(30, len(beats) * 6)
    vocab = request.learning_vocabulary or template.recommended_learning.vocabulary
    style = str(
        (source_reference or {}).get("primary_style", {}).get("style_summary") or "original soft preschool storybook"
    )
    negative = "no violence, no scary detail, no copied character, no watermark, no logo, no text inside image"
    pages: list[PicturebookPageDraft] = []
    for index, beat in enumerate(beats):
        previous = beats[index - 1].expected_change if index else "story has not started"
        sentence = _sentence(template, beat, request, policy)
        page = PicturebookPageDraft(
            page_no=index + 1,
            time_range=_time_range(index, len(beats), total),
            learning_goal=beat.purpose,
            english_sentence=sentence,
            chinese_gloss=beat.action,
            tts_text=sentence,
            visual_prompt=f"Original {template.title_en} preschool storybook illustration, {style}. Scene: {beat.action}",
            camera_prompt=f"{policy.page_density}; cinematic storybook shot for {beat.beat_type}",
            action_prompt=beat.action,
            negative_prompt=negative,
            data={
                "source": "fairy_tale_v1",
                "story_template_id": template.story_id,
                "story_beat_id": beat.beat_id,
                "story_beat_type": beat.beat_type,
                "scene_role": beat.beat_type,
                "story_beat": {"id": beat.beat_id, "type": beat.beat_type, "purpose": beat.purpose},
                "previous_state": previous,
                "next_state": beat.expected_change,
                "dialogue_segments": [{"speaker": "narrator", "text": sentence}],
                "continuity_constraints": [
                    "same character face, hairstyle, costume, props, palette, and setting logic"
                ],
                "causal_links": {"previous_change": previous, "expected_change": beat.expected_change},
                "learning_pattern": request.learning_pattern or template.recommended_learning.pattern,
                "learning_targets": vocab,
                "age_adaptation": policy.__dict__,
            },
        )
        prompt = build_picturebook_image_prompt(
            PicturebookPlan(
                character_bible={"characters": [item.model_dump() for item in template.characters]},
                style_bible={"style": style},
                safety_rules={"age": request.age_range},
                pages=[],
                bgm_prompt="",
                voice_prompt="",
                negative_prompt=negative,
            ),
            page,
        )
        page.data["provider_prompt_version"] = PROMPT_VERSION
        page.data["prompt_sections"] = prompt.sections
        pages.append(page)
    plan = PicturebookPlan(
        character_bible={
            "story_template_id": template.story_id,
            "characters": [item.model_dump() for item in template.characters],
        },
        style_bible={
            "template_id": template.story_id,
            "art_style": style,
            "continuity": "same characters, props, palette, and locations across pages",
        },
        safety_rules={"age": request.age_range, "age_adaptation": policy.__dict__, "ending": template.ending},
        pages=pages,
        bgm_prompt="gentle storybook ukulele and xylophone, low volume under narration",
        voice_prompt=f"clear preschool English narration, {policy.narration_ratio}, friendly rhythm, short pauses",
        negative_prompt=negative,
    )
    from taletoon.picturebook.fairy_tale_quality import validate_fairy_tale_structure

    quality_issues = validate_fairy_tale_structure(plan)
    for page in plan.pages:
        page.data["quality_checks"] = {
            "story_structure": [issue for issue in quality_issues if issue.get("page_no") in {0, page.page_no}],
            "continuity": {"character_bible": True, "style_bible": True},
            "learning_alignment": bool(page.english_sentence and vocab),
            "age_adaptation": bool(page.data.get("age_adaptation")),
        }
    plan.character_bible["setup_payoffs"] = [
        {"setup": beats[0].beat_id, "payoff": beats[-2].beat_id if len(beats) > 1 else beats[-1].beat_id}
    ]
    return plan
