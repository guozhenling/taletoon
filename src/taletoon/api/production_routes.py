"""Production view API and pages: one payload per production, one list for the task center.

``GET /picturebooks/productions/{task_id}`` is the only thing the production
page polls. ``POST .../continue`` is the one recovery verb a person needs: it
retries the failed steps if there are any, otherwise resumes a paused run.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse

from taletoon.config import Settings
from taletoon.db.models import PicturebookProductionNode, WorkbenchTask
from taletoon.db.session import session_scope
from taletoon.picturebook import page_review_decisions
from taletoon.picturebook.production_view import PRODUCTION_TASK_TYPE, build_production_view, rejected_page_node
from taletoon.workbench.runner import runner
from taletoon.workbench.task_summaries import list_task_summaries

router = APIRouter(tags=["production-view"])


def _view(task_id: str) -> dict:
    with session_scope(Settings().database_url) as session:
        try:
            return build_production_view(session, task_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/picturebooks/productions/{task_id}", summary="制作视图：状态、阶段、问题与交付")
def production_view(task_id: str) -> dict:
    return _view(task_id)


@router.post("/picturebooks/productions/{task_id}/continue", summary="从中断处继续制作")
def continue_production(task_id: str) -> dict:
    with session_scope(Settings().database_url) as session:
        task = session.query(WorkbenchTask).filter_by(task_id=task_id).one_or_none()
        if task is None or task.task_type != PRODUCTION_TASK_TYPE:
            raise HTTPException(status_code=404, detail="制作任务不存在")
        has_failed_steps = (
            session.query(PicturebookProductionNode)
            .filter(
                PicturebookProductionNode.parent_task_id == task_id,
                PicturebookProductionNode.status.in_(["retryable_failed", "blocked"]),
            )
            .count()
            > 0
        )
    try:
        if has_failed_steps:
            runner.retry_picturebook_production_job(task_id)
        else:
            runner.resume_picturebook_production_job(task_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _view(task_id)


def _waiting_script_task(session, task_id: str) -> WorkbenchTask:
    from taletoon.picturebook.script_review import confirmation_pending

    task = session.query(WorkbenchTask).filter_by(task_id=task_id).one_or_none()
    if task is None or task.task_type != PRODUCTION_TASK_TYPE:
        raise HTTPException(status_code=404, detail="制作任务不存在")
    if not confirmation_pending(dict(task.input_payload or {})):
        raise HTTPException(status_code=409, detail="这次制作没有在等剧本确认")
    return task


@router.post("/picturebooks/productions/{task_id}/script/confirm", summary="确认剧本，开始画图")
def confirm_script(task_id: str) -> dict:
    from datetime import UTC, datetime

    from taletoon.db.row_lock import merge_json
    from taletoon.db.workbench_repositories import append_workbench_task_event

    with session_scope(Settings().database_url) as session:
        _waiting_script_task(session, task_id)
        merge_json(
            session,
            WorkbenchTask,
            "input_payload",
            {"script_confirmed_at": datetime.now(UTC).isoformat()},
            task_id=task_id,
        )
        append_workbench_task_event(session, task_id, "info", "story_plan", "剧本已确认，开始画图", {})
    runner.retry_picturebook_production_job(task_id)
    return _view(task_id)


@router.post("/picturebooks/productions/{task_id}/script/regenerate", summary="重新生成剧本")
def regenerate_script(task_id: str) -> dict:
    from taletoon.db.models import StoryAdaptationRecord
    from taletoon.db.workbench_repositories import append_workbench_task_event

    with session_scope(Settings().database_url) as session:
        task = _waiting_script_task(session, task_id)
        project_id = str((task.input_payload or {}).get("project_id") or "")
        # Retiring the current plan makes the next run plan the story again.
        session.query(StoryAdaptationRecord).filter_by(project_id=project_id, is_current=True).update(
            {"is_current": False}, synchronize_session=False
        )
        append_workbench_task_event(session, task_id, "info", "story_plan", "重新生成剧本", {})
    runner.retry_picturebook_production_job(task_id)
    return _view(task_id)


def _rejected_page(task_id: str):
    with session_scope(Settings().database_url) as session:
        task = session.query(WorkbenchTask).filter_by(task_id=task_id).one_or_none()
        if task is None or task.task_type != PRODUCTION_TASK_TYPE:
            raise HTTPException(status_code=404, detail="制作任务不存在")
        nodes = session.query(PicturebookProductionNode).filter_by(parent_task_id=task_id).all()
        node, decision = rejected_page_node(task, nodes)
        if node is None:
            raise HTTPException(status_code=409, detail="没有等待你决定的漫画页")
        return str(task.input_payload.get("project_id")), node.id, node.idempotency_key, decision


@router.get("/picturebooks/productions/{task_id}/pages/{node_id}/rejected-image", summary="审核未通过的那张漫画页")
def rejected_page_image(task_id: str, node_id: int) -> FileResponse:
    _project_id, found_id, _key, decision = _rejected_page(task_id)
    if found_id != node_id:
        raise HTTPException(status_code=404, detail="这张图已经不在了")
    return FileResponse(decision["image_path"], media_type="image/png")


@router.post("/picturebooks/productions/{task_id}/pages/accept", summary="这张可以：采用审核未通过的漫画页")
def accept_rejected_page(task_id: str) -> dict:
    project_id, _node_id, key, _decision = _rejected_page(task_id)
    page_review_decisions.accept(project_id, key)
    runner.retry_picturebook_production_job(task_id)
    return _view(task_id)


@router.post("/picturebooks/productions/{task_id}/pages/redraw", summary="重画审核未通过的漫画页")
def redraw_rejected_page(task_id: str) -> dict:
    project_id, _node_id, key, _decision = _rejected_page(task_id)
    page_review_decisions.discard(project_id, key)
    runner.retry_picturebook_production_job(task_id)
    return _view(task_id)


@router.post("/picturebooks/productions/{task_id}/pause", summary="暂停制作")
def pause_production(task_id: str) -> dict:
    if runner.pause_picturebook_production_job(task_id) is None:
        raise HTTPException(status_code=404, detail="制作任务不存在")
    return _view(task_id)


@router.post("/picturebooks/productions/{task_id}/cancel", summary="取消制作")
def cancel_production(task_id: str) -> dict:
    if runner.cancel_picturebook_production_job(task_id) is None:
        raise HTTPException(status_code=404, detail="制作任务不存在")
    return _view(task_id)


@router.get("/picturebooks/productions/{task_id}/view", response_class=HTMLResponse, summary="制作页")
def production_page(task_id: str) -> HTMLResponse:
    from taletoon.api.pages.production_page import render_production_page

    return HTMLResponse(render_production_page({"task_id": task_id}))


@router.get("/workbench/task-summaries", summary="任务中心：按需要处理 / 进行中 / 历史分组")
def task_summaries(limit: int = Query(default=60, ge=1, le=200)) -> dict:
    with session_scope(Settings().database_url) as session:
        return list_task_summaries(session, limit=limit)
