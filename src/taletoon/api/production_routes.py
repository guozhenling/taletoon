"""Production view API and pages: one payload per production, one list for the task center.

``GET /picturebooks/productions/{task_id}`` is the only thing the production
page polls. ``POST .../continue`` is the one recovery verb a person needs: it
retries the failed steps if there are any, otherwise resumes a paused run.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import HTMLResponse

from taletoon.config import Settings
from taletoon.db.models import PicturebookProductionNode, WorkbenchTask
from taletoon.db.session import session_scope
from taletoon.picturebook.production_view import PRODUCTION_TASK_TYPE, build_production_view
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
