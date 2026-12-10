"""Read models for the source-first fairy-tale workbench."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from math import ceil
from typing import Any

from taletoon.db.models import PicturebookDeliveryVariant, PicturebookProject, WorkbenchTask

SOURCE_FILTERS = {"all", "unmade", "in_progress", "needs_attention", "completed", "has_completed"}
PAGE_SIZES = {20, 50, 100}
PROJECT_TASK_TYPES = {"picturebook_production_job", "picturebook_episode_pipeline", "fairy_tale_comic_episode_pipeline"}


def _dt(value: Any) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _latest(*values: Any) -> datetime | None:
    dates = [date for value in values if (date := _dt(value)) is not None]
    return max(dates) if dates else None


def _task_project_id(task: WorkbenchTask) -> str:
    return str((task.input_payload or {}).get("project_id") or "")


def _task_scope(task: WorkbenchTask) -> tuple[str, str, str]:
    payload = task.input_payload or {}
    variant = str(payload.get("delivery_variant_id") or payload.get("variant_id") or "")
    episode = str(payload.get("episode_id") or payload.get("episode_no") or "")
    stage = str(payload.get("production_stage") or task.task_type or "")
    return variant, episode, stage


def _latest_tasks(tasks: Iterable[WorkbenchTask]) -> list[WorkbenchTask]:
    by_scope: dict[tuple[str, str, str], WorkbenchTask] = {}
    for task in tasks:
        current = by_scope.get(_task_scope(task))
        current_time = _latest(task.updated_at, task.finished_at, task.submitted_at) or datetime.min.replace(tzinfo=UTC)
        previous_time = (
            _latest(current.updated_at, current.finished_at, current.submitted_at) if current is not None else None
        ) or datetime.min.replace(tzinfo=UTC)
        if current is None or (current_time, task.id or 0) > (previous_time, current.id or 0):
            by_scope[_task_scope(task)] = task
    return list(by_scope.values())


def _task_is_pending(task: WorkbenchTask) -> bool:
    status = str(task.status or "").lower()
    return status in {"failed", "paused", "interrupted", "blocked"} and status != "cancelled"


def _task_is_running(task: WorkbenchTask) -> bool:
    return str(task.status or "").lower() in {"queued", "running", "started", "retrying", "resuming"}


def _project_summary(
    project: PicturebookProject,
    tasks: Iterable[WorkbenchTask],
    variants: Iterable[PicturebookDeliveryVariant],
) -> dict[str, Any]:
    project_tasks = [
        task for task in tasks if _task_project_id(task) == project.project_id and task.task_type in PROJECT_TASK_TYPES
    ]
    current_tasks = _latest_tasks(project_tasks)
    project_variants = [variant for variant in variants if variant.project_id == project.project_id]
    pending = str(project.status or "").lower() == "failed" or any(_task_is_pending(task) for task in current_tasks)
    running = any(_task_is_running(task) for task in current_tasks)
    completed = (
        str(project.status or "").lower() == "video_ready"
        or any(str(task.status or "").lower() == "succeeded" for task in current_tasks)
        or any(_variant_has_completed_output(variant) for variant in project_variants)
    )
    if pending:
        state = "needs_attention"
    elif running:
        state = "in_progress"
    elif completed:
        state = "completed"
    else:
        state = "unmade"
    latest_task = max(
        current_tasks,
        key=lambda task: (
            _latest(task.updated_at, task.finished_at, task.submitted_at) or datetime.min.replace(tzinfo=UTC)
        ),
        default=None,
    )
    recent = _latest(project.updated_at, latest_task.updated_at if latest_task else None)
    return {
        "project_id": project.project_id,
        "title": project.title,
        "status": state,
        "raw_status": project.status,
        "archived": str(project.status or "").lower() == "archived",
        "pending": pending,
        "running": running,
        "completed": completed,
        "recent_activity": recent.isoformat() if recent else None,
        "updated_at": project.updated_at.isoformat() if project.updated_at else None,
        "task_id": latest_task.task_id if latest_task else None,
        "task_status": latest_task.status if latest_task else None,
        "english_progress": _language_progress(project_variants, "en"),
        "chinese_progress": _language_progress(project_variants, "zh"),
    }


def _variant_has_completed_output(variant: PicturebookDeliveryVariant) -> bool:
    if str(variant.status or "").lower() in {"ready", "succeeded", "completed"}:
        return True
    manifest = variant.output_manifest_json or {}
    for episode in (manifest.get("episodes") or {}).values() if isinstance(manifest, dict) else []:
        nodes = (episode or {}).get("nodes") or {}
        quality_nodes = [node for node in nodes.values() if str((node or {}).get("node_type") or "") == "quality_check"]
        if quality_nodes and any(
            str((node or {}).get("status") or "").lower() in {"succeeded", "ready", "completed"}
            for node in quality_nodes
        ):
            return True
    return False


def _language_progress(variants: list[PicturebookDeliveryVariant], language: str) -> dict[str, Any]:
    variant = next((item for item in variants if item.language == language), None)
    if variant is None:
        return {"status": "not_started", "label": "未开始", "current": 0, "total": 0}
    manifest = variant.output_manifest_json or {}
    progress = manifest.get("progress") if isinstance(manifest, dict) else None
    status = _derived_language_status(variant)
    labels = {
        "not_started": "未开始",
        "draft": "草稿",
        "queued": "排队中",
        "in_progress": "制作中",
        "needs_attention": "待处理",
        "paused": "已暂停",
        "completed": "已完成",
    }
    if isinstance(progress, dict):
        return {
            "status": status,
            "label": labels[status],
            "current": int(progress.get("current") or 0),
            "total": int(progress.get("total") or 0),
        }
    return {"status": status, "label": labels[status], "current": 0, "total": 0}


def _derived_language_status(variant: PicturebookDeliveryVariant) -> str:
    raw_status = str(variant.status or "").lower()
    manifest = variant.output_manifest_json or {}
    statuses = (
        {
            str((node or {}).get("status") or "").lower()
            for episode in (manifest.get("episodes") or {}).values()
            for node in ((episode or {}).get("nodes") or {}).values()
        }
        if isinstance(manifest, dict)
        else set()
    )
    quality_succeeded = (
        any(
            str((node or {}).get("node_type") or "") == "quality_check"
            and str((node or {}).get("status") or "").lower() in {"succeeded", "ready", "completed"}
            for episode in (manifest.get("episodes") or {}).values()
            for node in ((episode or {}).get("nodes") or {}).values()
        )
        if isinstance(manifest, dict)
        else False
    )
    if quality_succeeded or raw_status in {"ready", "succeeded", "completed"}:
        return "completed"
    if statuses & {"failed", "retryable_failed", "blocked"} or raw_status in {"failed", "retryable_failed", "blocked"}:
        return "needs_attention"
    if statuses & {"running", "queued"} or raw_status in {"running", "queued", "processing"}:
        return "in_progress"
    if raw_status in {"draft", "not_started", "pending"}:
        return "draft" if raw_status == "draft" else "not_started"
    return "not_started"


def source_status_matches(source: dict[str, Any], status: str) -> bool:
    if status not in SOURCE_FILTERS:
        raise ValueError(f"unsupported source status: {status}")
    if status == "all":
        return True
    if status == "has_completed":
        return bool(source["completed_project_count"])
    return source["status"] == status


def paginate_sources(sources: list[dict[str, Any]], *, page: int, page_size: int) -> dict[str, Any]:
    if page < 1:
        raise ValueError("page must be at least 1")
    if page_size not in PAGE_SIZES:
        raise ValueError("page_size must be one of 20, 50, 100")
    total = len(sources)
    page_count = ceil(total / page_size) if total else 0
    offset = (page - 1) * page_size
    return {
        "items": sources[offset : offset + page_size],
        "page": page,
        "page_size": page_size,
        "total": total,
        "page_count": page_count,
        "has_previous": page > 1 and page_count > 0,
        "has_next": page_count > page,
    }


def build_source_summary(
    source: dict[str, Any],
    projects: Iterable[PicturebookProject],
    tasks: Iterable[WorkbenchTask],
    variants: Iterable[PicturebookDeliveryVariant],
) -> dict[str, Any]:
    project_summaries = [_project_summary(project, tasks, variants) for project in projects]
    pending = [item for item in project_summaries if item["pending"]]
    running = [item for item in project_summaries if item["running"] and not item["pending"]]
    completed = [item for item in project_summaries if item["completed"]]
    if pending:
        state = "needs_attention"
    elif running:
        state = "in_progress"
    elif completed:
        state = "completed"
    else:
        state = "unmade"
    recent = max((item["recent_activity"] for item in project_summaries if item["recent_activity"]), default=None)
    result = dict(source)
    state_rank = {"needs_attention": 0, "in_progress": 1, "completed": 2, "unmade": 3}
    project_summaries.sort(
        key=lambda item: (
            state_rank.get(item["status"], 99),
            -(
                datetime.fromisoformat(item["recent_activity"]).timestamp()
                if item["recent_activity"]
                else float("-inf")
            ),
            item["project_id"],
        )
    )
    result.update(
        {
            "status": state,
            "project_count": len(project_summaries),
            "pending_project_count": len(pending),
            "running_project_count": len(running),
            "completed_project_count": len(completed),
            "recent_activity": recent,
            "projects": project_summaries,
        }
    )
    return result


def summarize_project(
    project: PicturebookProject,
    tasks: Iterable[WorkbenchTask],
    variants: Iterable[PicturebookDeliveryVariant],
) -> dict[str, Any]:
    """Return the same project row used by source summaries and project expansion."""
    return _project_summary(project, tasks, variants)


def list_workbench_sources(
    sources: Iterable[dict[str, Any]],
    *,
    query: str = "",
    status: str = "all",
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    if status not in SOURCE_FILTERS:
        raise ValueError(f"unsupported source status: {status}")
    needle = query.casefold().strip()
    filtered = [
        source
        for source in sources
        if (
            not needle
            or needle
            in " ".join(
                [str(source.get("title_zh", "")), str(source.get("title_en", "")), *source.get("aliases", [])]
            ).casefold()
        )
        and source_status_matches(source, status)
    ]
    state_rank = {"needs_attention": 0, "in_progress": 1, "completed": 2, "unmade": 3}
    filtered.sort(
        key=lambda source: (
            state_rank.get(source.get("status"), 99),
            -(
                datetime.fromisoformat(source["recent_activity"]).timestamp()
                if source.get("recent_activity")
                else float("-inf")
            ),
            source.get("source_id") or "",
        )
    )
    return paginate_sources(filtered, page=page, page_size=page_size)


__all__ = [
    "PAGE_SIZES",
    "SOURCE_FILTERS",
    "build_source_summary",
    "list_workbench_sources",
    "paginate_sources",
    "summarize_project",
    "source_status_matches",
]
