"""State helpers for the automatic fairy-tale production orchestrator."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import threading
from typing import Any

_AUTOMATIC_SUBMISSION_LOCK = threading.Lock()


def _automatic_task_is_owned(task_type: str | None, payload: Mapping[str, Any] | None) -> bool:
    """Own only tasks with the canonical JSON boolean ``autonomous: true``."""
    payload = payload or {}
    return str(task_type or "") == "fairy_tale_automatic_production" and payload.get("autonomous") is True


_AUTOMATIC_SUBMISSION_STAGES = {
    "project_setup",
    "planning",
    "visual_setup",
    "character_preparation",
    "storyboard",
    "production",
    "completed",
}


def _automatic_submission_stage_is_allowed(stage: str | None) -> bool:
    """Allow the worker to own planning, while rejecting unknown/stale gates."""
    return str(stage or "").strip() in _AUTOMATIC_SUBMISSION_STAGES


@dataclass(frozen=True)
class FairyTaleAutomaticProviderSeams:
    """Explicit test seam for the default automatic adapter's media providers."""

    image_provider: Any | None = None
    tts_provider: Any | None = None
    ffmpeg_runner: Any | None = None
    character_reviewer: Any | None = None
    planning_chat_json: Any | None = None


def _automatic_state_result(state: Any) -> dict[str, Any]:
    planned_nodes = [_dump_automation_value(node) for node in state.nodes]
    retry_history = list(state.retry_history)
    return {
        "automation_result": {
            "chapter_cursor": state.chapter_cursor,
            "completed_nodes": [_dump_automation_value(node) for node in state.completed_nodes],
            "planned_nodes": planned_nodes,
            "recovery_targets": [target.model_dump(mode="json") for target in state.recovery_targets],
            "retry_history": retry_history,
        },
        "retry_history": retry_history,
    }


def _dump_automation_value(value: Any) -> dict[str, Any]:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, Mapping):
        return dict(value)
    return dict(vars(value))


def _automatic_current_stage(state: Any) -> str:
    """Return the node stage that explains a paused or recoverable task."""
    nodes = tuple(getattr(state, "nodes", ()) or ())
    for status in ("running", "blocked", "pending"):
        for node in nodes:
            if getattr(node, "status", None) == status:
                return str(getattr(node, "node_type", "") or "")
    return str(getattr(state, "chapter_cursor", "") or "paused")


def _automatic_node_event_type(node: Any, state: Any) -> str:
    """Classify node callbacks without conflating partial and terminal work."""
    status = str(getattr(node, "status", "") or "").casefold()
    if status in {"failed", "retryable_failed", "blocked"}:
        return "failed"
    if status == "running":
        return "stage_start"
    if status in {"succeeded", "skipped"}:
        nodes = tuple(getattr(state, "nodes", ()) or ())
        if nodes and all(
            str(getattr(item, "status", "") or "").casefold() in {"succeeded", "skipped"} for item in nodes
        ):
            return "completed"
        return "partial"
    return "stage_progress"


def _automatic_submission_response(task: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    status = str(task.get("status") or "queued")
    return task | {
        "scope": payload.get("scope"),
        "story_version_id": payload.get("story_version_id"),
        "next_action": (
            "等待后台任务执行"
            if status in {"queued", "running"}
            else "继续自动生产"
            if status == "paused"
            else "查看已生成产物"
            if status == "succeeded"
            else "检查失败原因后继续"
        ),
    }
