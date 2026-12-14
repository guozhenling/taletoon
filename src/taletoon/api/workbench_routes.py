"""Workbench task API: submit character-design tasks and observe any task."""

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, field_validator

from taletoon.workbench.runner import runner

router = APIRouter(prefix="/workbench", tags=["workbench"])


class CharacterDesignTaskRequest(BaseModel):
    project_id: str
    adaptation_id: str
    visual_version_id: str
    character_ids: list[str] = Field(default_factory=list)
    sheet_ids: list[str] = Field(default_factory=list)
    regenerate: bool = False

    @field_validator("project_id", "adaptation_id", "visual_version_id")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("字段不能为空")
        return cleaned


@router.post("/tasks/fairy-tale-character-designs", summary="提交童话漫画角色设定板生成任务")
def submit_fairy_tale_character_designs(request: CharacterDesignTaskRequest) -> dict:
    try:
        return runner.submit_fairy_tale_character_designs(**request.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/tasks", summary="列出最近任务")
def list_recent_tasks(limit: int = Query(default=20, ge=1, le=100)) -> dict:
    return {"tasks": runner.list_recent_tasks(limit=limit)}


@router.get("/tasks/latest", summary="查询最近任务")
def get_latest_task() -> dict:
    task = runner.get_latest_task()
    if task is None:
        return {"task": None}
    return {"task": task}


@router.get("/tasks/{task_id}", summary="查询任务详情")
def get_task(task_id: str) -> dict:
    task = runner.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在。")
    return task


@router.get("/tasks/{task_id}/events", summary="查询任务事件流")
def get_task_events(task_id: str, after_event_id: int | None = None) -> dict:
    events = runner.get_task_events(task_id, after_event_id=after_event_id)
    if events is None:
        raise HTTPException(status_code=404, detail="任务不存在。")
    return {"task_id": task_id, "events": events}
