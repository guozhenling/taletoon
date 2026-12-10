from __future__ import annotations

from typing import Any, Literal

Severity = Literal["warning", "error"]
PicturebookIssue = dict[str, Any]

_ROLE_ORDER = {
    "title": 0,
    "theme_intro": 0,
    "scene": 1,
    "problem": 2,
    "target_word": 2,
    "first_action": 3,
    "sentence_practice": 3,
    "change": 4,
    "resolution_action": 5,
    "result": 6,
    "reflection": 7,
    "celebration": 8,
    "review": 9,
}


def _issue(
    *,
    code: str,
    severity: Severity,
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


def has_blocking_issues(issues: list[PicturebookIssue]) -> bool:
    for issue in issues:
        if isinstance(issue, dict):
            if issue.get("severity") == "error":
                return True
            continue
        if getattr(issue, "severity", None) == "error":
            return True
    return False


def _page_data(page: Any) -> dict[str, Any]:
    data = getattr(page, "data", {}) or {}
    return data if isinstance(data, dict) else {}


def _prompt_text(page: Any) -> str:
    parts = [
        str(getattr(page, "visual_prompt", "") or ""),
        str(getattr(page, "camera_prompt", "") or ""),
        str(getattr(page, "action_prompt", "") or ""),
    ]
    return " ".join(part.strip().lower() for part in parts if part).strip()


def _page_role(page: Any) -> str:
    return str(_page_data(page).get("scene_role") or "").strip().lower()


def _normalized_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip().lower() for item in value if str(item).strip()]


def _character_anchors(plan: Any) -> list[str]:
    character_bible = getattr(plan, "character_bible", {}) or {}
    anchors: list[str] = []
    if not isinstance(character_bible, dict):
        return anchors
    for value in character_bible.values():
        if isinstance(value, str) and value.strip():
            anchors.append(value.strip().lower())
        elif isinstance(value, list):
            anchors.extend(str(item).strip().lower() for item in value if str(item).strip())
    return anchors


def _matched_character_anchors(plan: Any, page: Any) -> list[str]:
    text = _prompt_text(page)
    return [anchor for anchor in _character_anchors(plan) if anchor and anchor in text]


def validate_continuity(plan: Any) -> list[PicturebookIssue]:
    pages = list(getattr(plan, "pages", []) or [])
    if len(pages) <= 1:
        return []

    issues: list[PicturebookIssue] = []
    character_anchors = _character_anchors(plan)
    if not character_anchors:
        issues.append(
            _issue(
                code="continuity.missing_character_bible",
                severity="warning",
                page_no=int(getattr(pages[0], "page_no", 1) or 1),
                message="character_bible is missing continuity anchors",
                details={"character_bible": getattr(plan, "character_bible", {}) or {}},
            )
        )

    first_page_no = int(getattr(pages[0], "page_no", 1) or 1)
    baseline_role = _page_role(pages[0])
    baseline_constraints = _normalized_list(_page_data(pages[0]).get("continuity_constraints"))
    baseline_characters = _matched_character_anchors(plan, pages[0])
    previous_role_index = _ROLE_ORDER.get(baseline_role, -1)
    previous_next_state = str(_page_data(pages[0]).get("next_state") or "").strip().lower()
    has_result_role = any(_page_role(page) == "result" for page in pages)

    warned_constraints = False
    warned_previous_state = False
    warned_next_state = False

    if not baseline_constraints:
        issues.append(
            _issue(
                code="continuity.missing_continuity_constraints",
                severity="warning",
                page_no=first_page_no,
                message="page is missing continuity_constraints metadata",
                details={"continuity_constraints": []},
            )
        )
        warned_constraints = True
    if not str(_page_data(pages[0]).get("previous_state") or "").strip():
        issues.append(
            _issue(
                code="continuity.missing_previous_state",
                severity="warning",
                page_no=first_page_no,
                message="page is missing previous_state continuity metadata",
                details={"previous_state": ""},
            )
        )
        warned_previous_state = True
    if not previous_next_state:
        issues.append(
            _issue(
                code="continuity.missing_next_state",
                severity="warning",
                page_no=first_page_no,
                message="page is missing next_state continuity metadata",
                details={"next_state": ""},
            )
        )
        warned_next_state = True

    for page in pages[1:]:
        page_no = int(getattr(page, "page_no", 0) or 0)
        page_data = _page_data(page)
        role = _page_role(page)
        current_role_index = _ROLE_ORDER.get(role, previous_role_index)
        if role and previous_role_index >= 0:
            if current_role_index < previous_role_index:
                issues.append(
                    _issue(
                        code="continuity.role_mismatch",
                        severity="error",
                        page_no=page_no,
                        message="page role breaks expected story continuity order",
                        details={"previous_role_index": previous_role_index, "current_role": role},
                    )
                )
            elif (
                role == "review"
                and previous_role_index < _ROLE_ORDER["result"]
                and not (
                    (getattr(plan, "style_bible", {}) or {}).get("template_id") == "story_narrative_v1"
                    and not has_result_role
                )
                and not (getattr(plan, "style_bible", {}) or {}).get("template_id") == "simple_theme_v1"
            ):
                issues.append(
                    _issue(
                        code="continuity.role_mismatch",
                        severity="error",
                        page_no=page_no,
                        message="review page appears before the story reaches its result beat",
                        details={"previous_role_index": previous_role_index, "current_role": role},
                    )
                )
        previous_role_index = current_role_index

        constraints = _normalized_list(page_data.get("continuity_constraints"))
        if not constraints and not warned_constraints:
            issues.append(
                _issue(
                    code="continuity.missing_continuity_constraints",
                    severity="warning",
                    page_no=page_no,
                    message="page is missing continuity_constraints metadata",
                    details={"continuity_constraints": []},
                )
            )
            warned_constraints = True
        elif baseline_constraints and constraints and not (set(baseline_constraints) & set(constraints)):
            issues.append(
                _issue(
                    code="continuity.constraint_mismatch",
                    severity="error",
                    page_no=page_no,
                    message="page continuity_constraints drift away from the plan anchor set",
                    details={
                        "expected_constraints": baseline_constraints,
                        "actual_constraints": constraints,
                    },
                )
            )

        previous_state = str(page_data.get("previous_state") or "").strip().lower()
        if not previous_state and not warned_previous_state:
            issues.append(
                _issue(
                    code="continuity.missing_previous_state",
                    severity="warning",
                    page_no=page_no,
                    message="page is missing previous_state continuity metadata",
                    details={"previous_state": ""},
                )
            )
            warned_previous_state = True
        elif previous_next_state and previous_state and previous_state != previous_next_state:
            issues.append(
                _issue(
                    code="continuity.previous_state_mismatch",
                    severity="error",
                    page_no=page_no,
                    message="page previous_state does not continue from the prior page next_state",
                    details={
                        "expected_previous_state": previous_next_state,
                        "actual_previous_state": previous_state,
                    },
                )
            )

        next_state = str(page_data.get("next_state") or "").strip().lower()
        if not next_state and not warned_next_state:
            issues.append(
                _issue(
                    code="continuity.missing_next_state",
                    severity="warning",
                    page_no=page_no,
                    message="page is missing next_state continuity metadata",
                    details={"next_state": ""},
                )
            )
            warned_next_state = True
        previous_next_state = next_state

        matched_characters = _matched_character_anchors(plan, page)
        if baseline_characters and not matched_characters:
            issues.append(
                _issue(
                    code="continuity.character_appearance_mismatch",
                    severity="error",
                    page_no=page_no,
                    message="page prompt no longer preserves the character appearance anchors from character_bible",
                    details={
                        "expected_characters": baseline_characters,
                        "actual_prompt": _prompt_text(page),
                    },
                )
            )

    return issues


def validate_picturebook_continuity(plan: Any) -> list[PicturebookIssue]:
    return validate_continuity(plan)


__all__ = [
    "PicturebookIssue",
    "Severity",
    "has_blocking_issues",
    "validate_continuity",
    "validate_picturebook_continuity",
]
