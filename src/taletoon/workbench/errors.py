"""Workbench task exceptions and the mapping from exceptions to user-facing error payloads."""

from __future__ import annotations

import re
import traceback
from typing import Any

from taletoon.picturebook.story_tasks import (
    PicturebookQualityGateError,
)
from taletoon.picturebook.video_composer import PicturebookVideoError
from taletoon.workbench.task_store import STAGE_ANALYZING, STAGE_VALIDATING


class PicturebookStageError(RuntimeError):
    """Raised when a picturebook full-pipeline stage has partial failures."""

    def __init__(self, message: str, *, summary: dict | None = None) -> None:
        super().__init__(message)
        self.summary = summary or {}


class CharacterDesignStageError(PicturebookStageError):
    """A character-sheet provider failure that is safe to retry."""

    retryable = True


class TaskCancelledError(RuntimeError):
    """Raised at a cooperative task cancellation checkpoint."""


class TaskPausedError(RuntimeError):
    """Raised at a cooperative production-task pause checkpoint."""

    retryable = True


class TaskCancellationError(RuntimeError):
    """Raised when active work cannot be stopped safely before deletion."""


class AutomaticTaskNotFoundError(ValueError):
    """Raised when an automatic-production task id is not owned by this API."""


class AutomaticTaskConflictError(ValueError):
    """Raised when an automatic-production control conflicts with task state."""


def _map_error(exc: Exception) -> tuple[str, str, dict]:
    """Map an exception to (error_code, chinese_message, diagnostic_payload)."""
    from taletoon.picturebook.fairy_tale_production import EpisodeNotConfirmedError
    from taletoon.picturebook.fairy_tale_service import FairyTalePlanningError
    from taletoon.picturebook.series_production import SeriesChapterActionRequiredError

    if isinstance(exc, FairyTalePlanningError):
        return (
            exc.code or "storyboard_revision_required",
            str(exc),
            {
                "type": type(exc).__name__,
                "detail": str(exc),
                "status": exc.status or "storyboard_revision_required",
                "remediation": exc.remediation,
            },
        )

    if isinstance(exc, EpisodeNotConfirmedError):
        return (
            "fairy_tale_production_blocked",
            str(exc),
            {"type": type(exc).__name__, "detail": str(exc), "retryable": False},
        )

    if isinstance(exc, SeriesChapterActionRequiredError):
        payload = exc.target.to_event_payload()
        payload["type"] = type(exc).__name__
        payload["detail"] = str(exc)
        payload["retryable"] = False
        return (
            "series_chapter_action_required",
            str(exc),
            payload,
        )

    if isinstance(exc, ValueError):
        return (
            "invalid_input",
            f"参数校验失败：{exc}",
            {"type": type(exc).__name__, "detail": str(exc)},
        )

    if isinstance(exc, PicturebookStageError):
        return (
            "picturebook_stage_failed",
            str(exc),
            {"type": type(exc).__name__, "detail": str(exc), "summary": getattr(exc, "summary", {})},
        )

    if isinstance(exc, PicturebookQualityGateError):
        return (
            "picturebook_quality_blocked",
            str(exc),
            {
                "type": type(exc).__name__,
                "detail": str(exc),
                "project_id": exc.project_id,
                "generation_mode": exc.generation_mode,
                "page_no": exc.page_no,
                "stage": exc.stage,
                "issues": exc.issues,
            },
        )

    if isinstance(exc, PicturebookVideoError):
        return (
            getattr(exc, "error_code", "picturebook_video_failed"),
            str(exc),
            {
                "type": type(exc).__name__,
                "detail": str(exc),
                "page_no": getattr(exc, "page_no", None),
            },
        )

    return (
        "internal_error",
        "任务执行过程中发生未预期的错误，请重试或查看诊断详情。",
        {
            "type": type(exc).__name__,
            "detail": str(exc),
            "traceback": traceback.format_exc(),
        },
    )


def _failure_stage(error_code: str) -> str:
    if error_code == "invalid_input":
        return STAGE_VALIDATING
    if error_code == "series_chapter_action_required":
        return "failed_action_required"
    return STAGE_ANALYZING


def _provider_diagnostic(exc: Exception) -> dict[str, Any]:
    """Build safe provider diagnostics without copying secrets or raw bodies."""
    raw_status = getattr(exc, "status_code", None) or getattr(exc, "http_status", None)
    if raw_status is None:
        match = re.search(r"\bHTTP\s+(\d{3})\b", str(exc), flags=re.IGNORECASE)
        raw_status = int(match.group(1)) if match else None
    provider = getattr(exc, "provider", None) or getattr(exc, "provider_name", None)
    model = getattr(exc, "model", None) or getattr(exc, "model_name", None)
    detail = str(exc)
    redacted = re.sub(
        r"(?i)(api[-_ ]?key|authorization|cookie|token)[=:][^,; ]+",
        r"\1=[REDACTED]",
        detail,
    )[:500]
    retryable = (
        bool(getattr(exc, "retryable", False))
        or isinstance(exc, (TimeoutError, ConnectionError))
        or raw_status in {408, 429, 500, 502, 503, 504}
    )
    payload: dict[str, Any] = {
        "provider": str(provider) if provider else None,
        "model": str(model) if model else None,
        "http_status": int(raw_status) if raw_status is not None else None,
        "retryable": retryable,
        "response_summary": redacted,
    }
    if payload["http_status"] in {400, 401, 403}:
        payload["remediation"] = "检查 provider、模型名称、权限和项目配置后重试。"
    elif payload["http_status"] in {408, 429, 500, 502, 503, 504} or retryable:
        payload["remediation"] = "上游或网络错误，可按任务节点重试。"
    else:
        payload["remediation"] = "检查输入、资产和本地媒体工具后重试。"
    return payload


def _is_retryable_production_error(exc: Exception) -> bool:
    from taletoon.image_generation.client import ImageGenerationError
    from taletoon.multimodal.client import MultimodalError
    from taletoon.picturebook.tts_client import TtsGenerationError

    if bool(getattr(exc, "retryable", False)):
        return True
    if str(getattr(exc, "code", "") or "").strip().lower() in {
        "adaptation_llm_failed",
        "storyboard_llm_failed",
    }:
        return True
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    lowered = str(exc).strip().lower()
    if isinstance(exc, ImageGenerationError):
        if any(
            token in lowered
            for token in (
                "图片模型名称不正确",
                "图片编辑请求缺少",
                "图片生成权限未开启",
                "当前分组不支持该图片模型",
                "图片供应商网关转发异常",
                "http 400",
                "http 401",
                "http 403",
                "http 404",
            )
        ):
            return False
        return any(token in lowered for token in ("timed out", "could not reach image api", "http 503"))
    if isinstance(exc, TtsGenerationError):
        status_code = _http_status_code_from_error_message(lowered)
        if status_code is not None:
            if 500 <= status_code < 600:
                return True
            if 400 <= status_code < 500:
                return False
        return any(token in lowered for token in ("could not reach tts api", "timed out", "timeout"))
    if isinstance(exc, MultimodalError):
        # Network drops, timeouts, rate limits and 5xx are transient; auth and bad requests are not.
        provider_status = re.search(r"provider returned (\d{3})", lowered)
        if provider_status:
            code = int(provider_status.group(1))
            return code == 429 or code >= 500
        return any(
            token in lowered
            for token in (
                "not valid json",
                "request failed",
                "connection reset",
                "timed out",
                "timeout",
                "disconnected",
            )
        )
    return any(
        token in lowered
        for token in (
            "timed out",
            "timeout",
            "http 502",
            "http 503",
            "502 bad gateway",
            "server disconnected",
            "connection reset",
            "tunnel connection failed",
            "unexpected_eof",
            "temporar",
        )
    )


def _http_status_code_from_error_message(message: str) -> int | None:
    match = re.search(r"\bhttp\s+(\d{3})\b", message)
    if match is None:
        return None
    return int(match.group(1))
