from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
import re
import ssl
import threading
import time
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

_SECRET_KEY_PARTS = {"authorization", "cookie", "secret", "token"}
_SECRET_KEY_PAIRS = {
    ("access", "token"),
    ("api", "key"),
    ("client", "secret"),
    ("provider", "key"),
    ("refresh", "token"),
    ("session", "cookie"),
    ("session", "token"),
}
_SECRET_VALUE_PATTERN = re.compile(
    r"\b(?P<label>[A-Za-z][A-Za-z0-9_-]*)\b\s*[:=]\s*(?P<value>bearer\s+\S+|\S+)",
    re.IGNORECASE,
)


class _FrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class AutomationScope(str, Enum):
    chapter = "chapter"
    full_series = "full_series"


class AutomationNodeSnapshot(_FrozenModel):
    node_id: str = Field(min_length=1)
    node_type: str = Field(min_length=1)
    chapter_key: str = Field(min_length=1)
    asset_id: str = Field(min_length=1)
    status: str = Field(min_length=1)
    attempts: int = Field(default=0, ge=0)
    depends_on: tuple[str, ...] = ()
    idempotency_key: str = Field(min_length=1)
    production_node_ids: tuple[int, ...] = ()
    adaptation_id: str | None = None
    episode_id: str | None = None
    visual_version_id: str | None = None


class AutomationChapterLock(_FrozenModel):
    adaptation_id: str | None = None
    episode_id: str | None = None
    visual_version_id: str | None = None
    delivery_variant_id: str | None = None


class AutomationRecoveryTarget(_FrozenModel):
    chapter_key: str = Field(min_length=1)
    node_id: str = Field(min_length=1)
    reason: str = Field(min_length=1)

    @field_validator("reason", mode="before")
    @classmethod
    def _normalize_reason(cls, value: Any) -> Any:
        if value == "quality_gate_failed":
            return "quality_gate"
        return value


class AutomationTaskSnapshot(_FrozenModel):
    project_id: str = Field(min_length=1)
    scope: AutomationScope = AutomationScope.full_series
    story_version_id: str = Field(min_length=1)
    adaptation_id: str | None = None
    episode_id: str | None = None
    visual_version_id: str | None = None
    chapter_keys: tuple[str, ...] = ()
    chapter_locks: dict[str, AutomationChapterLock] = Field(default_factory=dict)
    production_config: dict[str, Any] = Field(default_factory=dict)
    config_hash: str = ""
    concurrency: int = Field(default=2, ge=1, le=4)
    retry_limit: int = Field(default=3, ge=0, le=3)

    @field_validator("chapter_keys", mode="before")
    @classmethod
    def _coerce_chapter_keys(cls, value: Any) -> tuple[str, ...]:
        if value in (None, ""):
            return ()
        if isinstance(value, str):
            return (value,)
        if isinstance(value, Sequence):
            return tuple(str(item) for item in value if str(item or ""))
        raise TypeError("chapter_keys must be a string or sequence")

    @field_validator("production_config", mode="before")
    @classmethod
    def _coerce_production_config(cls, value: Any) -> dict[str, Any]:
        if value is None:
            return {}
        if not isinstance(value, Mapping):
            raise TypeError("production_config must be a mapping")
        return {str(key): value for key, value in value.items()}

    @field_validator("chapter_locks", mode="before")
    @classmethod
    def _coerce_chapter_locks(cls, value: Any) -> dict[str, Any]:
        if value is None:
            return {}
        if not isinstance(value, Mapping):
            raise TypeError("chapter_locks must be a mapping")
        return {str(key): dict(lock) if isinstance(lock, Mapping) else lock for key, lock in value.items()}


class AutomationTaskResult(_FrozenModel):
    chapter_cursor: str = "current"
    completed_nodes: tuple[AutomationNodeSnapshot, ...] = ()
    planned_nodes: tuple[AutomationNodeSnapshot, ...] = ()
    recovery_targets: tuple[AutomationRecoveryTarget, ...] = ()
    retry_history: tuple[dict[str, Any], ...] = ()


class AutomationStageEventDetails(_FrozenModel):
    chapter_cursor: str = "current"
    completed_node_ids: tuple[str, ...] = ()
    recovery_targets: tuple[AutomationRecoveryTarget, ...] = ()


class AutomationQualityGateError(RuntimeError):
    """Raised by a quality-gate adapter when its input is blocked."""


class AutomationAssetStateError(RuntimeError):
    """Raised when an existing asset cannot satisfy the current node contract."""


class AutomationErrorCategory(str, Enum):
    retryable_provider = "retryable_provider"
    deterministic_input = "deterministic_input"
    quality_gate = "quality_gate"
    asset_state = "asset_state"
    filesystem = "filesystem"


class AutomationExecutionError(RuntimeError):
    """A node failure with a category safe for persistence and recovery."""

    def __init__(
        self,
        message: str,
        *,
        category: AutomationErrorCategory,
        cause: Exception | None = None,
    ) -> None:
        super().__init__(message)
        self.category = category
        self.cause = cause


@dataclass(frozen=True)
class AutomationAssetMetadata:
    """The small asset view needed to prove an idempotent node skip."""

    idempotency_key: str
    path: str
    metadata: Mapping[str, Any] = field(default_factory=dict)


class AutomationIllegalTransitionError(RuntimeError):
    """Raised when a node is completed before all of its dependencies."""


class AutomationNodeAdapter(Protocol):
    """Explicit seam for delegating a planned node to production services."""

    def run_node(self, node: AutomationNodeSnapshot, state: AutomationTaskState) -> Any:
        """Run the existing production node represented by ``node``."""

    # Optional adapter seam. Existing adapters only need ``run_node``. When
    # present, this lookup lets the orchestrator validate an existing asset
    # before an external provider call.
    def get_existing_asset(
        self, node: AutomationNodeSnapshot, state: AutomationTaskState
    ) -> AutomationAssetMetadata | Mapping[str, Any] | Any | None:
        """Return the persisted asset candidate for this node, if any."""


@dataclass
class AutomationTaskState:
    """Mutable execution state kept separate from the persisted task contract."""

    task_id: str
    snapshot: AutomationTaskSnapshot
    plan: tuple[AutomationNodeSnapshot, ...]
    adapter: AutomationNodeAdapter
    status: str = "queued"
    chapter_cursor: str = "current"
    last_error_category: str | None = None
    retry_history: list[dict[str, Any]] = field(default_factory=list)
    _nodes: dict[str, AutomationNodeSnapshot] = field(init=False, repr=False)
    _recovery_targets: list[AutomationRecoveryTarget] = field(default_factory=list, repr=False)
    _state_lock: threading.RLock = field(default_factory=threading.RLock, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        self.plan = tuple(self.plan)
        self._nodes = {node.node_id: node for node in self.plan}
        self._refresh_chapter_cursor()

    @property
    def nodes(self) -> tuple[AutomationNodeSnapshot, ...]:
        with self._state_lock:
            return tuple(self._nodes[node.node_id] for node in self.plan)

    @property
    def completed_nodes(self) -> tuple[AutomationNodeSnapshot, ...]:
        return tuple(node for node in self.nodes if node.status in {"succeeded", "skipped"})

    @property
    def recovery_targets(self) -> tuple[AutomationRecoveryTarget, ...]:
        with self._state_lock:
            return tuple(self._recovery_targets)

    def mark_node_running(self, node_id: str) -> AutomationNodeSnapshot:
        with self._state_lock:
            node = self._require_node(node_id)
            if node.status == "succeeded":
                return node
            if node.status == "blocked":
                raise AutomationIllegalTransitionError(
                    f"cannot run blocked node {node.node_id}; reset its recovery target first"
                )
            self._assert_dependencies_succeeded(node)
            updated = node.model_copy(update={"status": "running", "attempts": node.attempts + 1})
            self._nodes[node_id] = updated
            return updated

    def mark_node_succeeded(self, node_id: str) -> AutomationNodeSnapshot:
        with self._state_lock:
            node = self._require_node(node_id)
            if node.status == "succeeded":
                return node
            if node.status == "blocked":
                raise AutomationIllegalTransitionError(
                    f"cannot succeed blocked node {node.node_id}; reset its recovery target first"
                )
            self._assert_dependencies_succeeded(node)
            updated = node.model_copy(update={"status": "succeeded"})
            self._nodes[node_id] = updated
            self._refresh_chapter_cursor()
            return updated

    def mark_node_skipped(self, node_id: str) -> AutomationNodeSnapshot:
        with self._state_lock:
            node = self._require_node(node_id)
            if node.status in {"succeeded", "skipped"}:
                return node
            if node.status == "blocked":
                raise AutomationIllegalTransitionError(
                    f"cannot skip blocked node {node.node_id}; reset its recovery target first"
                )
            self._assert_dependencies_succeeded(node)
            updated = node.model_copy(update={"status": "skipped"})
            self._nodes[node_id] = updated
            self._refresh_chapter_cursor()
            return updated

    def defer_running_node(self, node_id: str) -> AutomationNodeSnapshot:
        """Return an in-flight node to pending without touching completed nodes."""
        with self._state_lock:
            node = self._require_node(node_id)
            if node.status != "running":
                return node
            updated = node.model_copy(update={"status": "pending"})
            self._nodes[node_id] = updated
            return updated

    def reset_blocked_node(self, node_id: str) -> AutomationNodeSnapshot:
        """Reset exactly one recorded recovery target without touching successes."""
        with self._state_lock:
            node = self._require_node(node_id)
            if node.status != "blocked":
                raise ValueError(f"automation node {node_id} is not blocked")
            if not any(target.node_id == node_id for target in self._recovery_targets):
                raise ValueError(f"automation node {node_id} has no recovery target")
            updated = node.model_copy(update={"status": "pending"})
            self._nodes[node_id] = updated
            self._recovery_targets = [target for target in self._recovery_targets if target.node_id != node_id]
            self._refresh_chapter_cursor()
            return updated

    def mark_node_blocked(self, node_id: str, *, reason: str) -> AutomationNodeSnapshot:
        with self._state_lock:
            node = self._require_node(node_id)
            updated = node.model_copy(update={"status": "blocked"})
            self._nodes[node_id] = updated
            self._recovery_targets = [target for target in self._recovery_targets if target.node_id != node_id]
            self._recovery_targets.append(
                AutomationRecoveryTarget(
                    chapter_key=node.chapter_key,
                    node_id=node.node_id,
                    reason=reason,
                )
            )
            self._refresh_chapter_cursor()
            return updated

    def _require_node(self, node_id: str) -> AutomationNodeSnapshot:
        try:
            return self._nodes[node_id]
        except KeyError as exc:
            raise KeyError(f"unknown automation node {node_id}") from exc

    def _assert_dependencies_succeeded(self, node: AutomationNodeSnapshot) -> None:
        unsatisfied = [
            dependency
            for dependency in node.depends_on
            if self._nodes[dependency].status not in {"succeeded", "skipped"}
        ]
        if unsatisfied:
            raise AutomationIllegalTransitionError(
                f"cannot complete {node.node_id}; dependencies are not complete: {', '.join(unsatisfied)}"
            )

    def _refresh_chapter_cursor(self) -> None:
        chapters: list[str] = []
        for node in self.plan:
            if node.chapter_key not in chapters:
                chapters.append(node.chapter_key)
        for chapter_key in chapters:
            if any(
                node.chapter_key == chapter_key and node.status not in {"succeeded", "skipped"} for node in self.nodes
            ):
                self.chapter_cursor = chapter_key
                return
        if chapters:
            self.chapter_cursor = chapters[-1]


_AUTOMATION_TASKS: dict[str, AutomationTaskState] = {}
_AUTOMATION_STAGES = (
    "validating",
    "planning_story",
    "story_quality_gate",
    "planning_storyboard",
    "storyboard_quality_gate",
    "preparing_characters",
    "character_quality_gate",
    "planning_comic_pages",
    "comic_page_quality_gate",
    "generating_images",
    "generating_tts",
    "composing_video",
    "delivering",
    "localize_and_deliver",
)


def build_automation_plan(
    scope: AutomationScope | str,
    chapter_key: str,
    snapshot: AutomationTaskSnapshot | Mapping[str, Any],
) -> list[AutomationNodeSnapshot]:
    """Build a dependency-only plan without invoking a provider or service."""
    if not str(chapter_key or "").strip():
        raise ValueError("chapter_key is required")
    snapshot_model = _snapshot_from_input(snapshot)
    scope_model = scope if isinstance(scope, AutomationScope) else AutomationScope(scope)
    chapters = _plan_chapters(scope_model, chapter_key, snapshot_model.chapter_keys)
    nodes: list[AutomationNodeSnapshot] = []
    previous_node_id: str | None = None
    for planned_chapter in chapters:
        lock = snapshot_model.chapter_locks.get(planned_chapter)
        is_current_chapter = planned_chapter == chapter_key
        adaptation_id = (lock.adaptation_id if lock else None) or (
            snapshot_model.adaptation_id if is_current_chapter else None
        )
        episode_id = (lock.episode_id if lock else None) or (snapshot_model.episode_id if is_current_chapter else None)
        visual_version_id = (lock.visual_version_id if lock else None) or (
            snapshot_model.visual_version_id if is_current_chapter else None
        )
        for stage in _AUTOMATION_STAGES:
            node_id = f"{planned_chapter}:{stage}"
            asset_id = _stage_asset_id(
                stage,
                planned_chapter,
                snapshot_model,
                current_chapter=is_current_chapter,
                lock=lock,
            )
            node = AutomationNodeSnapshot(
                node_id=node_id,
                node_type=stage,
                chapter_key=planned_chapter,
                asset_id=asset_id,
                status="pending",
                depends_on=(previous_node_id,) if previous_node_id else (),
                idempotency_key=build_automation_node_idempotency_key(
                    project_id=snapshot_model.project_id,
                    story_version_id=snapshot_model.story_version_id,
                    adaptation_id=adaptation_id,
                    episode_id=episode_id,
                    visual_version_id=visual_version_id,
                    chapter_key=planned_chapter,
                    stage=stage,
                    asset_id=asset_id,
                    config_hash=snapshot_model.config_hash,
                ),
                adaptation_id=adaptation_id,
                episode_id=episode_id,
                visual_version_id=visual_version_id,
            )
            nodes.append(node)
            previous_node_id = node_id
    return nodes


def canonicalize_automation_plan(
    plan: Sequence[AutomationNodeSnapshot],
) -> list[AutomationNodeSnapshot]:
    """Upgrade legacy plans while preserving their persisted execution state."""
    nodes = list(plan)
    if not nodes or not any(node.node_type == "delivering" for node in nodes):
        return nodes
    canonical: list[AutomationNodeSnapshot] = []
    for chapter_key in dict.fromkeys(node.chapter_key for node in nodes):
        chapter_nodes = [node for node in nodes if node.chapter_key == chapter_key]
        canonical.extend(chapter_nodes)
        if any(node.node_type == "localize_and_deliver" for node in chapter_nodes):
            continue
        previous = chapter_nodes[-1]
        canonical.append(
            AutomationNodeSnapshot(
                node_id=f"{previous.chapter_key}:localize_and_deliver",
                node_type="localize_and_deliver",
                chapter_key=previous.chapter_key,
                asset_id=f"{previous.chapter_key}:zh_delivery",
                status="pending",
                depends_on=(previous.node_id,),
                idempotency_key=f"{previous.idempotency_key}:localize_and_deliver",
                adaptation_id=previous.adaptation_id,
                episode_id=previous.episode_id,
                visual_version_id=previous.visual_version_id,
            )
        )
    return canonical


_MEDIA_PRODUCTION_NODE_TYPES = {
    "generating_images": "comic_page_image",
    "generating_tts": "tts_segment",
    "composing_video": "video_compose",
    "delivering": "quality_check",
}


def bind_automation_plan_to_production_nodes(
    plan: Sequence[AutomationNodeSnapshot],
    persisted_nodes: Sequence[Any],
) -> list[AutomationNodeSnapshot]:
    """Bind stage nodes to persisted production rows without fabricating IDs.

    ``persisted_nodes`` must already be scoped to the task/chapter being bound.
    The automatic plan owns stage-level policy, while the production graph owns
    the one-to-many page/segment/media rows and their database identities.
    """
    by_type: dict[str, dict[str | None, list[int]]] = {}
    for persisted in persisted_nodes:
        node_id = getattr(persisted, "id", None)
        node_type = str(getattr(persisted, "node_type", "") or "")
        if not isinstance(node_id, int) or node_id < 1:
            raise ValueError("persisted production node must have a real database id")
        if node_type:
            node_key = str(getattr(persisted, "node_key", "") or "")
            parts = node_key.split(":")
            episode_id = parts[1] if len(parts) > 1 else None
            by_type.setdefault(node_type, {}).setdefault(episode_id, []).append(node_id)

    bound: list[AutomationNodeSnapshot] = []
    for node in plan:
        production_type = _MEDIA_PRODUCTION_NODE_TYPES.get(node.node_type)
        if production_type is None:
            bound.append(node)
            continue
        episode_id = node.episode_id
        candidates = by_type.get(production_type, {})
        has_episode_keys = any(key is not None for key in candidates)
        production_node_ids = tuple(
            sorted(
                item
                for item_episode_id, ids in candidates.items()
                if not has_episode_keys or episode_id is None or item_episode_id == episode_id
                for item in ids
            )
        )
        if not production_node_ids:
            raise ValueError(f"automatic stage {node.node_type} has no persisted production node")
        bound.append(node.model_copy(update={"production_node_ids": production_node_ids}))
    return bound


def register_automation_task(
    task_id: str,
    snapshot: AutomationTaskSnapshot | Mapping[str, Any],
    *,
    adapter: AutomationNodeAdapter | None = None,
    plan: Sequence[AutomationNodeSnapshot] | None = None,
    result: AutomationTaskResult | Mapping[str, Any] | None = None,
) -> AutomationTaskState:
    """Register state with an explicit adapter for existing production nodes."""
    if not str(task_id or "").strip():
        raise ValueError("task_id is required")
    _require_automation_adapter(adapter)
    snapshot_model = _snapshot_from_input(snapshot)
    chapter_key = snapshot_model.chapter_keys[0] if snapshot_model.chapter_keys else "current"
    if plan is None:
        plan = build_automation_plan(snapshot_model.scope, chapter_key, snapshot_model)
    plan = canonicalize_automation_plan(plan)
    state = AutomationTaskState(
        task_id=task_id,
        snapshot=snapshot_model,
        plan=tuple(plan),
        adapter=adapter,
    )
    if result is not None:
        result_model = _result_from_input(result)
        if result_model.planned_nodes:
            state.plan = tuple(
                node.model_copy(update={"status": "pending"}) if node.status == "running" else node
                for node in result_model.planned_nodes
            )
            state._nodes = {node.node_id: node for node in state.plan}
        for completed_node in result_model.completed_nodes:
            if completed_node.node_id in state._nodes:
                state._nodes[completed_node.node_id] = state._nodes[completed_node.node_id].model_copy(
                    update={
                        "status": completed_node.status
                        if completed_node.status in {"succeeded", "skipped"}
                        else "succeeded",
                        "attempts": completed_node.attempts,
                    }
                )
        for target in result_model.recovery_targets:
            if target.node_id not in state._nodes:
                continue
            if state._nodes[target.node_id].status not in {"succeeded", "skipped"}:
                state._nodes[target.node_id] = state._nodes[target.node_id].model_copy(update={"status": "blocked"})
            state._recovery_targets.append(target)
        state.chapter_cursor = result_model.chapter_cursor or state.chapter_cursor
        state.retry_history = [dict(item) for item in result_model.retry_history]
        state._refresh_chapter_cursor()
    _AUTOMATION_TASKS[task_id] = state
    return state


def advance_automation(
    task_id: str,
    *,
    state: AutomationTaskState | None = None,
    adapter: AutomationNodeAdapter | None = None,
    recovery_target: AutomationRecoveryTarget | str | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleeper: Callable[[float], None] = time.sleep,
    cancel_requested: Callable[[], bool] | None = None,
    progress: Callable[[AutomationNodeSnapshot, AutomationTaskState], None] | None = None,
    executor_factory: Callable[[int], Any] | None = None,
) -> AutomationTaskState:
    """Run runnable nodes with provider-only retry and cooperative cancellation."""
    if state is None:
        try:
            state = _AUTOMATION_TASKS[task_id]
        except KeyError as exc:
            raise KeyError(f"automation task {task_id} is not registered") from exc
    elif state.task_id != task_id:
        raise ValueError("task_id does not match automation state")
    if adapter is not None:
        _require_automation_adapter(adapter)
        state.adapter = adapter
    if recovery_target is not None:
        recovery_node_id = (
            recovery_target.node_id if isinstance(recovery_target, AutomationRecoveryTarget) else str(recovery_target)
        )
        state.reset_blocked_node(recovery_node_id)
    _AUTOMATION_TASKS[task_id] = state
    if state.status in {"completed", "failed"}:
        return state

    state.status = "running"
    while True:
        runnable = [
            node
            for node in state.nodes
            if node.status == "pending"
            and all(state._nodes[dependency].status in {"succeeded", "skipped"} for dependency in node.depends_on)
        ]
        if not runnable:
            if all(node.status in {"succeeded", "skipped"} for node in state.nodes):
                state.status = "completed"
            elif state.recovery_targets:
                state.status = (
                    "paused_quality_gate"
                    if any(
                        target.reason == AutomationErrorCategory.quality_gate.value for target in state.recovery_targets
                    )
                    else "paused_provider_retry_exhausted"
                    if any(target.reason == "retryable_provider" for target in state.recovery_targets)
                    else "paused_action_required"
                )
            else:
                state.status = "paused_action_required"
            return state

        if _cancel_requested(cancel_requested):
            state.status = "paused_by_user"
            return state

        batch = _select_runnable_batch(runnable)
        if len(batch) == 1 or _concurrency_group(batch[0]) == "serial":
            if not _run_automation_node(
                state,
                batch[0],
                clock=clock,
                sleeper=sleeper,
                cancel_requested=cancel_requested,
                progress=progress,
            ):
                return state
        else:
            max_workers = min(state.snapshot.concurrency, len(batch))
            factory = executor_factory or ThreadPoolExecutor
            with factory(max_workers=max_workers) as executor:
                futures = [
                    executor.submit(
                        _run_automation_node,
                        state,
                        node,
                        clock=clock,
                        sleeper=sleeper,
                        cancel_requested=cancel_requested,
                        progress=progress,
                    )
                    for node in batch
                ]
                if not all(future.result() for future in futures):
                    return state
        if _cancel_requested(cancel_requested):
            state.status = "paused_by_user"
            return state


def _run_automation_node(
    state: AutomationTaskState,
    node: AutomationNodeSnapshot,
    *,
    clock: Callable[[], float],
    sleeper: Callable[[float], None],
    cancel_requested: Callable[[], bool] | None,
    progress: Callable[[AutomationNodeSnapshot, AutomationTaskState], None] | None,
) -> bool:
    """Execute one node, leaving category and resume state on the task."""
    if _cancel_requested(cancel_requested):
        state.status = "paused_by_user"
        return False

    try:
        if _verified_existing_asset(state.adapter, node, state):
            skipped = state.mark_node_skipped(node.node_id)
            _emit_progress(progress, skipped, state)
            return True
    except Exception as exc:  # noqa: BLE001 - classify adapter preflight failures
        category = classify_automation_error(exc)
        state.last_error_category = category.value
        state.mark_node_blocked(node.node_id, reason=category.value)
        state.status = "paused_action_required"
        _emit_progress(progress, state._nodes[node.node_id], state)
        return False

    retry_limit = min(max(state.snapshot.retry_limit, 0), 3)
    for retry_index in range(retry_limit + 1):
        if _cancel_requested(cancel_requested):
            state.status = "paused_by_user"
            return False
        running = state.mark_node_running(node.node_id)
        _emit_progress(progress, running, state)
        try:
            outcome = state.adapter.run_node(running, state)
            if _is_quality_gate(running.node_type) and not _quality_gate_passed(outcome):
                state.last_error_category = AutomationErrorCategory.quality_gate.value
                state.mark_node_blocked(node.node_id, reason=AutomationErrorCategory.quality_gate.value)
                state.status = "paused_quality_gate"
                _emit_progress(progress, state._nodes[node.node_id], state)
                return False
            if outcome is False:
                state.last_error_category = AutomationErrorCategory.deterministic_input.value
                state.mark_node_blocked(node.node_id, reason=AutomationErrorCategory.deterministic_input.value)
                state.status = "paused_action_required"
                _emit_progress(progress, state._nodes[node.node_id], state)
                return False
        except Exception as exc:  # noqa: BLE001 - convert provider failures at the seam
            category = classify_automation_error(exc)
            state.last_error_category = category.value
            if category == AutomationErrorCategory.retryable_provider and retry_index < retry_limit:
                delay = (5, 15, 30)[min(retry_index, 2)]
                state.retry_history.append(
                    {
                        "node_id": node.node_id,
                        "category": category.value,
                        "delay_seconds": delay,
                        "at": clock(),
                    }
                )
                sleeper(delay)
                if _cancel_requested(cancel_requested):
                    state.defer_running_node(node.node_id)
                    state.status = "paused_by_user"
                    return False
                continue
            state.mark_node_blocked(node.node_id, reason=category.value)
            state.status = (
                "paused_provider_retry_exhausted"
                if category == AutomationErrorCategory.retryable_provider
                else "paused_action_required"
            )
            _emit_progress(progress, state._nodes[node.node_id], state)
            return False

        succeeded = state.mark_node_succeeded(node.node_id)
        state.last_error_category = None
        _emit_progress(progress, succeeded, state)
        return True
    return False


def _select_runnable_batch(runnable: Sequence[AutomationNodeSnapshot]) -> tuple[AutomationNodeSnapshot, ...]:
    first = runnable[0]
    group = _concurrency_group(first)
    if group == "serial":
        return (first,)
    return tuple(node for node in runnable if _concurrency_group(node) == group)


def _concurrency_group(node: AutomationNodeSnapshot) -> str:
    normalized = node.node_type.casefold()
    if "video" in normalized or "compose" in normalized:
        return "serial"
    if "image" in normalized:
        return "image"
    if "tts" in normalized or "audio" in normalized:
        return "tts"
    return "serial"


def _cancel_requested(callback: Callable[[], bool] | None) -> bool:
    return bool(callback and callback())


def _emit_progress(
    callback: Callable[[AutomationNodeSnapshot, AutomationTaskState], None] | None,
    node: AutomationNodeSnapshot,
    state: AutomationTaskState,
) -> None:
    if callback is not None:
        callback(node, state)


def classify_automation_error(exc: Exception) -> AutomationErrorCategory:
    """Map provider, input, quality, asset, and filesystem failures to stable codes."""
    if isinstance(exc, AutomationExecutionError):
        return exc.category
    if isinstance(exc, AutomationQualityGateError):
        return AutomationErrorCategory.quality_gate
    if isinstance(exc, AutomationAssetStateError):
        return AutomationErrorCategory.asset_state
    if isinstance(exc, (FileNotFoundError, PermissionError, IsADirectoryError)):
        return AutomationErrorCategory.filesystem
    if bool(getattr(exc, "retryable", False)):
        return AutomationErrorCategory.retryable_provider
    if isinstance(exc, (ssl.SSLError, TimeoutError, ConnectionError)):
        return AutomationErrorCategory.retryable_provider
    if _http_status_code(exc) in {502, 503}:
        return AutomationErrorCategory.retryable_provider

    message = str(exc).casefold()
    if any(
        token in message
        for token in (
            "http 502",
            "http 503",
            "502 bad gateway",
            "server disconnected",
            "connection reset",
            "timed out",
            "timeout",
        )
    ):
        return AutomationErrorCategory.retryable_provider
    if isinstance(exc, OSError):
        return AutomationErrorCategory.filesystem
    if isinstance(exc, (TypeError, ValueError, KeyError, AssertionError)):
        return AutomationErrorCategory.deterministic_input
    return AutomationErrorCategory.deterministic_input


def _http_status_code(exc: Exception) -> int | None:
    """Read status codes without coupling automation to one HTTP client."""
    pending: list[Any] = [exc]
    visited: set[int] = set()
    while pending:
        current = pending.pop()
        if current is None or id(current) in visited:
            continue
        visited.add(id(current))
        for value in (
            _safe_attribute(current, "status_code"),
            _safe_attribute(current, "status"),
            _safe_attribute(_safe_attribute(current, "response"), "status_code"),
        ):
            try:
                if value is not None:
                    return int(value)
            except (TypeError, ValueError):
                pass
        pending.extend(
            value
            for value in (
                _safe_attribute(current, "__cause__"),
                _safe_attribute(current, "__context__"),
            )
            if value is not None
        )
    return None


def _safe_attribute(value: Any, name: str) -> Any:
    try:
        return getattr(value, name, None)
    except Exception:  # noqa: BLE001 - provider exception attributes may be unsafe
        return None


def _verified_existing_asset(
    adapter: AutomationNodeAdapter,
    node: AutomationNodeSnapshot,
    state: AutomationTaskState,
) -> bool:
    lookup = getattr(adapter, "get_existing_asset", None)
    if not callable(lookup):
        return False
    candidate = lookup(node, state)
    if candidate is None:
        return False

    metadata = _asset_value(candidate, "metadata")
    if not isinstance(metadata, Mapping):
        metadata = _asset_value(candidate, "asset_metadata")
    if not isinstance(metadata, Mapping):
        return False
    idempotency_key = str(
        _asset_value(candidate, "idempotency_key")
        or metadata.get("idempotency_key")
        or metadata.get("automation_idempotency_key")
        or ""
    )
    if idempotency_key != node.idempotency_key:
        return False
    metadata_key = str(metadata.get("idempotency_key") or metadata.get("automation_idempotency_key") or "")
    if metadata_key != node.idempotency_key:
        return False

    path_value = _asset_value(candidate, "path")
    if not path_value:
        return False
    path = Path(str(path_value))
    try:
        stat = path.stat()
    except OSError:
        return False
    if not path.is_file() or stat.st_size <= 0:
        return False
    if "size" not in metadata or "mtime" not in metadata:
        return False
    try:
        expected_size = int(metadata["size"])
        expected_mtime = float(metadata["mtime"])
    except (TypeError, ValueError, OverflowError):
        return False
    if expected_size <= 0 or expected_size != stat.st_size:
        return False
    if abs(expected_mtime - stat.st_mtime) > 1e-6:
        return False
    return True


def _asset_value(candidate: Any, key: str) -> Any:
    if isinstance(candidate, Mapping):
        return candidate.get(key)
    return getattr(candidate, key, None)


def _plan_chapters(
    scope: AutomationScope,
    chapter_key: str,
    chapter_keys: Sequence[str],
) -> tuple[str, ...]:
    if scope == AutomationScope.chapter:
        return (chapter_key,)
    ordered: list[str] = []
    seen: set[str] = set()
    for item in chapter_keys:
        normalized = str(item or "").strip()
        if normalized and normalized not in seen:
            ordered.append(normalized)
            seen.add(normalized)
    if chapter_key not in ordered:
        ordered.insert(0, chapter_key)
    else:
        ordered = ordered[ordered.index(chapter_key) :]
    return tuple(ordered)


def _stage_asset_id(
    stage: str,
    chapter_key: str,
    snapshot: AutomationTaskSnapshot,
    *,
    current_chapter: bool,
    lock: AutomationChapterLock | None = None,
) -> str:
    if stage in {"planning_story", "story_quality_gate"}:
        return snapshot.story_version_id
    if stage in {"preparing_characters", "character_quality_gate"}:
        return (
            (lock.visual_version_id if lock else None)
            or (snapshot.visual_version_id if current_chapter else None)
            or chapter_key
        )
    return chapter_key


def _is_quality_gate(node_type: str) -> bool:
    return node_type.endswith("_quality_gate")


def _quality_gate_passed(outcome: Any) -> bool:
    success_values = {"true", "passed", "approved", "ok"}

    def is_explicit_success(value: Any) -> bool:
        if value is True:
            return True
        return isinstance(value, str) and value.strip().casefold() in success_values

    if not isinstance(outcome, Mapping):
        return is_explicit_success(outcome)

    signals: list[Any] = []
    for key in ("passed", "quality_gate_passed", "approved", "ok", "status"):
        if key in outcome:
            signals.append(outcome[key])
    return bool(signals) and all(is_explicit_success(signal) for signal in signals)


def _require_automation_adapter(adapter: AutomationNodeAdapter | None) -> None:
    if adapter is None:
        raise TypeError("adapter is required and must implement run_node(node, state)")
    if not callable(getattr(adapter, "run_node", None)):
        raise TypeError("adapter must implement run_node(node, state)")


def build_automation_node_idempotency_key(
    *,
    project_id: str,
    story_version_id: str,
    adaptation_id: str | None,
    visual_version_id: str | None,
    chapter_key: str,
    stage: str,
    asset_id: str,
    config_hash: str,
    episode_id: str | None = None,
) -> str:
    parts = [
        "fairy_tale_automation",
        project_id,
        story_version_id,
        adaptation_id or "",
        visual_version_id or "",
        chapter_key,
    ]
    if episode_id is not None:
        parts.append(episode_id)
    parts.extend((stage, asset_id, config_hash))
    return "|".join(parts)


def dump_automation_task_snapshot(
    snapshot: AutomationTaskSnapshot | Mapping[str, Any],
) -> dict[str, Any]:
    payload = _snapshot_from_input(snapshot).model_dump(mode="json")
    if payload.get("episode_id") is None:
        payload.pop("episode_id", None)
    if not payload.get("chapter_locks"):
        payload.pop("chapter_locks", None)
    payload["production_config"] = _scrub_secret_values(payload.get("production_config") or {})
    return payload


def scrub_automation_task_payload(
    input_payload: Mapping[str, Any],
) -> dict[str, Any]:
    """Scrub a raw automation snapshot without requiring strict validation."""
    raw_snapshot = input_payload.get("automation_snapshot")
    if not isinstance(raw_snapshot, Mapping):
        return dict(input_payload)
    payload = dict(input_payload)
    payload["automation_snapshot"] = _scrub_secret_values(raw_snapshot)
    return payload


def load_automation_task_snapshot(
    payload: Mapping[str, Any] | None,
) -> AutomationTaskSnapshot:
    return _snapshot_from_input(payload)


def dump_automation_task_result(
    result: AutomationTaskResult | Mapping[str, Any],
) -> dict[str, Any]:
    payload = _result_from_input(result).model_dump(mode="json")
    if not payload.get("planned_nodes"):
        payload.pop("planned_nodes", None)
    if not payload.get("retry_history"):
        payload.pop("retry_history", None)
    for node in payload.get("completed_nodes", []):
        if not node.get("production_node_ids"):
            node.pop("production_node_ids", None)
        if node.get("adaptation_id") is None:
            node.pop("adaptation_id", None)
        if node.get("episode_id") is None:
            node.pop("episode_id", None)
        if node.get("visual_version_id") is None:
            node.pop("visual_version_id", None)
    return payload


def load_automation_task_result(
    payload: Mapping[str, Any] | None,
) -> AutomationTaskResult:
    return _result_from_input(payload)


def dump_automation_stage_event_details(
    details: AutomationStageEventDetails | Mapping[str, Any],
) -> dict[str, Any]:
    payload = (
        details
        if isinstance(details, AutomationStageEventDetails)
        else AutomationStageEventDetails.model_validate(dict(details or {}))
    )
    return {"automation_stage": payload.model_dump(mode="json")}


def serialize_automation_contract(
    input_payload: Mapping[str, Any] | None,
    result_payload: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    snapshot = extract_automation_task_snapshot(input_payload)
    result = extract_automation_task_result(result_payload)
    if snapshot is None and _is_legacy_automatic_payload(input_payload):
        snapshot = _try_snapshot_from_legacy_payload(input_payload)
    if snapshot is None:
        return None
    snapshot_payload = snapshot.model_dump(mode="json")
    if snapshot_payload.get("episode_id") is None:
        snapshot_payload.pop("episode_id", None)
    if not snapshot_payload.get("chapter_locks"):
        snapshot_payload.pop("chapter_locks", None)
    return snapshot_payload | dump_automation_task_result(result)


def extract_automation_task_snapshot(
    payload: Mapping[str, Any] | None,
) -> AutomationTaskSnapshot | None:
    if not isinstance(payload, Mapping):
        return None
    legacy_defaults = _is_legacy_automatic_payload(payload)
    try:
        raw_snapshot = payload.get("automation_snapshot")
        if isinstance(raw_snapshot, Mapping):
            snapshot_data = _merge_snapshot_sources(payload, raw_snapshot)
            return _snapshot_from_input(snapshot_data, legacy_defaults=legacy_defaults)
        if _looks_like_snapshot_payload(payload):
            return _snapshot_from_input(payload, legacy_defaults=legacy_defaults)
    except (TypeError, ValidationError):
        return None
    return None


def extract_automation_task_result(
    payload: Mapping[str, Any] | None,
) -> AutomationTaskResult:
    if not isinstance(payload, Mapping):
        return AutomationTaskResult()
    raw_result = payload.get("automation_result")
    if isinstance(raw_result, Mapping):
        return _result_from_input(raw_result)
    if _looks_like_result_payload(payload):
        return _result_from_input(payload)
    return AutomationTaskResult()


def _snapshot_from_input(
    payload: AutomationTaskSnapshot | Mapping[str, Any] | None,
    *,
    legacy_defaults: bool = False,
) -> AutomationTaskSnapshot:
    if isinstance(payload, AutomationTaskSnapshot):
        return payload
    if isinstance(payload, Mapping):
        data = _normalize_snapshot_mapping(payload, legacy_defaults=legacy_defaults)
        return AutomationTaskSnapshot.model_validate(data)
    raise TypeError("automation snapshot payload must be a mapping")


def _result_from_input(
    payload: AutomationTaskResult | Mapping[str, Any] | None,
) -> AutomationTaskResult:
    if isinstance(payload, AutomationTaskResult):
        return payload
    if isinstance(payload, Mapping):
        return AutomationTaskResult.model_validate(dict(payload))
    return AutomationTaskResult()


def _snapshot_from_legacy_payload(payload: Mapping[str, Any]) -> AutomationTaskSnapshot:
    return AutomationTaskSnapshot.model_validate(_normalize_snapshot_mapping(payload, legacy_defaults=True))


def _try_snapshot_from_legacy_payload(
    payload: Mapping[str, Any] | None,
) -> AutomationTaskSnapshot | None:
    if not isinstance(payload, Mapping):
        return None
    try:
        return _snapshot_from_legacy_payload(payload)
    except (TypeError, ValidationError):
        return None


def _merge_snapshot_sources(
    payload: Mapping[str, Any],
    raw_snapshot: Mapping[str, Any],
) -> dict[str, Any]:
    merged = dict(payload)
    for key, value in raw_snapshot.items():
        if _is_absent_legacy_snapshot_value(value):
            continue
        merged[key] = value
    return merged


def _normalize_snapshot_mapping(payload: Mapping[str, Any], *, legacy_defaults: bool = False) -> dict[str, Any]:
    production_source = payload.get("production_config")
    if not isinstance(production_source, Mapping):
        settings_snapshot = payload.get("settings_snapshot")
        production_source = settings_snapshot if isinstance(settings_snapshot, Mapping) else {}
    production_config = _scrub_secret_values(dict(production_source))

    chapter_key = str(payload.get("chapter_key") or "").strip()
    chapter_keys = payload.get("chapter_keys")
    if _is_absent_legacy_snapshot_value(chapter_keys) and chapter_key:
        chapter_keys = (chapter_key,)

    return {
        "project_id": str(payload.get("project_id") or ""),
        "scope": _coerce_scope(payload.get("scope") or payload.get("production_scope")),
        "story_version_id": str(
            payload.get("story_version_id")
            or payload.get("story_library_version_id")
            or payload.get("source_version")
            or payload.get("source_id")
            or "legacy"
        ),
        "adaptation_id": _optional_string(payload.get("adaptation_id")),
        "episode_id": _optional_string(payload.get("episode_id")),
        "visual_version_id": _optional_string(payload.get("visual_version_id")),
        "chapter_keys": chapter_keys or (),
        "chapter_locks": payload.get("chapter_locks") or {},
        "production_config": production_config,
        "config_hash": str(payload.get("config_hash") or payload.get("settings_snapshot_hash") or ""),
        "concurrency": _coerce_concurrency(
            payload.get("concurrency"), production_config, default=1 if legacy_defaults else 2
        ),
        "retry_limit": _coerce_retry_limit(
            payload.get("retry_limit"), production_config, default=0 if legacy_defaults else 3
        ),
    }


def _coerce_scope(value: Any) -> AutomationScope:
    normalized = str(value or "").strip().lower()
    if normalized in {"chapter", "episode"}:
        return AutomationScope.chapter
    return AutomationScope.full_series


def _coerce_concurrency(value: Any, production_config: Mapping[str, Any], *, default: int) -> int:
    direct = _coerce_int(value, minimum=1)
    if direct is not None:
        return direct
    nested = production_config.get("concurrency")
    if isinstance(nested, Mapping):
        candidates = [
            _coerce_int(nested.get("image"), minimum=1),
            _coerce_int(nested.get("tts"), minimum=1),
        ]
        candidates = [candidate for candidate in candidates if candidate is not None]
        if candidates:
            return max(candidates)
    return default


def _coerce_retry_limit(value: Any, production_config: Mapping[str, Any], *, default: int) -> int:
    direct = _coerce_int(value, minimum=0)
    if direct is not None:
        return direct
    nested = production_config.get("retry")
    if isinstance(nested, Mapping):
        retry_value = _coerce_int(nested.get("max_attempts"), minimum=0)
        if retry_value is not None:
            return retry_value
    for key in ("retry_max_attempts", "max_attempts"):
        retry_value = _coerce_int(production_config.get(key), minimum=0)
        if retry_value is not None:
            return retry_value
    return default


def _coerce_int(value: Any, *, minimum: int) -> int | None:
    if value in (None, ""):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    if parsed < minimum:
        return None
    return parsed


def _optional_string(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _is_absent_legacy_snapshot_value(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    if isinstance(value, Mapping):
        return not value
    if isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
        return len(value) == 0
    return False


def _looks_like_snapshot_payload(payload: Mapping[str, Any]) -> bool:
    return "story_version_id" in payload and "scope" in payload


def _looks_like_result_payload(payload: Mapping[str, Any]) -> bool:
    return any(key in payload for key in ("chapter_cursor", "completed_nodes", "recovery_targets"))


def _is_legacy_automatic_payload(payload: Mapping[str, Any] | None) -> bool:
    if not isinstance(payload, Mapping):
        return False
    return bool(payload.get("autonomous"))


def _scrub_secret_values(value: Any) -> Any:
    if isinstance(value, Mapping):
        scrubbed: dict[str, Any] = {}
        for key, item in value.items():
            if _is_secret_key(str(key)):
                continue
            scrubbed[str(key)] = _scrub_secret_values(item)
        return scrubbed
    if isinstance(value, tuple):
        return tuple(_scrub_secret_values(item) for item in value)
    if isinstance(value, list):
        return [_scrub_secret_values(item) for item in value]
    if isinstance(value, str):
        return _SECRET_VALUE_PATTERN.sub(_replace_secret_text_match, value)
    return value


def _is_secret_key(key: str) -> bool:
    parts = _secret_key_parts(key)
    if any(part in _SECRET_KEY_PARTS for part in parts):
        return True
    return any(pair in _SECRET_KEY_PAIRS for pair in zip(parts, parts[1:], strict=False))


def _replace_secret_text_match(match: re.Match[str]) -> str:
    label = match.group("label")
    if not _is_secret_key(label):
        return match.group(0)
    return f"{label}=[redacted]"


def _secret_key_parts(key: str) -> tuple[str, ...]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", key)
    parts = re.findall(r"[a-z0-9]+", spaced.casefold())
    return tuple(parts)


__all__ = [
    "AutomationAssetMetadata",
    "AutomationAssetStateError",
    "AutomationErrorCategory",
    "AutomationExecutionError",
    "AutomationNodeSnapshot",
    "AutomationNodeAdapter",
    "AutomationIllegalTransitionError",
    "AutomationQualityGateError",
    "AutomationRecoveryTarget",
    "AutomationScope",
    "AutomationStageEventDetails",
    "AutomationTaskState",
    "AutomationTaskResult",
    "AutomationTaskSnapshot",
    "advance_automation",
    "build_automation_node_idempotency_key",
    "build_automation_plan",
    "bind_automation_plan_to_production_nodes",
    "classify_automation_error",
    "dump_automation_stage_event_details",
    "dump_automation_task_result",
    "dump_automation_task_snapshot",
    "extract_automation_task_result",
    "extract_automation_task_snapshot",
    "load_automation_task_result",
    "load_automation_task_snapshot",
    "register_automation_task",
    "scrub_automation_task_payload",
    "serialize_automation_contract",
]
