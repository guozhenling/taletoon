"""Serializers for workbench task observation models.

Turns ORM rows into the flat JSON shapes the workbench API and homepage
template consume. Staleness is derived on read: a ``running`` task whose
``updated_at`` is older than ``STALE_AFTER_SECONDS`` is reported as ``stale``.
"""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.orm import object_session

from taletoon.db.models import PicturebookDeliveryVariant, WorkbenchTask, WorkbenchTaskEvent
from taletoon.db.workbench_repositories import (
    STALE_AFTER_SECONDS,
    resolve_workbench_task_hierarchy,
    sanitize_workbench_event_details,
    summarize_workbench_child_progress,
    summarize_workbench_task_node,
    summarize_workbench_task_nodes,
)
from taletoon.picturebook.fairy_tale_automation import serialize_automation_contract


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.isoformat()


def _effective_status(task: WorkbenchTask) -> str:
    """Report ``stale`` for a running task that has not updated recently."""
    if task.status == "running" and task.updated_at is not None:
        updated = task.updated_at
        if updated.tzinfo is None:
            updated = updated.replace(tzinfo=UTC)
        age = (datetime.now(UTC) - updated).total_seconds()
        if age > STALE_AFTER_SECONDS:
            return "stale"
    return task.status


def _task_sources(task: WorkbenchTask) -> tuple[dict[str, Any], ...]:
    return (
        dict(task.input_payload or {}),
        dict(task.input_summary or {}),
        dict(task.result_payload or {}),
        dict(task.error_payload or {}),
    )


def _first_value(sources: tuple[dict[str, Any], ...], *keys: str) -> Any | None:
    for source in sources:
        for key in keys:
            if key in source and source[key] not in (None, ""):
                return source[key]
    return None


def _fallback_task_hierarchy(task: WorkbenchTask) -> dict[str, Any]:
    sources = _task_sources(task)
    return {
        "parent_task_id": _first_value(sources, "parent_task_id"),
        "delivery_variant_id": _first_value(sources, "delivery_variant_id", "variant_id"),
        "node_key": _first_value(sources, "node_key"),
        "node_type": _first_value(sources, "node_type"),
    }


def _detail_value(details: dict[str, Any], *keys: str) -> Any | None:
    for key in keys:
        if key in details:
            return details[key]
    return None


def _resolve_serializer_session(task: WorkbenchTask, session=None):
    if session is not None:
        return session
    return object_session(task)


def serialize_workbench_task_brief(task: WorkbenchTask) -> dict:
    """A light row for task lists: no events, nodes or hierarchy lookups."""
    return {
        "task_id": task.task_id,
        "task_type": task.task_type,
        "status": _effective_status(task),
        "stage": task.stage,
        "progress_message": _safe_text(task.progress_message),
        "error_message": _safe_text(task.error_message),
        "submitted_at": _iso(task.submitted_at),
        "started_at": _iso(task.started_at),
        "finished_at": _iso(task.finished_at),
        "updated_at": _iso(task.updated_at),
    }


def serialize_workbench_task(task: WorkbenchTask, *, session=None) -> dict:
    status = _effective_status(task)
    resolved_session = _resolve_serializer_session(task, session)
    hierarchy = (
        resolve_workbench_task_hierarchy(resolved_session, task)
        if resolved_session is not None
        else _fallback_task_hierarchy(task)
    )
    node_progress = summarize_workbench_task_node(resolved_session, task) if resolved_session is not None else None
    child_progress = (
        summarize_workbench_child_progress(resolved_session, task) if resolved_session is not None else None
    )
    automation = serialize_automation_contract(task.input_payload, task.result_payload)
    nodes = summarize_workbench_task_nodes(resolved_session, task) if resolved_session is not None else []
    counts = _unified_counts(child_progress, nodes)
    retries = _retry_summary(task)
    current_chapter = _current_chapter(task, automation)
    artifact_summary = _artifact_summaries(task.artifacts)
    result_summary = _result_summary(task)
    return {
        "task_id": task.task_id,
        "task_type": task.task_type,
        "status": status,
        "persisted_status": task.status,
        "stage": task.stage,
        "input_summary": sanitize_workbench_event_details(task.input_summary) or {},
        "progress_message": _safe_text(task.progress_message),
        "result_summary": sanitize_workbench_event_details(result_summary) if result_summary is not None else None,
        "error_code": task.error_code,
        "error_message": _safe_text(task.error_message),
        "error_payload": sanitize_workbench_event_details(task.error_payload) or {},
        "artifacts": sanitize_workbench_event_details(task.artifacts) or {},
        "warnings": sanitize_workbench_event_details({"warnings": task.warnings or []}).get("warnings", []),
        "submitted_at": _iso(task.submitted_at),
        "started_at": _iso(task.started_at),
        "cancel_requested_at": _iso(task.cancel_requested_at),
        "finished_at": _iso(task.finished_at),
        "updated_at": _iso(task.updated_at),
        "parent_task_id": hierarchy["parent_task_id"],
        "delivery_variant_id": hierarchy["delivery_variant_id"],
        "node_key": hierarchy["node_key"],
        "node_type": hierarchy["node_type"],
        "node_progress": node_progress,
        "child_progress": child_progress,
        "output_summary": _autonomous_output_summary(resolved_session, task, child_progress),
        "automation": automation,
        "nodes": nodes,
        "node_summary": nodes,
        "current_chapter": current_chapter,
        "current_stage": task.stage or "validating",
        "counts": counts,
        "retry_count": retries["count"],
        "retries": retries,
        "next_action": _next_action(status, task, automation, counts),
        "artifact_summary": artifact_summary,
    }


def _safe_text(value: Any) -> str | None:
    if value is None:
        return None
    sanitized = sanitize_workbench_event_details({"message": str(value)}) or {}
    return sanitized.get("message")


def _current_chapter(task: WorkbenchTask, automation: dict[str, Any] | None) -> str:
    result_payload = dict(task.result_payload or {})
    automation_result = result_payload.get("automation_result")
    if isinstance(automation_result, dict):
        cursor = automation_result.get("chapter_cursor")
        if cursor not in (None, "", "current"):
            return str(cursor)
    if isinstance(automation, dict):
        cursor = automation.get("chapter_cursor")
        if cursor not in (None, "", "current"):
            return str(cursor)
    sources = _task_sources(task)
    chapter = _first_value(sources, "current_chapter", "chapter_key")
    if chapter is not None:
        return str(chapter)
    chapter_keys = _first_value(sources, "chapter_keys")
    if isinstance(chapter_keys, (list, tuple)) and chapter_keys:
        return str(chapter_keys[0])
    return "current"


def _unified_counts(
    child_progress: dict[str, Any] | None,
    nodes: list[dict[str, Any]],
) -> dict[str, int]:
    source = dict((child_progress or {}).get("counts") or {})
    if not source and nodes:
        source = {status: 0 for status in ("pending", "running", "succeeded", "blocked", "cancelled")}
        source["retryable_failed"] = 0
        source["total"] = len(nodes)
        for node in nodes:
            source[node["status"]] = source.get(node["status"], 0) + 1
    return {
        "total": int(source.get("total") or 0),
        "pending": int(source.get("pending") or 0),
        "running": int(source.get("running") or 0),
        "succeeded": int(source.get("succeeded") or 0),
        "failed": int(source.get("retryable_failed") or 0) + int(source.get("blocked") or 0),
        "skipped": int(source.get("skipped") or 0),
        "blocked": int(source.get("blocked") or 0),
        "cancelled": int(source.get("cancelled") or 0),
    }


def _retry_summary(task: WorkbenchTask) -> dict[str, Any]:
    payload = dict(task.result_payload or {})
    history = payload.get("retry_history")
    if not isinstance(history, list):
        history = []
    safe_history = [
        sanitize_workbench_event_details(item) if isinstance(item, dict) else {"value": _safe_text(item)}
        for item in history
    ]
    safe_history = [item or {} for item in safe_history]
    return {"count": len(safe_history), "history": safe_history}


def _next_action(
    status: str,
    task: WorkbenchTask,
    automation: dict[str, Any] | None,
    counts: dict[str, int],
) -> str:
    result = dict(task.result_payload or {}).get("automation_result") or {}
    targets = result.get("recovery_targets") if isinstance(result, dict) else None
    if not targets and isinstance(automation, dict):
        targets = automation.get("recovery_targets")
    if targets or counts.get("failed", 0):
        return "重试返回的失败节点"
    if status in {"queued", "running", "stale"}:
        return "等待后台任务执行"
    if status == "paused":
        return "继续自动生产"
    if status == "succeeded":
        return "查看已生成产物"
    if status == "cancelled":
        return "重新提交任务"
    return "检查失败原因后继续"


def _artifact_summaries(value: Any) -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()

    def visit(item: Any) -> None:
        if isinstance(item, dict):
            path = item.get("path")
            if isinstance(path, str) and path:
                summary: dict[str, Any] = {"path": path}
                for key in ("size", "size_bytes", "mtime"):
                    if item.get(key) is not None:
                        summary["size" if key == "size_bytes" else key] = item[key]
                metadata = item.get("metadata_summary", item.get("metadata"))
                if isinstance(metadata, dict):
                    summary["metadata"] = sanitize_workbench_event_details(metadata) or {}
                path_obj = Path(path)
                if path_obj.is_file():
                    stat = path_obj.stat()
                    summary.setdefault("size", stat.st_size)
                    summary.setdefault("mtime", datetime.fromtimestamp(stat.st_mtime, UTC).isoformat())
                identity = (summary.get("path"), summary.get("size"), summary.get("mtime"))
                if identity not in seen:
                    seen.add(identity)
                    summaries.append(summary)
            for child in item.values():
                if isinstance(child, (dict, list, tuple)):
                    visit(child)
        elif isinstance(item, (list, tuple)):
            for child in item:
                visit(child)

    visit(value)
    return summaries


def _autonomous_output_summary(
    session,
    task: WorkbenchTask,
    child_progress: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Expose autonomous delivery outputs without leaking frozen provider settings."""
    payload = dict(task.input_payload or {})
    if session is None or not payload.get("autonomous"):
        return None

    variant_ids = payload.get("delivery_variant_ids")
    if not isinstance(variant_ids, dict):
        return None

    deliveries = []
    for language in ("en", "zh"):
        variant_id = variant_ids.get(language)
        if not isinstance(variant_id, str) or not variant_id:
            continue
        variant = session.query(PicturebookDeliveryVariant).filter_by(delivery_variant_id=variant_id).one_or_none()
        if variant is None:
            continue
        video_paths, subtitle_paths = _delivery_output_paths(variant.output_manifest_json)
        deliveries.append(
            {
                "delivery_variant_id": variant.delivery_variant_id,
                "language": variant.language,
                "video_paths": video_paths,
                "subtitle_paths": subtitle_paths,
            }
        )

    counts = (child_progress or {}).get("counts") or {}
    retryable_node_ids = (child_progress or {}).get("retryable_node_ids") or []
    return {
        "deliveries": deliveries,
        "nodes": {
            "generated": int(counts.get("succeeded") or 0),
            # The persisted DAG has no skipped state. Keep the explicit zero so
            # clients need not infer it from absent values.
            "skipped": 0,
            "failed": int(counts.get("retryable_failed") or 0) + int(counts.get("blocked") or 0),
            "retryable": len(retryable_node_ids),
        },
    }


def _delivery_output_paths(manifest: Any) -> tuple[list[str], list[str]]:
    if not isinstance(manifest, dict):
        return [], []
    episodes = manifest.get("episodes")
    if not isinstance(episodes, dict):
        return [], []

    videos: list[str] = []
    subtitles: list[str] = []
    for episode in episodes.values():
        if not isinstance(episode, dict):
            continue
        nodes = episode.get("nodes")
        if not isinstance(nodes, dict):
            continue
        for node in nodes.values():
            output_paths = node.get("output_paths") if isinstance(node, dict) else None
            if not isinstance(output_paths, dict):
                continue
            video = output_paths.get("video")
            subtitle = output_paths.get("subtitle")
            if isinstance(video, str) and video and video not in videos:
                videos.append(video)
            if isinstance(subtitle, str) and subtitle and subtitle not in subtitles:
                subtitles.append(subtitle)
    return videos, subtitles


def _result_summary(task: WorkbenchTask) -> dict | None:
    if not task.result_payload:
        return None
    payload = task.result_payload
    persisted = payload.get("persisted") or {}
    # Multimodal analysis has no persisted/report_artifact — surface its counts.
    if task.task_type == "multimodal_analysis":
        return {
            "created": payload.get("created"),
            "failed": payload.get("failed"),
            "skipped": payload.get("skipped"),
            "total": payload.get("total"),
        }
    if task.task_type == "cover_paradigm_analysis":
        return {
            "analyzed": payload.get("analyzed"),
            "failed": payload.get("failed"),
            "skipped": payload.get("skipped"),
            "account_paradigms": payload.get("account_paradigms"),
            "vertical_paradigms": payload.get("vertical_paradigms"),
        }
    if task.task_type == "fairy_tale_character_designs":
        return {
            "generated": payload.get("generated"),
            "skipped": payload.get("skipped"),
            "failed_sheets": payload.get("failed_sheets"),
            "visual_version_id": payload.get("visual_version_id"),
        }
    if task.task_type == "fairy_tale_episode_plan":
        return {
            "episode_count": payload.get("episode_count"),
            "frame_count": payload.get("frame_count"),
            "adaptation_id": payload.get("adaptation_id"),
        }
    return {
        "jobs_started": payload.get("jobs_started"),
        "signals_generated": payload.get("signals_generated"),
        "persisted": persisted,
        "report_artifact": payload.get("report_artifact"),
    }


def serialize_workbench_task_event(event: WorkbenchTaskEvent) -> dict:
    details = sanitize_workbench_event_details(event.details) or {}
    # Keep event consumers safe when older stages omit optional progress keys.
    # These additive nulls preserve the existing event payload while allowing
    # clients to scan heterogeneous task events without key errors.
    details.setdefault("page_no", None)
    details.setdefault("attempt", None)
    details.setdefault("error_code", None)
    details.setdefault("event_type", "stage_progress")
    provider_diagnostic = details.get("provider_diagnostic")
    if isinstance(provider_diagnostic, dict):
        raw_provider_diagnostic = provider_diagnostic
        provider_diagnostic = {
            "status": raw_provider_diagnostic.get("status") or ("error" if event.level == "error" else "ok"),
            "request_mode": raw_provider_diagnostic.get("request_mode"),
            "http_status": raw_provider_diagnostic.get("http_status"),
        }
        for key in ("provider", "model"):
            if raw_provider_diagnostic.get(key) is not None:
                provider_diagnostic[key] = raw_provider_diagnostic[key]
    file_summary = details.get("file_summary")
    if not isinstance(file_summary, dict) and isinstance(details.get("file"), dict):
        file_summary = details["file"]
    details.pop("provider_diagnostic", None)
    details.pop("file_summary", None)
    return {
        "event_id": event.id,
        "task_id": event.task_id,
        "timestamp": _iso(event.timestamp),
        "level": event.level,
        "stage": event.stage,
        "message": _safe_text(event.message),
        "details": details,
        "parent_task_id": _detail_value(details, "parent_task_id"),
        "delivery_variant_id": _detail_value(details, "delivery_variant_id", "variant_id"),
        "node_key": _detail_value(details, "node_key"),
        "node_type": _detail_value(details, "node_type"),
        "current": _detail_value(details, "current", "progress_current"),
        "total": _detail_value(details, "total", "progress_total"),
        "attempt": _detail_value(details, "attempt", "attempt_no"),
        "retryable": _detail_value(details, "retryable"),
        "provider_diagnostic": provider_diagnostic,
        "file_summary": file_summary,
    }
