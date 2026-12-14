"""Fairy-tale comic episode pipeline, single-page retry and character design sheets."""

from __future__ import annotations

from datetime import UTC, datetime

from taletoon.db.session import session_scope
from taletoon.db.workbench_repositories import (
    append_workbench_task_event,
    update_workbench_task,
)
from taletoon.picturebook.story_tasks import (
    build_picturebook_event_details,
)
from taletoon.workbench import picturebook_support
from taletoon.workbench.errors import PicturebookStageError
from taletoon.workbench.task_store import (
    STAGE_ANALYZING,
    STAGE_COMPLETED,
    _mark_running,
    _task_event_details,
)


class ComicTasksMixin:
    """Fairy-tale comic episode pipeline, single-page retry and character design sheets."""

    def submit_fairy_tale_character_designs(
        self,
        *,
        project_id: str,
        adaptation_id: str,
        visual_version_id: str,
        character_ids: list[str] | None = None,
        sheet_ids: list[str] | None = None,
        regenerate: bool = False,
    ) -> dict:
        """Queue character turnaround-sheet generation so progress is observable."""
        from taletoon.db.models import FairyTaleVisualVersion
        from taletoon.picturebook.fairy_tale_repositories import get_latest_adaptation

        with session_scope(self._database_url) as session:
            latest = get_latest_adaptation(session, project_id)
            if latest is None or latest.adaptation_id != adaptation_id or latest.status != "confirmed":
                raise ValueError("请先确认最新的完整故事和分镜计划")
            visual = (
                session.query(FairyTaleVisualVersion)
                .filter_by(
                    visual_version_id=visual_version_id,
                    project_id=project_id,
                    adaptation_id=adaptation_id,
                )
                .one_or_none()
            )
            if visual is None:
                raise ValueError("角色视觉版本不存在")
            if visual.status == "approved":
                raise ValueError("角色视觉版本已确认，不能原地重生设定板")
        return self._submit(
            task_type="fairy_tale_character_designs",
            input_payload={
                "project_id": project_id,
                "adaptation_id": adaptation_id,
                "visual_version_id": visual_version_id,
                "character_ids": character_ids or [],
                "sheet_ids": sheet_ids or [],
                "regenerate": regenerate,
            },
            input_summary={
                "project_id": project_id,
                "adaptation_id": adaptation_id,
                "visual_version_id": visual_version_id,
            },
            worker=self._run_fairy_tale_character_designs,
            worker_kwargs={
                "project_id": project_id,
                "adaptation_id": adaptation_id,
                "visual_version_id": visual_version_id,
                "character_ids": character_ids,
                "sheet_ids": sheet_ids,
                "regenerate": regenerate,
            },
            kickoff_message="任务已创建，等待重新生成角色三视图设定板"
            if regenerate
            else "任务已创建，等待生成角色三视图设定板",
            kickoff_details=build_picturebook_event_details(
                project_id=project_id,
                generation_mode="fairy_tale_comic_v2",
                extra={"adaptation_id": adaptation_id, "visual_version_id": visual_version_id},
            ),
        )

    def _run_fairy_tale_character_designs(
        self,
        task_id: str,
        *,
        project_id: str,
        adaptation_id: str,
        visual_version_id: str,
        character_ids: list[str] | None,
        sheet_ids: list[str] | None,
        regenerate: bool,
    ) -> None:
        from taletoon.picturebook.character_design_service import generate_character_design_sheets

        with session_scope(self._database_url) as session:
            progress = self._make_progress(
                session,
                task_id,
                base_details=build_picturebook_event_details(
                    project_id=project_id,
                    generation_mode="fairy_tale_comic_v2",
                    extra={"adaptation_id": adaptation_id, "visual_version_id": visual_version_id},
                ),
            )
            _mark_running(session, task_id)
            picturebook_support._validate_picturebook_project_ready(session, project_id, require_image_model=True)
            progress(STAGE_ANALYZING, "info", "正在生成角色三视图设定板", {"visual_version_id": visual_version_id})
            summary = generate_character_design_sheets(
                session,
                project_id=project_id,
                visual_version_id=visual_version_id,
                character_ids=character_ids,
                sheet_ids=sheet_ids,
                regenerate=regenerate,
            )
            if summary["failed_sheets"]:
                details = summary.get("failed_sheet_details") or []
                reason = ""
                if details:
                    labels = [
                        f"{item.get('character_id')}/{item.get('form_key')}：{item.get('error_type')} {item.get('error_detail')}"
                        for item in details[:3]
                    ]
                    reason = "失败原因：" + "；".join(labels)
                raise PicturebookStageError(
                    f"角色设定图生成失败：成功 {summary['generated']}，"
                    f"失败 {len(summary['failed_sheets'])}，跳过 {summary['skipped']}。"
                    f"{reason}"
                )
            session.commit()
        summary.update(
            {
                "project_id": project_id,
                "adaptation_id": adaptation_id,
                "visual_version_id": visual_version_id,
            }
        )
        self._record_success_character_designs(task_id, summary)

    def _record_success_character_designs(self, task_id: str, summary: dict) -> None:
        with session_scope(self._database_url) as session:
            update_workbench_task(
                session,
                task_id,
                status="succeeded",
                stage=STAGE_COMPLETED,
                progress_message=(
                    f"角色设定板已生成：生成 {summary.get('generated', 0)}，跳过 {summary.get('skipped', 0)}"
                ),
                result_payload=summary,
                finished_at=datetime.now(UTC),
            )
            append_workbench_task_event(
                session,
                task_id,
                level="success",
                stage=STAGE_COMPLETED,
                message=(f"角色设定板生成完成：生成 {summary.get('generated', 0)} · 跳过 {summary.get('skipped', 0)}"),
                details=_task_event_details(session, task_id, dict(summary)),
            )
