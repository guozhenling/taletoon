"""Adapter that runs automatic-production stage nodes through the task runner."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from taletoon.workbench.runner import WorkbenchTaskRunner

import inspect
from typing import Any

from taletoon.db.session import session_scope
from taletoon.workbench.errors import AutomaticTaskNotFoundError
from taletoon.workbench.task_store import _get_task


class FairyTaleAutomaticProductionAdapter:
    """Bridge abstract automation stages to existing production handlers.

    The adapter deliberately refuses stages that do not carry enough persisted
    production-node identity. This keeps the orchestration layer from
    fabricating a successful image, TTS, or video result.
    """

    _HANDLER_BY_STAGE = {
        "validating": "validating",
        "planning_story": "story_plan",
        "planning_storyboard": "planning_storyboard",
        "planning_comic_pages": "planning_comic_pages",
        "preparing_characters": "character_design",
        "generating_images": "comic_page_image",
        "generating_tts": "tts_segment",
        "composing_video": "video_compose",
        "delivering": "quality_check",
        "localize_and_deliver": "localize_and_deliver",
        "story_quality_gate": "story_quality_gate",
        "storyboard_quality_gate": "storyboard_quality_gate",
        "character_quality_gate": "character_quality_gate",
        "comic_page_quality_gate": "comic_page_quality_gate",
    }
    _METHOD_BY_HANDLER = {
        "validating": "_handle_automatic_validating_node",
        "story_plan": "_handle_confirmed_story_plan_node",
        "planning_storyboard": "_handle_automatic_storyboard_planning_node",
        "planning_comic_pages": "_handle_automatic_comic_page_planning_node",
        "character_design": "_handle_confirmed_character_design_node",
        "comic_page_image": "_handle_comic_page_image_node",
        "tts_segment": "_handle_tts_segment_node",
        "video_compose": "_handle_video_compose_node",
        "quality_check": "_handle_quality_check_node",
        "localize_and_deliver": "_handle_automatic_localize_and_deliver_node",
        "story_quality_gate": "_handle_automatic_quality_gate_node",
        "storyboard_quality_gate": "_handle_automatic_quality_gate_node",
        "character_quality_gate": "_handle_automatic_quality_gate_node",
        "comic_page_quality_gate": "_handle_automatic_quality_gate_node",
    }

    def __init__(self, runner: WorkbenchTaskRunner) -> None:
        self._runner = runner

    _PERSISTED_NODE_TYPES = frozenset({"comic_page_image", "tts_segment", "video_compose", "quality_check"})
    _RUNNABLE_STATUSES = frozenset({"pending", "retryable_failed", "blocked"})

    def run_node(self, node: Any, state: Any) -> Any:
        handler_name, handler = self._resolve_handler(node)
        with session_scope(self._runner._database_url) as session:
            task = _get_task(session, state.task_id)
            if task is None:
                if str(node.node_type) in {"planning_storyboard", "planning_comic_pages"}:
                    raise ValueError(
                        f"node={node.node_type} action=bind_existing_production_node "
                        "remediation=先完成对应计划节点再继续自动生产"
                    )
                raise AutomaticTaskNotFoundError("自动生产任务不存在")
            self._runner._checkpoint_production_task(state.task_id, phase="before_node_start")
            payload = dict(task.input_payload or {})
            lock = getattr(getattr(state, "snapshot", None), "chapter_locks", {}).get(node.chapter_key)
            if handler_name in self._PERSISTED_NODE_TYPES:
                return self._run_bound_production_nodes(session, node, state, payload, lock, handler_name)
        return handler(**self._handler_context(node, state, payload, lock, handler_name))

    def _resolve_handler(self, node: Any) -> tuple[str, Any]:
        handler_name = self._HANDLER_BY_STAGE.get(str(node.node_type))
        if handler_name is None:
            raise ValueError(
                f"node={node.node_type} action=bind_existing_production_node "
                f"remediation=先完成对应计划节点再继续自动生产"
            )
        handler = getattr(self._runner, self._METHOD_BY_HANDLER[handler_name], None)
        if handler is None:
            handler = self._runner._production_node_handlers.get(handler_name)
        if handler is None:
            raise RuntimeError(f"现有生产节点处理器 {handler_name} 未注册。")
        return handler_name, handler

    @staticmethod
    def _handler_context(node: Any, state: Any, payload: dict, lock: Any, handler_name: str) -> dict:
        snapshot = getattr(state, "snapshot", None)
        context = dict(payload)
        context.update(
            {
                "task_id": state.task_id,
                "job_id": state.task_id,
                "project_id": getattr(snapshot, "project_id", None) or payload.get("project_id"),
                "chapter_key": node.chapter_key,
                "node_id": node.node_id,
                "node_key": node.node_id,
                "node_type": handler_name,
                "automatic_stage": node.node_type,
                "delivery_variant_id": payload.get("delivery_variant_id") or payload.get("variant_id"),
            }
        )
        if lock is not None:
            context.update(lock.model_dump())
        return context

    def _run_bound_production_nodes(
        self, session, node: Any, state: Any, payload: dict, lock: Any, persisted_type: str
    ) -> dict:
        """Verify every bound production node belongs to this task/variant/episode/chapter, then run it."""
        from taletoon.db.models import PicturebookProductionNode

        locked_variant_id = getattr(lock, "delivery_variant_id", None) if lock is not None else None
        variant_id = str(locked_variant_id or payload.get("delivery_variant_id") or payload.get("variant_id") or "")
        production_node_ids = tuple(getattr(node, "production_node_ids", ()) or ())
        if not production_node_ids:
            raise ValueError(
                f"automatic node {node.node_id} is missing production_node_ids; "
                "legacy compatibility is fail-closed and requires explicit rebinding"
            )
        rows = (
            session.query(PicturebookProductionNode).filter(PicturebookProductionNode.id.in_(production_node_ids)).all()
        )
        by_id = {row.id: row for row in rows}
        if len(by_id) != len(production_node_ids):
            raise ValueError("one or more bound production nodes are missing")
        snapshot = getattr(state, "snapshot", None)
        expected_episode_id = (
            str(
                getattr(lock, "episode_id", None)
                or payload.get("episode_id")
                or getattr(snapshot, "episode_id", None)
                or ""
            )
            or None
        )
        expected_adaptation_id = (
            str(
                getattr(lock, "adaptation_id", None)
                or payload.get("adaptation_id")
                or getattr(snapshot, "adaptation_id", None)
                or ""
            )
            or None
        )
        skipped_ids: list[int] = []
        runnable_ids: list[int] = []
        for production_node_id in production_node_ids:
            persisted = by_id[production_node_id]
            self._verify_binding(persisted, production_node_id, state.task_id, variant_id, persisted_type)
            if expected_episode_id:
                self._verify_episode(
                    session,
                    persisted,
                    production_node_id,
                    node.chapter_key,
                    str(payload.get("project_id") or ""),
                    expected_episode_id,
                    expected_adaptation_id,
                )
            if persisted.status == "succeeded":
                skipped_ids.append(production_node_id)
            elif persisted.status in self._RUNNABLE_STATUSES:
                runnable_ids.append(production_node_id)
            else:
                raise ValueError(f"production node {production_node_id} is not retryable: {persisted.status}")
        session.commit()
        for production_node_id in runnable_ids:
            self._execute_and_confirm(state.task_id, production_node_id)
        return {"production_node_ids": list(production_node_ids), "skipped_production_node_ids": skipped_ids}

    @staticmethod
    def _verify_binding(persisted: Any, production_node_id: int, task_id: str, variant_id: str, node_type: str) -> None:
        if persisted.parent_task_id != task_id:
            raise ValueError(f"production node {production_node_id} does not belong to task")
        if persisted.delivery_variant_id != variant_id:
            raise ValueError(f"production node {production_node_id} has a different delivery variant")
        if persisted.node_type != node_type:
            raise ValueError(f"production node {production_node_id} has unexpected type")

    @staticmethod
    def _verify_episode(
        session,
        persisted: Any,
        production_node_id: int,
        chapter_key: str | None,
        project_id: str,
        expected_episode_id: str,
        expected_adaptation_id: str | None,
    ) -> None:
        """The node's episode must be the task's, and must belong to the task's adaptation and chapter."""
        from taletoon.db.models import StoryAdaptationRecord, StoryEpisodeRecord

        key_parts = str(persisted.node_key or "").split(":")
        persisted_episode_id = key_parts[1] if len(key_parts) > 1 else None
        if persisted_episode_id != expected_episode_id:
            raise ValueError(f"production node {production_node_id} has incompatible episode")
        episode = session.query(StoryEpisodeRecord).filter_by(episode_id=expected_episode_id).one_or_none()
        if episode is None or (expected_adaptation_id and episode.adaptation_id != expected_adaptation_id):
            raise ValueError(f"production node {production_node_id} has incompatible chapter")
        adaptation = (
            session.query(StoryAdaptationRecord)
            .filter_by(adaptation_id=episode.adaptation_id, project_id=project_id)
            .one_or_none()
        )
        if adaptation is None or (chapter_key and adaptation.source_id and adaptation.source_id != chapter_key):
            raise ValueError(f"production node {production_node_id} has incompatible chapter")

    def _execute_and_confirm(self, task_id: str, production_node_id: int) -> None:
        """Run one node through the shared executor and require a persisted ``succeeded`` status."""
        from taletoon.db.models import PicturebookProductionNode

        execute = self._runner._execute_production_node
        if "raise_on_failure" in inspect.signature(execute).parameters:
            execute(task_id, production_node_id, raise_on_failure=True)
        else:
            execute(task_id, production_node_id)
        with session_scope(self._runner._database_url) as status_session:
            persisted = status_session.get(PicturebookProductionNode, production_node_id)
            status = str(getattr(persisted, "status", "") or "")
        if status != "succeeded":
            raise RuntimeError(f"persisted production node {production_node_id} did not succeed: {status or 'missing'}")

    def get_existing_asset(self, node: Any, state: Any) -> None:
        return None
