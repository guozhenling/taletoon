from __future__ import annotations

from datetime import UTC, datetime
import time
from typing import Any
import uuid

from sqlalchemy.exc import OperationalError

from taletoon.db.base import Base
from taletoon.db.models import PicturebookAsset, PicturebookPage, PicturebookProject, WorkbenchTask, WorkbenchTaskEvent
from taletoon.picturebook.schemas import (
    AssetType,
    ProjectStatus,
)
from taletoon.picturebook.storage import remove_project_dir


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def get_picturebook_project(session, project_id: str) -> PicturebookProject | None:
    return session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()


def archive_picturebook_project(session, project: PicturebookProject) -> PicturebookProject:
    settings = dict(project.settings or {})
    settings.setdefault("status_before_archive", project.status)
    project.settings = settings
    project.status = ProjectStatus.ARCHIVED.value
    project.updated_at = datetime.now(UTC)
    session.flush()
    return project


def restore_picturebook_project(session, project: PicturebookProject) -> PicturebookProject:
    if project.status != ProjectStatus.ARCHIVED.value:
        raise ValueError("项目不是已归档状态")
    settings = dict(project.settings or {})
    previous = settings.pop("status_before_archive", ProjectStatus.DRAFT.value)
    project.settings = settings
    project.status = previous if previous != ProjectStatus.ARCHIVED.value else ProjectStatus.DRAFT.value
    project.updated_at = datetime.now(UTC)
    session.flush()
    return project


def hard_delete_picturebook_project(session, project_id: str, confirmation_title: str) -> None:
    project = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
    if project is None:
        raise LookupError("项目不存在")
    if confirmation_title != project.title:
        raise PermissionError("请输入完整项目标题确认删除")

    task_ids = [
        task.task_id
        for task in session.query(WorkbenchTask).all()
        if str((task.input_payload or {}).get("project_id") or "") == project_id
    ]
    if task_ids:
        session.query(WorkbenchTaskEvent).filter(WorkbenchTaskEvent.task_id.in_(task_ids)).delete(
            synchronize_session=False
        )
    session.query(WorkbenchTask).filter(WorkbenchTask.task_id.in_(task_ids)).delete(synchronize_session=False)
    for mapper in list(Base.registry.mappers):
        model = mapper.class_
        if model is PicturebookProject or not hasattr(model, "project_id"):
            continue
        session.query(model).filter(model.project_id == project_id).delete(synchronize_session=False)
    session.delete(project)
    session.flush()
    remove_project_dir(project_id)


def list_picturebook_pages(session, project_id: str) -> list[PicturebookPage]:
    return (
        session.query(PicturebookPage)
        .filter_by(project_id=project_id)
        .order_by(PicturebookPage.page_no.asc(), PicturebookPage.id.asc())
        .all()
    )


def create_picturebook_asset(
    session,
    *,
    project_id: str,
    asset_type: AssetType | str,
    path: str,
    page_id: str | None = None,
    mime_type: str = "application/octet-stream",
    provider: str | None = None,
    model_name: str | None = None,
    prompt: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> PicturebookAsset:
    for attempt in range(3):
        row = PicturebookAsset(
            asset_id=_id("pa"),
            project_id=project_id,
            page_id=page_id,
            asset_type=asset_type.value if isinstance(asset_type, AssetType) else asset_type,
            path=path,
            mime_type=mime_type,
            provider=provider,
            model_name=model_name,
            prompt=prompt,
            asset_metadata=metadata or {},
        )
        session.add(row)
        try:
            session.flush()
            return row
        except OperationalError as exc:
            message = str(exc).lower()
            if session.get_bind().dialect.name != "sqlite" or "database is locked" not in message or attempt == 2:
                raise
            session.rollback()
            time.sleep(0.2 * (attempt + 1))
    raise RuntimeError("asset persistence retry exhausted")
