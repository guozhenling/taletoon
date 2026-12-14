"""Task center rows: every task type in one shape, grouped by what needs you.

Productions reuse ``build_production_view`` (without its heavy parts), so the
task center and the production page can never disagree. Other task types get
the same fields from their status and error, explained by ``issue_catalog``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from taletoon.api.ui.labels import STAGE_LABELS, TASK_TYPE_LABELS
from taletoon.db.models import StoryLibraryItem, WorkbenchTask
from taletoon.picturebook.production_view import PRODUCTION_TASK_TYPE, _iso, build_production_view, task_elapsed_seconds
from taletoon.workbench.issue_catalog import explain_failure

_RUNNING = {"queued", "running", "accepted", "submitting"}


def _en(text: str) -> str:
    from taletoon.api.ui.i18n import translate

    return (translate(text) or text).strip() if text else ""


def _story_title(session, task: WorkbenchTask) -> tuple[str, str]:
    payload = dict(task.input_payload or {})
    story_id = payload.get("story_id") or payload.get("source_id")
    if story_id:
        item = session.query(StoryLibraryItem).filter_by(story_id=str(story_id)).one_or_none()
        if item is not None:
            return item.title_zh, item.title_en or ""
    if payload.get("chapter_key"):
        from taletoon.story_library.odyssey_catalog import get_odyssey_chapter, is_odyssey_chapter_key

        key = str(payload["chapter_key"])
        if is_odyssey_chapter_key(key):
            try:
                chapter = get_odyssey_chapter(key)
                return (
                    f"奥德赛 · 第 {chapter.chapter_no} 章 {chapter.title_zh}",
                    f"The Odyssey · Chapter {chapter.chapter_no}: {chapter.title_en}",
                )
            except ValueError:
                pass
    summary = dict(task.input_summary or {})
    for key in ("title", "story_title", "source_title", "chapter_title"):
        if summary.get(key):
            return str(summary[key]), ""
    label = TASK_TYPE_LABELS.get(task.task_type, task.task_type)
    return label, _en(label)


def _link(task: WorkbenchTask) -> str:
    payload = dict(task.input_payload or {})
    if task.task_type == "story_library_review" and payload.get("story_id"):
        return f"/story-library/view?story={payload['story_id']}"
    if task.task_type == "fairy_tale_automatic_production":
        return f"/picturebooks/fairy-tale-comic/view?series=odyssey&task={task.task_id}"
    return f"/tasks/view?task={task.task_id}"


# Issues that are a choice for a person, not a fault: they go to the "needs your decision" inbox.
DECISIONS = {
    "script_review": ("确认剧本", "Confirm the script"),
    "character_review_rejected": ("决定一页审核未通过的漫画", "Decide on a rejected page"),
}


def summarize_task(session, task: WorkbenchTask, *, now: datetime | None = None) -> dict[str, Any]:
    if task.task_type == PRODUCTION_TASK_TYPE:
        view = build_production_view(session, task.task_id, now=now, detail=False)
        decision = DECISIONS.get(str((view["issue"] or {}).get("code") or ""))
        return {
            "decision": {"label": decision[0], "label_en": decision[1]} if decision else None,
            "task_id": view["task_id"],
            "kind": "production",
            "kind_label": view["kind_label"],
            "kind_label_en": view["kind_label_en"],
            "title": view["story"]["title_zh"],
            "title_en": view["story"]["title_en"],
            "state": view["state"],
            "headline": view["headline"]["title"],
            "headline_en": view["headline"]["title_en"],
            "progress": view["progress"],
            "stages": [{"status": row["status"], "label": row["label"]} for row in view["stages"]],
            "issue": view["issue"],
            "times": view["times"],
            "actions": view["actions"],
            "url": view["url"],
        }
    issue = None
    if task.status == "failed" or (task.status == "paused" and task.error_message):
        issue = explain_failure(task.error_message, task_type=task.task_type).to_dict()
        issue["technical"] = {"task_id": task.task_id, "error": task.error_message, "code": task.error_code}
    state = (
        "done"
        if task.status == "succeeded"
        else "cancelled"
        if task.status == "cancelled"
        else "running"
        if task.status in _RUNNING
        else "attention"
        if issue is not None
        else "paused"
    )
    headline = (
        STAGE_LABELS.get(task.stage, task.stage)
        if state == "running"
        else (issue or {}).get("title") or task.progress_message or ""
    )
    title, title_en = _story_title(session, task)
    kind_label = TASK_TYPE_LABELS.get(task.task_type, task.task_type)
    return {
        "decision": None,
        "task_id": task.task_id,
        "kind": task.task_type,
        "kind_label": kind_label,
        "kind_label_en": _en(kind_label),
        "title": title,
        "title_en": title_en,
        "state": state,
        "headline": headline,
        "headline_en": _en(headline),
        "progress": 100 if state == "done" else None,
        "stages": [],
        "issue": issue,
        "times": {
            "submitted_at": _iso(task.submitted_at),
            "started_at": _iso(task.started_at),
            "updated_at": _iso(task.updated_at),
            "finished_at": _iso(task.finished_at),
            "elapsed_seconds": task_elapsed_seconds(task, now, session=session),
        },
        "actions": {
            "pause": False,
            "continue": False,
            "cancel": False,
            "retry": bool(issue and _retry_url(task)),
        },
        "retry_url": _retry_url(task) if issue else None,
        "url": _link(task),
    }


def _retry_url(task: WorkbenchTask) -> str | None:
    story_id = (task.input_payload or {}).get("story_id")
    if task.task_type == "story_library_review" and story_id:
        return f"/story-library/items/{story_id}/review"
    return None


def _subject(task: WorkbenchTask) -> tuple[str, str] | None:
    payload = dict(task.input_payload or {})
    key = payload.get("story_id") or payload.get("source_id") or payload.get("chapter_key") or payload.get("project_id")
    return (task.task_type, str(key)) if key else None


def list_task_summaries(session, *, limit: int = 60, now: datetime | None = None) -> dict[str, Any]:
    tasks = session.query(WorkbenchTask).order_by(WorkbenchTask.submitted_at.desc()).limit(limit).all()
    rows, seen = [], set()
    for task in tasks:  # newest first: a later run of the same thing supersedes an older failure
        row = summarize_task(session, task, now=now)
        subject = _subject(task)
        if subject in seen and row["state"] in {"attention", "paused"}:
            row = {**row, "state": "superseded", "actions": {key: False for key in row["actions"]}}
        if subject is not None:
            seen.add(subject)
        rows.append(row)
    groups = {
        "decisions": [row for row in rows if row["state"] == "attention" and row.get("decision")],
        "attention": [row for row in rows if row["state"] in {"attention", "paused"} and not row.get("decision")],
        "running": [row for row in rows if row["state"] == "running"],
        "history": [row for row in rows if row["state"] in {"done", "cancelled", "superseded"}],
    }
    return {**groups, "counts": {key: len(value) for key, value in groups.items()}}


__all__ = ["list_task_summaries", "summarize_task"]
