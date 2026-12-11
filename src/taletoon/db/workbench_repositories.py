"""Persistence helpers for the workbench task observation layer.

These are separate from the existing business-data repositories in
``taletoon.db.repositories``: a workbench task is the UI-facing orchestration
and observation record for one operator-triggered action from the homepage.
It may reference existing ``job_runs`` but does not replace them.
"""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
import re
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from taletoon.db.models import PicturebookProductionNode, WorkbenchTask, WorkbenchTaskEvent

# Task is considered stale if it has been "running" without an update for this
# long. Derived on read rather than persisted (see serialize_workbench_task).
# Picturebook image calls can legitimately run up to 600s per image, so the
# workbench stale window needs to be longer than a single provider timeout.
STALE_AFTER_SECONDS = 900
DEFAULT_WORKBENCH_EVENT_LIMIT = 200
MAX_WORKBENCH_EVENT_LIMIT = 500

# Statuses that represent an in-flight task. Used by the single-active-task guard.
ACTIVE_STATUSES = ("queued", "running")

# Statuses that represent a finished task; polling stops on these.
TERMINAL_STATUSES = ("succeeded", "failed", "cancelled")
NODE_STATUSES = (
    "pending",
    "running",
    "succeeded",
    "retryable_failed",
    "blocked",
    "cancelled",
)
LEGACY_VARIANT_FALLBACK_BLOCKERS = (
    "project_id",
    "generation_mode",
    "adaptation_id",
    "episode_id",
    "episode_no",
    "production_scope",
    "visual_version_id",
    "language",
    "base_variant_id",
    "config_hash",
    "production_config_snapshot",
    "production_config_snapshot_json",
)


def _task_sources(task: WorkbenchTask) -> tuple[dict[str, Any], ...]:
    return (
        dict(task.input_payload or {}),
        dict(task.input_summary or {}),
        dict(task.result_payload or {}),
        dict(task.error_payload or {}),
    )


def _first_value(
    sources: tuple[dict[str, Any], ...],
    *keys: str,
) -> Any | None:
    for source in sources:
        for key in keys:
            if key in source and source[key] not in (None, ""):
                return source[key]
    return None


def _resolve_task(task_or_id: WorkbenchTask | str, session: Session) -> WorkbenchTask | None:
    if isinstance(task_or_id, WorkbenchTask):
        return task_or_id
    return get_workbench_task(session, task_or_id)


def _uses_legacy_variant_fallback(task: WorkbenchTask) -> bool:
    sources = _task_sources(task)
    if _first_value(sources, "delivery_variant_id", "variant_id") is None:
        return False
    if _first_value(sources, "parent_task_id", "node_key", "node_type") is not None:
        return False
    return _first_value(sources, *LEGACY_VARIANT_FALLBACK_BLOCKERS) is None


def _candidate_parent_task_ids(
    task: WorkbenchTask,
    parent_task_id: str | None,
) -> list[str]:
    ids: list[str] = []
    for candidate in (parent_task_id, task.task_id):
        if candidate and candidate not in ids:
            ids.append(candidate)
    return ids


def _find_production_node(
    session: Session,
    *,
    task: WorkbenchTask,
    parent_task_id: str | None,
    delivery_variant_id: str | None,
    node_key: str | None,
) -> PicturebookProductionNode | None:
    if not node_key:
        return None

    for lookup_task_id in _candidate_parent_task_ids(task, parent_task_id):
        node = session.execute(
            select(PicturebookProductionNode)
            .where(PicturebookProductionNode.parent_task_id == lookup_task_id)
            .where(PicturebookProductionNode.node_key == node_key)
            .order_by(PicturebookProductionNode.id.asc())
            .limit(1)
        ).scalar_one_or_none()
        if node is not None:
            return node

    if delivery_variant_id:
        node = session.execute(
            select(PicturebookProductionNode)
            .where(PicturebookProductionNode.delivery_variant_id == delivery_variant_id)
            .where(PicturebookProductionNode.node_key == node_key)
            .order_by(PicturebookProductionNode.id.asc())
            .limit(1)
        ).scalar_one_or_none()
        if node is not None:
            return node
    return None


def _list_related_production_nodes(
    session: Session,
    task: WorkbenchTask,
    parent_task_id: str | None,
    delivery_variant_id: str | None,
) -> list[PicturebookProductionNode]:
    owned_nodes: list[PicturebookProductionNode] = []
    for lookup_task_id in _candidate_parent_task_ids(task, parent_task_id):
        nodes = (
            session.execute(
                select(PicturebookProductionNode)
                .where(PicturebookProductionNode.parent_task_id == lookup_task_id)
                .order_by(PicturebookProductionNode.id.asc())
            )
            .scalars()
            .all()
        )
        if nodes:
            owned_nodes = nodes
            break

    if owned_nodes or delivery_variant_id is None:
        return owned_nodes

    if not _uses_legacy_variant_fallback(task):
        return owned_nodes

    variant_nodes = (
        session.execute(
            select(PicturebookProductionNode)
            .where(PicturebookProductionNode.delivery_variant_id == delivery_variant_id)
            .order_by(PicturebookProductionNode.id.asc())
        )
        .scalars()
        .all()
    )
    return variant_nodes


def resolve_workbench_task_hierarchy(
    session: Session,
    task_or_id: WorkbenchTask | str,
) -> dict[str, Any]:
    task = _resolve_task(task_or_id, session)
    if task is None:
        return {
            "parent_task_id": None,
            "delivery_variant_id": None,
            "node_key": None,
            "node_type": None,
        }

    sources = _task_sources(task)
    parent_task_id = _first_value(sources, "parent_task_id")
    delivery_variant_id = _first_value(sources, "delivery_variant_id", "variant_id")
    node_key = _first_value(sources, "node_key")
    node_type = _first_value(sources, "node_type")

    node = _find_production_node(
        session,
        task=task,
        parent_task_id=str(parent_task_id) if parent_task_id is not None else None,
        delivery_variant_id=str(delivery_variant_id) if delivery_variant_id is not None else None,
        node_key=str(node_key) if node_key is not None else None,
    )
    if delivery_variant_id is None and node is not None:
        delivery_variant_id = node.delivery_variant_id
    if node_key is None and node is not None:
        node_key = node.node_key
    if node_type is None and node is not None:
        node_type = node.node_type
    if parent_task_id is None and node is not None and node.parent_task_id != task.task_id:
        parent_task_id = node.parent_task_id

    return {
        "parent_task_id": str(parent_task_id) if parent_task_id is not None else None,
        "delivery_variant_id": str(delivery_variant_id) if delivery_variant_id is not None else None,
        "node_key": str(node_key) if node_key is not None else None,
        "node_type": str(node_type) if node_type is not None else None,
    }


def summarize_workbench_task_node(
    session: Session,
    task_or_id: WorkbenchTask | str,
) -> dict[str, Any] | None:
    task = _resolve_task(task_or_id, session)
    if task is None:
        return None

    identity = resolve_workbench_task_hierarchy(session, task)
    node = _find_production_node(
        session,
        task=task,
        parent_task_id=identity["parent_task_id"],
        delivery_variant_id=identity["delivery_variant_id"],
        node_key=identity["node_key"],
    )
    if node is None:
        return None

    return {
        "status": node.status,
        "current": node.progress_current,
        "total": node.progress_total,
        "attempt": node.attempt_no,
        "max_attempts": node.max_attempts,
        "retryable": bool(node.retryable),
        "blocked_reason": node.blocked_reason,
    }


def summarize_workbench_task_nodes(
    session: Session,
    task_or_id: WorkbenchTask | str,
) -> list[dict[str, Any]]:
    """Return the persisted node summaries used by the task-center read model."""
    task = _resolve_task(task_or_id, session)
    if task is None:
        return []

    identity = resolve_workbench_task_hierarchy(session, task)
    if identity["node_key"]:
        node = _find_production_node(
            session,
            task=task,
            parent_task_id=identity["parent_task_id"],
            delivery_variant_id=identity["delivery_variant_id"],
            node_key=identity["node_key"],
        )
        nodes = [node] if node is not None else []
    else:
        nodes = _list_related_production_nodes(
            session,
            task,
            identity["parent_task_id"],
            identity["delivery_variant_id"],
        )

    return [
        {
            "node_key": node.node_key,
            "node_type": node.node_type,
            "status": node.status,
            "current": node.progress_current,
            "total": node.progress_total,
            "attempt": node.attempt_no,
            "max_attempts": node.max_attempts,
            "retryable": bool(node.retryable),
            "blocked_reason": node.blocked_reason,
            "artifact_ids": list(node.artifact_ids_json or []),
            "idempotency_key": node.idempotency_key,
        }
        for node in nodes
    ]


def summarize_workbench_child_progress(
    session: Session,
    task_or_id: WorkbenchTask | str,
) -> dict[str, Any] | None:
    task = _resolve_task(task_or_id, session)
    if task is None:
        return None

    identity = resolve_workbench_task_hierarchy(session, task)
    if identity["node_key"]:
        return None

    nodes = _list_related_production_nodes(
        session,
        task,
        identity["parent_task_id"],
        identity["delivery_variant_id"],
    )
    if not nodes:
        return None

    counts = {status: 0 for status in NODE_STATUSES}
    counts["total"] = 0
    counts["units_current"] = 0
    counts["units_total"] = 0
    by_type: dict[str, dict[str, int]] = {}
    failure_node_ids: list[str] = []
    retryable_node_ids: list[str] = []

    for node in nodes:
        counts[node.status] += 1
        counts["total"] += 1
        counts["units_current"] += int(node.progress_current or 0)
        counts["units_total"] += int(node.progress_total or 0)

        type_counts = by_type.setdefault(
            node.node_type,
            {
                **{status: 0 for status in NODE_STATUSES},
                "total": 0,
                "units_current": 0,
                "units_total": 0,
            },
        )
        type_counts[node.status] += 1
        type_counts["total"] += 1
        type_counts["units_current"] += int(node.progress_current or 0)
        type_counts["units_total"] += int(node.progress_total or 0)

        if node.status in {"retryable_failed", "blocked"}:
            failure_node_ids.append(node.node_key)
        if node.retryable:
            retryable_node_ids.append(node.node_key)

    return {
        "counts": counts,
        "by_type": by_type,
        "failure_node_ids": failure_node_ids,
        "retryable_node_ids": retryable_node_ids,
    }


def create_workbench_task(
    session: Session,
    task_id: str,
    task_type: str,
    input_payload: dict[str, Any],
    input_summary: dict[str, Any],
) -> WorkbenchTask:
    if task_type == "picturebook_production_job" and isinstance(input_payload.get("automation_snapshot"), Mapping):
        from taletoon.picturebook.fairy_tale_automation import scrub_automation_task_payload

        input_payload = scrub_automation_task_payload(input_payload)

    task = WorkbenchTask(
        task_id=task_id,
        task_type=task_type,
        status="queued",
        stage="validating",
        input_payload=input_payload,
        input_summary=input_summary,
        warnings=None,
        submitted_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    session.add(task)
    session.flush()
    return task


def update_workbench_task(
    session: Session,
    task_id: str,
    *,
    status: str | None = None,
    stage: str | None = None,
    progress_message: str | None = None,
    result_payload: dict[str, Any] | None = None,
    error_payload: dict[str, Any] | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    artifacts: dict[str, Any] | None = None,
    warnings: list[Any] | None = None,
    started_at: datetime | None = None,
    cancel_requested_at: datetime | None = None,
    finished_at: datetime | None = None,
    bump_updated_at: bool = True,
) -> WorkbenchTask | None:
    task = session.execute(select(WorkbenchTask).where(WorkbenchTask.task_id == task_id)).scalar_one_or_none()
    if task is None:
        return None

    if status is not None:
        task.status = status
    if stage is not None:
        task.stage = stage
    if progress_message is not None:
        task.progress_message = progress_message
    if result_payload is not None:
        task.result_payload = result_payload
    if error_payload is not None:
        task.error_payload = error_payload
    if error_code is not None:
        task.error_code = error_code
    if error_message is not None:
        task.error_message = error_message
    if artifacts is not None:
        task.artifacts = artifacts
    if warnings is not None:
        task.warnings = warnings
    if started_at is not None:
        task.started_at = started_at
    if cancel_requested_at is not None:
        task.cancel_requested_at = cancel_requested_at
    if finished_at is not None:
        task.finished_at = finished_at
    if bump_updated_at:
        task.updated_at = datetime.now(UTC)

    session.flush()
    return task


def clear_workbench_task_error(session: Session, task_id: str) -> WorkbenchTask | None:
    """Clear persisted error state before resuming a paused/recoverable task."""
    task = get_workbench_task(session, task_id)
    if task is None:
        return None
    task.error_code = None
    task.error_message = None
    task.error_payload = None
    session.flush()
    return task


def clear_workbench_task_cancel_request(session: Session, task_id: str) -> WorkbenchTask | None:
    """Clear a prior cooperative cancellation request before resuming work."""
    task = get_workbench_task(session, task_id)
    if task is None:
        return None
    task.cancel_requested_at = None
    session.flush()
    return task


def request_workbench_task_cancel(session: Session, task_id: str) -> WorkbenchTask | None:
    """Persist a cooperative cancellation request without dropping task history."""
    task = get_workbench_task(session, task_id)
    if task is None or task.status not in ACTIVE_STATUSES:
        return task
    now = datetime.now(UTC)
    task.cancel_requested_at = now
    if task.status == "queued":
        task.status = "cancelled"
        task.finished_at = now
        task.progress_message = "任务已在执行前取消"
    task.updated_at = now
    append_workbench_task_event(session, task_id, "info", task.stage, "已请求取消任务，正在等待安全退出。")
    session.flush()
    return task


def append_workbench_task_event(
    session: Session,
    task_id: str,
    level: str,
    stage: str,
    message: str,
    details: dict[str, Any] | None = None,
) -> WorkbenchTaskEvent:
    details = sanitize_workbench_event_details(details)
    details = dict(details or {})
    details.setdefault("event_type", _event_type(level, stage, message, details))
    message = _redact_workbench_text(message)
    event = WorkbenchTaskEvent(
        task_id=task_id,
        timestamp=datetime.now(UTC),
        level=level,
        stage=stage,
        message=message,
        details=details,
    )
    session.add(event)
    session.flush()
    return event


def get_workbench_task(session: Session, task_id: str) -> WorkbenchTask | None:
    return session.execute(select(WorkbenchTask).where(WorkbenchTask.task_id == task_id)).scalar_one_or_none()


def get_latest_workbench_task(session: Session) -> WorkbenchTask | None:
    return session.execute(
        select(WorkbenchTask).order_by(desc(WorkbenchTask.submitted_at), desc(WorkbenchTask.id)).limit(1)
    ).scalar_one_or_none()


def list_recent_workbench_tasks(session: Session, limit: int = 20) -> list[WorkbenchTask]:
    return list(
        session.execute(
            select(WorkbenchTask).order_by(desc(WorkbenchTask.submitted_at), desc(WorkbenchTask.id)).limit(limit)
        ).scalars()
    )


def get_active_workbench_task(session: Session) -> WorkbenchTask | None:
    stale_cutoff = datetime.now(UTC) - timedelta(seconds=STALE_AFTER_SECONDS)
    return session.execute(
        select(WorkbenchTask)
        .where(WorkbenchTask.status.in_(ACTIVE_STATUSES))
        .where(
            (WorkbenchTask.status != "running")
            | (WorkbenchTask.updated_at.is_(None))
            | (WorkbenchTask.updated_at >= stale_cutoff)
        )
        .order_by(desc(WorkbenchTask.submitted_at), desc(WorkbenchTask.id))
        .limit(1)
    ).scalar_one_or_none()


def fail_stale_running_tasks(
    session: Session,
    *,
    exclude_task_types: tuple[str, ...] = (),
) -> int:
    """Mark abandoned running tasks as failed before accepting new work.

    This converts process/thread orphans from a confusing forever-stale state
    into a terminal task the operator can retry from.
    """
    stale_cutoff = datetime.now(UTC) - timedelta(seconds=STALE_AFTER_SECONDS)
    stmt = (
        select(WorkbenchTask)
        .where(WorkbenchTask.status == "running")
        .where(WorkbenchTask.updated_at.is_not(None))
        .where(WorkbenchTask.updated_at < stale_cutoff)
    )
    if exclude_task_types:
        stmt = stmt.where(WorkbenchTask.task_type.not_in(exclude_task_types))
    rows = session.execute(stmt).scalars().all()
    for task in rows:
        task.status = "failed"
        task.error_code = "task_stale"
        task.error_message = "任务长时间没有进度更新，已自动标记失败。请检查模型配置后重新执行。"
        task.error_payload = {
            "updated_at": task.updated_at.isoformat() if task.updated_at else None,
            "stale_after_seconds": STALE_AFTER_SECONDS,
        }
        task.finished_at = datetime.now(UTC)
        task.updated_at = datetime.now(UTC)
        append_workbench_task_event(
            session,
            task.task_id,
            level="error",
            stage=task.stage,
            message=task.error_message,
            details=task.error_payload,
        )
    session.flush()
    return len(rows)


def list_workbench_task_events(
    session: Session,
    task_id: str,
    after_event_id: int | None = None,
    limit: int | None = None,
) -> list[WorkbenchTaskEvent]:
    stmt = select(WorkbenchTaskEvent).where(WorkbenchTaskEvent.task_id == task_id).order_by(WorkbenchTaskEvent.id.asc())
    if after_event_id is not None:
        stmt = stmt.where(WorkbenchTaskEvent.id > after_event_id)
    bounded_limit = _bounded_event_limit(limit)
    stmt = stmt.limit(bounded_limit)
    return list(session.execute(stmt).scalars().all())


_SECRET_KEY_PATTERN = re.compile(
    r"(?i)(?:api[_-]?key|authorization|cookie|token|secret|password|access[_-]?key|base[_-]?url)"
)
_SECRET_TEXT_PATTERN = re.compile(r"(?i)(api[-_ ]?key|authorization|cookie|token|secret|password)\s*[=:]\s*[^,;\s]+")
_SAFE_PROVIDER_IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
_PROVIDER_DETAIL_KEYS = {"provider", "model", "provider_name", "model_name"}
_PROVIDER_ALLOWED_KEYS = {"request_mode", "http_status", "status"}
_FILE_KEYS = {"path", "size", "size_bytes", "mtime", "metadata", "metadata_summary"}
_UNSAFE_EVENT_KEYS = {
    "detail",
    "error",
    "errors",
    "error_detail",
    "error_details",
    "error_message",
    "error_payload",
    "exception",
    "exception_message",
    "exception_type",
    "raw",
    "raw_body",
    "raw_payload",
    "raw_request",
    "raw_response",
    "raw_response_body",
    "response_body",
    "response_summary",
    "traceback",
    "type",
}


def _redact_workbench_text(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    return _SECRET_TEXT_PATTERN.sub(lambda match: f"{match.group(1)}=[REDACTED]", value)


def _event_type(
    level: str,
    stage: str,
    message: str,
    details: Mapping[str, Any] | None = None,
) -> str:
    """Give heterogeneous legacy event rows a stable lifecycle classification."""
    text = str(message or "")
    details = details or {}
    if str(details.get("status") or "").lower() == "running":
        return "stage_start"
    if str(details.get("status") or "").lower() in {"succeeded", "skipped"}:
        return "partial"
    if "创建" in text or "queued" in text.lower():
        return "queued"
    if text.strip().lower() == "running" or "运行中" in text:
        return "running"
    if "开始" in text or "start" in text.lower():
        return "stage_start"
    if "暂停" in text or "pause" in text.lower():
        return "paused"
    if "恢复" in text or "继续" in text or "resume" in text.lower():
        return "resumed"
    if "部分" in text or "保留成功" in text:
        return "partial"
    if level == "error":
        return "failed"
    if level == "success" or stage == "completed":
        return "completed"
    return "stage_progress"


def _bounded_event_limit(limit: int | None) -> int:
    if limit is None:
        return DEFAULT_WORKBENCH_EVENT_LIMIT
    try:
        value = int(limit)
    except (TypeError, ValueError):
        value = DEFAULT_WORKBENCH_EVENT_LIMIT
    return min(max(value, 1), MAX_WORKBENCH_EVENT_LIMIT)


def _sanitize_event_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _sanitize_event_value(item)
            for key, item in value.items()
            if not _SECRET_KEY_PATTERN.search(str(key)) and not _is_unsafe_event_key(str(key))
        }
    if isinstance(value, list):
        return [_sanitize_event_value(item) for item in value]
    if isinstance(value, tuple):
        return [_sanitize_event_value(item) for item in value]
    return _redact_workbench_text(value)


def _is_unsafe_event_key(key: str) -> bool:
    normalized = key.strip().casefold()
    if normalized == "error_code":
        return False
    return normalized in _UNSAFE_EVENT_KEYS or normalized.startswith(("raw_", "error_", "response_"))


def _safe_provider_identifier(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    if not _SAFE_PROVIDER_IDENTIFIER_PATTERN.fullmatch(normalized):
        return None
    if _SECRET_TEXT_PATTERN.search(normalized):
        return None
    if normalized.casefold().startswith(("sk-", "rk-", "pk-", "ghp_", "xox")):
        return None
    return normalized


def _safe_provider_diagnostic_value(key: str, value: Any) -> Any | None:
    if key in {"provider", "model"}:
        return _safe_provider_identifier(value)
    if key == "request_mode":
        return _safe_provider_identifier(value)
    if key == "status":
        if isinstance(value, str) and value.casefold() in {
            "ok",
            "error",
            "failed",
            "running",
            "succeeded",
        }:
            return value
        return None
    if key == "http_status":
        try:
            status = int(value)
        except (TypeError, ValueError):
            return None
        return status if 100 <= status <= 599 else None
    return None


def _file_event_summary(value: Mapping[str, Any]) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for key in ("path", "size", "size_bytes", "mtime"):
        if key in value and value[key] is not None:
            summary[key] = _sanitize_event_value(value[key])
    metadata = value.get("metadata_summary", value.get("metadata"))
    if isinstance(metadata, Mapping):
        summary["metadata"] = _sanitize_event_value(metadata)
    return summary


def sanitize_workbench_event_details(details: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Persist only safe, task-center-shaped event diagnostics."""
    if not isinstance(details, Mapping):
        return None

    source = dict(details)
    sanitized: dict[str, Any] = {}
    nested_provider = source.get("provider_diagnostic")
    provider_source = dict(nested_provider) if isinstance(nested_provider, Mapping) else source
    has_provider_details = bool(
        _PROVIDER_DETAIL_KEYS & set(source)
        or _PROVIDER_DETAIL_KEYS & set(provider_source)
        or _PROVIDER_ALLOWED_KEYS & set(source)
        or _PROVIDER_ALLOWED_KEYS & set(provider_source)
    )
    for key, value in source.items():
        key = str(key)
        if _SECRET_KEY_PATTERN.search(key) or _is_unsafe_event_key(key) or key == "provider_diagnostic":
            continue
        if key in _PROVIDER_DETAIL_KEYS:
            continue
        if key == "file" and isinstance(value, Mapping):
            sanitized[key] = _file_event_summary(value)
            continue
        if key in _FILE_KEYS and key in source:
            sanitized[key] = _sanitize_event_value(value)
            continue
        sanitized[key] = _sanitize_event_value(value)

    provider_diagnostic: dict[str, Any] = {}
    for key in (*_PROVIDER_ALLOWED_KEYS, "provider", "model"):
        value = provider_source.get(key)
        if value is None and key in {"provider", "model"}:
            value = provider_source.get(f"{key}_name")
        if value is not None:
            safe_value = _safe_provider_diagnostic_value(key, value)
            if safe_value is not None:
                provider_diagnostic[key] = safe_value
    if has_provider_details and provider_diagnostic:
        sanitized["provider_diagnostic"] = provider_diagnostic
    if all(key in source for key in ("path",)):
        sanitized["file_summary"] = _file_event_summary(source)
    return sanitized or None
