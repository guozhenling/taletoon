from __future__ import annotations

from typing import Any

from taletoon.picturebook.repositories import get_picturebook_project


class PicturebookQualityGateError(RuntimeError):
    """Raised when blocking picturebook quality issues must stop a task."""

    def __init__(
        self,
        *,
        project_id: str,
        generation_mode: str,
        stage: str,
        issues: list[dict[str, Any]],
    ) -> None:
        self.project_id = project_id
        self.generation_mode = generation_mode
        self.stage = stage
        self.issues = issues
        first = issues[0] if issues else {}
        self.page_no = first.get("page_no")
        self.error_code = "picturebook_quality_blocked"
        issue_code = first.get("code") or self.error_code
        if self.page_no:
            message = f"绘本质量检查未通过：第 {self.page_no} 页存在阻断问题（{issue_code}），请修正后重试。"
        else:
            message = f"绘本质量检查未通过：存在阻断问题（{issue_code}），请修正后重试。"
        super().__init__(message)


def get_picturebook_generation_mode(session, project_id: str) -> str:
    project = get_picturebook_project(session, project_id)
    if project is None:
        return "legacy"
    return getattr(project, "generation_mode", None) or "legacy"


def build_picturebook_event_details(
    *,
    project_id: str,
    generation_mode: str,
    page_no: int | None = None,
    attempt: int | None = None,
    error_code: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    details = {
        "project_id": project_id,
        "generation_mode": generation_mode or "legacy",
        "page_no": page_no,
        "attempt": attempt,
        "error_code": error_code,
    }
    if extra:
        details.update(extra)
    return details


def merge_picturebook_event_details(
    base_details: dict[str, Any] | None,
    details: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if not base_details and not details:
        return None
    payload = dict(base_details or {})
    if details:
        payload.update(details)
    for key in ("project_id", "generation_mode", "page_no", "attempt", "error_code"):
        payload.setdefault(key, None)
    return payload


__all__ = [
    "PicturebookQualityGateError",
    "build_picturebook_event_details",
    "get_picturebook_generation_mode",
    "merge_picturebook_event_details",
]
