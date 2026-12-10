from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from taletoon.picturebook.continuity import PicturebookIssue, has_blocking_issues, validate_continuity
from taletoon.picturebook.fairy_tale_quality import validate_fairy_tale_structure
from taletoon.picturebook.repositories import get_picturebook_project, list_picturebook_pages

_PUNCTUATION = ".!?"
_PROMPT_LEAK_TOKENS = ("benchmark report", "original report", "source report", "run_id=", "报告")
_PROMPT_COPY_TOKENS = (
    "copy the exact",
    "exact benchmark",
    "exact room",
    "exact framing",
    "exact logo",
    "照抄",
    "verbatim",
)
_IRRELEVANT_WORD_TOKENS = ("apple", "banana", "pear", "peach", "potato", "carrot")


def build_quality_categories(report: dict[str, Any]) -> dict[str, list[PicturebookIssue]]:
    """Map legacy quality buckets into the story-focused API categories."""
    all_issues = (
        list(report.get("story_issues") or [])
        + list(report.get("continuity_issues") or [])
        + list(report.get("script_issues") or [])
        + list(report.get("prompt_issues") or [])
    )
    categories: dict[str, list[PicturebookIssue]] = {
        "story_structure_issues": [],
        "character_issues": [],
        "learning_alignment_issues": [],
        "age_adaptation_issues": [],
    }
    for issue in all_issues:
        code = str(issue.get("code") or "").lower()
        if code.startswith("story.") or any(token in code for token in ("causal", "beat", "ending", "payoff")):
            categories["story_structure_issues"].append(issue)
        elif any(token in code for token in ("character", "role", "drift", "continuity")):
            categories["character_issues"].append(issue)
        elif any(token in code for token in ("learning", "vocabulary", "target_word", "target_vocabulary")):
            categories["learning_alignment_issues"].append(issue)
        elif any(token in code for token in ("age", "sentence", "language")):
            categories["age_adaptation_issues"].append(issue)
    return categories


def _issue(
    *,
    code: str,
    severity: str,
    page_no: int,
    message: str,
    details: dict[str, Any] | None = None,
) -> PicturebookIssue:
    return {
        "code": code,
        "severity": severity,
        "page_no": page_no,
        "message": message,
        "details": details or {},
    }


def _page_data(page: Any) -> dict[str, Any]:
    data = getattr(page, "data", {}) or {}
    return data if isinstance(data, dict) else {}


def _page_no(value: Any) -> int:
    return int(getattr(value, "page_no", 0) or 0)


def _target_word(page: Any) -> str:
    data = _page_data(page)
    candidate = str(data.get("target_word") or "").strip()
    if candidate:
        return candidate
    prompt_sections = data.get("prompt_sections")
    if isinstance(prompt_sections, dict):
        candidate = str(prompt_sections.get("target_word") or "").strip()
        if candidate:
            return candidate
    return str(data.get("target_word") or "").strip()


def _target_word_cn(page: Any) -> str:
    data = _page_data(page)
    candidate = str(data.get("target_word_cn") or "").strip()
    if candidate:
        return candidate
    prompt_sections = data.get("prompt_sections")
    if isinstance(prompt_sections, dict):
        candidate = str(prompt_sections.get("target_word_cn") or "").strip()
        if candidate:
            return candidate
    return str(data.get("target_word_cn") or "").strip()


def _target_vocabulary(page: Any) -> list[str]:
    data = _page_data(page)
    value = data.get("learning_targets") or data.get("target_vocabulary")
    if not isinstance(value, list):
        return []
    return [str(item).strip().lower() for item in value if str(item).strip()]


def _prompt_text(page: Any) -> str:
    data = _page_data(page)
    prompt_sections = data.get("prompt_sections")
    parts = [
        str(getattr(page, "visual_prompt", "") or ""),
        str(getattr(page, "camera_prompt", "") or ""),
        str(getattr(page, "action_prompt", "") or ""),
        str(getattr(page, "negative_prompt", "") or ""),
    ]
    if isinstance(prompt_sections, dict):
        parts.append(str(prompt_sections))
    return " ".join(part.strip() for part in parts if part).lower()


def validate_script_quality(plan: Any) -> list[PicturebookIssue]:
    issues: list[PicturebookIssue] = []
    for page in list(getattr(plan, "pages", []) or []):
        page_no = _page_no(page)
        english = str(getattr(page, "english_sentence", "") or "").strip()
        chinese = str(getattr(page, "chinese_gloss", "") or "").strip()
        english_lower = english.lower()
        target_word = _target_word(page)
        target_word_lower = target_word.lower()
        target_word_cn = _target_word_cn(page)
        target_vocabulary = _target_vocabulary(page)
        prompt_text = _prompt_text(page)
        page_data = _page_data(page)
        is_story_page = page_data.get("source") == "story_narrative_v1"
        is_theme_page = page_data.get("source") == "simple_theme_v1"
        scene_role = str(page_data.get("scene_role") or "").strip().lower()
        is_theme_learning_page = scene_role in {"target_word", "sentence_practice"}

        if not english:
            issues.append(
                _issue(
                    code="quality.missing_english",
                    severity="error",
                    page_no=page_no,
                    message="page is missing english_sentence",
                    details={"field": "english_sentence"},
                )
            )
        if not chinese:
            issues.append(
                _issue(
                    code="quality.missing_chinese",
                    severity="error",
                    page_no=page_no,
                    message="page is missing chinese_gloss",
                    details={"field": "chinese_gloss"},
                )
            )
        if not target_word:
            issues.append(
                _issue(
                    code="quality.missing_target_word",
                    severity="error",
                    page_no=page_no,
                    message="page is missing target word metadata",
                    details={"field": "target_word"},
                )
            )

        if english and english[-1] not in _PUNCTUATION:
            issues.append(
                _issue(
                    code="quality.english_missing_terminal_punctuation",
                    severity="warning",
                    page_no=page_no,
                    message="english sentence should end with terminal punctuation",
                    details={"english_sentence": english},
                )
            )

        target_word_required = bool(target_word_lower and target_word_lower in english_lower)
        if target_word_lower and is_theme_learning_page and target_word_lower not in english_lower:
            issues.append(
                _issue(
                    code="quality.target_word_not_covered",
                    severity="error",
                    page_no=page_no,
                    message="english sentence does not cover the page learning word",
                    details={"target_word": target_word, "english_sentence": english},
                )
            )
        elif target_word_lower and not is_story_page and not is_theme_page and target_word_lower not in english_lower:
            issues.append(
                _issue(
                    code="quality.target_word_not_covered",
                    severity="error",
                    page_no=page_no,
                    message="english sentence does not cover the target word",
                    details={"target_word": target_word, "english_sentence": english},
                )
            )
        if (
            target_word_required
            and target_word_cn
            and chinese
            and (is_story_page or is_theme_learning_page)
            and target_word_cn not in chinese
        ):
            issues.append(
                _issue(
                    code="quality.target_word_cn_not_covered",
                    severity="error",
                    page_no=page_no,
                    message="chinese gloss does not cover the target word meaning",
                    details={"target_word_cn": target_word_cn, "chinese_gloss": chinese},
                )
            )
        if (
            target_vocabulary
            and is_theme_learning_page
            and not any(word in english_lower for word in target_vocabulary)
        ):
            issues.append(
                _issue(
                    code="quality.target_vocabulary_not_covered",
                    severity="error",
                    page_no=page_no,
                    message="english sentence does not cover the page learning vocabulary",
                    details={"target_vocabulary": target_vocabulary, "english_sentence": english},
                )
            )
        elif (
            target_vocabulary
            and not is_story_page
            and not is_theme_page
            and not any(word in english_lower for word in target_vocabulary)
        ):
            issues.append(
                _issue(
                    code="quality.target_vocabulary_not_covered",
                    severity="error",
                    page_no=page_no,
                    message="english sentence does not cover the target vocabulary list",
                    details={"target_vocabulary": target_vocabulary, "english_sentence": english},
                )
            )

        unrelated = (
            []
            if is_story_page
            else [
                token
                for token in _IRRELEVANT_WORD_TOKENS
                if token in prompt_text and token not in target_vocabulary and token != target_word_lower
            ]
        )
        if unrelated:
            issues.append(
                _issue(
                    code="quality.irrelevant_vocabulary",
                    severity="error",
                    page_no=page_no,
                    message="page prompt introduces vocabulary that is unrelated to the target word list",
                    details={"irrelevant_words": sorted(set(unrelated))},
                )
            )

    return issues


def validate_prompt_safety(prompt_sections: dict[str, Any]) -> list[PicturebookIssue]:
    page_no = int(prompt_sections.get("page_no") or 0)
    issues: list[PicturebookIssue] = []
    negative_prompt = str(prompt_sections.get("negative_prompt") or "").strip().lower()
    character_consistency = prompt_sections.get("character_consistency")
    consistency_rule = ""
    if isinstance(character_consistency, dict):
        consistency_rule = str(character_consistency.get("rule") or "").strip().lower()
    text_policy = prompt_sections.get("text_policy")
    text_policy_text = str(text_policy).lower() if isinstance(text_policy, dict) else ""

    if not negative_prompt:
        issues.append(
            _issue(
                code="quality.empty_negative_prompt",
                severity="error",
                page_no=page_no,
                message="prompt_sections must provide a non-empty negative_prompt",
                details={"negative_prompt": ""},
            )
        )
    if "same" not in consistency_rule and "consistent" not in consistency_rule:
        issues.append(
            _issue(
                code="quality.missing_prompt_person_consistency",
                severity="error",
                page_no=page_no,
                message="prompt_sections must include an explicit character consistency rule",
                details={"character_consistency": character_consistency or {}},
            )
        )
    if not text_policy_text:
        issues.append(
            _issue(
                code="quality.missing_prompt_voice_constraint",
                severity="error",
                page_no=page_no,
                message="prompt_sections must preserve a no-source-voice constraint in text policy",
                details={"text_policy": {}},
            )
        )
    if "watermark" not in negative_prompt and "logo" not in negative_prompt and "watermark" not in text_policy_text:
        issues.append(
            _issue(
                code="quality.missing_prompt_watermark_logo_constraint",
                severity="error",
                page_no=page_no,
                message="prompt_sections must ban watermark/logo rendering",
                details={"negative_prompt": negative_prompt},
            )
        )
    has_reference_inputs = any(
        key in prompt_sections for key in ("reference_report_ids", "source_report_excerpt", "reference_prompt")
    )
    if (
        has_reference_inputs
        and "copy" not in negative_prompt
        and "reference" not in negative_prompt
        and "source" not in negative_prompt
    ):
        issues.append(
            _issue(
                code="quality.missing_prompt_no_reference_copy_constraint",
                severity="error",
                page_no=page_no,
                message="prompt_sections must ban copying reference material verbatim",
                details={"negative_prompt": negative_prompt},
            )
        )

    return issues


def validate_picturebook_quality(plan: Any) -> list[PicturebookIssue]:
    issues = validate_script_quality(plan)
    for page in list(getattr(plan, "pages", []) or []):
        page_no = _page_no(page)
        prompt_sections = _page_data(page).get("prompt_sections")
        if isinstance(prompt_sections, dict):
            issues.extend(validate_prompt_safety({"page_no": page_no, **prompt_sections}))

        prompt_text = _prompt_text(page)
        excerpt = str(_page_data(page).get("source_report_excerpt") or "").strip().lower()
        if any(token in prompt_text for token in _PROMPT_LEAK_TOKENS) or (excerpt and excerpt in prompt_text):
            issues.append(
                _issue(
                    code="quality.prompt_leaks_source_report",
                    severity="error",
                    page_no=page_no,
                    message="prompt leaks raw source report content or identifiers",
                    details={"matched_excerpt": excerpt or "source report token"},
                )
            )
        if any(token in prompt_text for token in _PROMPT_COPY_TOKENS) or (excerpt and excerpt in prompt_text):
            issues.append(
                _issue(
                    code="quality.prompt_copy_risk",
                    severity="error",
                    page_no=page_no,
                    message="prompt contains copy-risk instructions or benchmark-specific details",
                    details={"matched_excerpt": excerpt or "copy-risk token"},
                )
            )

    return issues


def run_project_quality_checks(session, project_id: str) -> dict[str, Any]:
    project = get_picturebook_project(session, project_id)
    if project is None:
        return {
            "project_id": project_id,
            "continuity_issues": [],
            "script_issues": [],
            "prompt_issues": [],
            "has_blocking_issues": False,
        }

    pages = list_picturebook_pages(session, project_id)
    plan = SimpleNamespace(
        project_id=project_id,
        target_word=getattr(project, "target_word", ""),
        target_word_cn=getattr(project, "target_word_cn", ""),
        character_bible=getattr(project, "character_bible", {}) or {},
        style_bible=getattr(project, "style_bible", {}) or {},
        safety_rules=getattr(project, "safety_rules", {}) or {},
        pages=pages,
    )
    continuity_issues = validate_continuity(plan)
    script_issues = validate_script_quality(plan)
    prompt_issues: list[PicturebookIssue] = []
    for page in pages:
        prompt_sections = _page_data(page).get("prompt_sections")
        if isinstance(prompt_sections, dict):
            prompt_issues.extend(validate_prompt_safety({"page_no": _page_no(page), **prompt_sections}))

    story_issues = []
    if getattr(project, "story_template_id", None):
        story_issues = validate_fairy_tale_structure(plan)

    all_issues = continuity_issues + script_issues + prompt_issues
    result = {
        "project_id": project_id,
        "continuity_issues": continuity_issues,
        "script_issues": script_issues,
        "prompt_issues": prompt_issues,
        "has_blocking_issues": has_blocking_issues(all_issues + story_issues),
    }
    if getattr(project, "story_template_id", None):
        result["story_issues"] = story_issues
        result.update(build_quality_categories(result))
    return result


__all__ = [
    "PicturebookIssue",
    "has_blocking_issues",
    "run_project_quality_checks",
    "validate_picturebook_quality",
    "validate_prompt_safety",
    "validate_script_quality",
    "build_quality_categories",
]
