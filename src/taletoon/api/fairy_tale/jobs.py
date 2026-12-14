"""Production job control (submit, pause, resume, cancel, retry)."""

from __future__ import annotations

from fastapi import APIRouter

from taletoon.api.fairy_tale.common import (
    ProductionJobRequest,
    _http_400,
    _http_404,
    _http_409,
)
from taletoon.config import Settings
from taletoon.db.models import (
    PicturebookProject,
)
from taletoon.db.session import session_scope
from taletoon.workbench.runner import (
    runner,
)

router = APIRouter()


def _ft():
    """The facade module, looked up at call time so tests can patch names on it."""
    from taletoon.api import fairy_tale_routes

    return fairy_tale_routes


def _production_task_for_project(project_id: str, task_id: str) -> dict:
    task = runner.get_task(task_id)
    if task is None:
        raise _http_404("生产任务不存在")
    input_summary = task.get("input_summary") or {}
    if str(input_summary.get("project_id") or "") != project_id:
        raise _http_404("生产任务不存在")
    return task


@router.post("/{project_id}/production-jobs", summary="提交童话漫画自动生产任务")
def create_production_job(project_id: str, request: ProductionJobRequest) -> dict:
    from taletoon.picturebook.production_models import ProductionConfigSnapshot
    from taletoon.picturebook.production_repositories import create_delivery_variant as persist_variant
    from taletoon.picturebook.production_repositories import get_delivery_variant

    try:
        with session_scope(Settings().database_url) as session:
            project = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
            if project is None:
                raise ValueError("项目不存在")
            if request.variant_id:
                variant = get_delivery_variant(session, request.variant_id)
                if variant is None or variant.project_id != project_id:
                    raise ValueError("交付版本不存在或不属于该项目")
            else:
                snapshot = ProductionConfigSnapshot.from_project(project, language="en", payload=request.config)
                variant = persist_variant(session, project_id, None, "en", snapshot)
            variant_id = variant.delivery_variant_id
        return runner.submit_picturebook_production_job(project_id, variant_id, request.episode_no)
    except ValueError as exc:
        raise _http_400(str(exc)) from exc


@router.get("/{project_id}/production-jobs/{job_id}", summary="查询童话漫画生产任务")
def get_production_job(project_id: str, job_id: str) -> dict:
    return _production_task_for_project(project_id, job_id)


@router.post("/{project_id}/production-jobs/{job_id}/pause", summary="暂停童话漫画生产任务")
def pause_production_job(project_id: str, job_id: str) -> dict:
    _production_task_for_project(project_id, job_id)
    result = runner.pause_picturebook_production_job(job_id)
    if result is None:
        raise _http_404("生产任务不存在")
    return result


@router.post("/{project_id}/production-jobs/{job_id}/resume", summary="恢复童话漫画生产任务")
def resume_production_job(project_id: str, job_id: str) -> dict:
    _production_task_for_project(project_id, job_id)
    try:
        result = runner.resume_picturebook_production_job(job_id)
    except ValueError as exc:
        raise _http_409(str(exc)) from exc
    return result or _http_404("生产任务不存在")


@router.post("/{project_id}/production-jobs/{job_id}/cancel", summary="取消童话漫画生产任务")
def cancel_production_job(project_id: str, job_id: str) -> dict:
    _production_task_for_project(project_id, job_id)
    result = runner.cancel_picturebook_production_job(job_id)
    if result is None:
        raise _http_404("生产任务不存在")
    return result


@router.post("/{project_id}/production-jobs/{job_id}/retry-failed", summary="重试童话漫画失败节点")
def retry_failed_production_job(project_id: str, job_id: str) -> dict:
    _production_task_for_project(project_id, job_id)
    try:
        result = runner.retry_picturebook_production_job(job_id)
    except ValueError as exc:
        raise _http_409(str(exc)) from exc
    return result or _http_404("生产任务不存在")
