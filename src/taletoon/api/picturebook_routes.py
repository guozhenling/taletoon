from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse

from taletoon.api.pages.picturebooks_page import render_picturebooks_page
from taletoon.config import Settings
from taletoon.db.session import session_scope
from taletoon.picturebook.configuration import validate_mode_payload
from taletoon.picturebook.fairy_tale_quality import validate_fairy_tale_structure
from taletoon.picturebook.plan_identity import build_plan_hash
from taletoon.picturebook.planner import build_picturebook_plan
from taletoon.picturebook.quality import run_project_quality_checks
from taletoon.picturebook.repositories import (
    archive_picturebook_project,
    create_picturebook_project,
    get_picturebook_page,
    get_picturebook_project,
    list_picturebook_assets,
    list_picturebook_pages,
    list_picturebook_projects,
    replace_picturebook_pages,
    serialize_asset,
    serialize_page,
    serialize_project,
    update_picturebook_page,
    update_picturebook_project,
)
from taletoon.picturebook.schemas import (
    PicturebookCreateRequest,
    PicturebookPageUpdateRequest,
    PicturebookPlanRequest,
    PicturebookUpdateRequest,
)
from taletoon.picturebook.source_adapters import (
    list_available_local_video_templates,
    load_local_video_template,
    load_local_video_templates,
)
from taletoon.picturebook.storage import get_project_dir
from taletoon.picturebook.story_aggregator import aggregate_story_sources
from taletoon.picturebook.story_library import get_story_template, get_story_templates, validate_story_blueprint

router = APIRouter(prefix="/picturebooks", tags=["picturebooks"])


def _http_400(detail: str) -> HTTPException:
    return HTTPException(status_code=400, detail=detail)


def _build_project_sources(session, project) -> dict:
    report_ids = list(getattr(project, "source_report_ids", None) or [])
    primary_report_id = getattr(project, "primary_source_report_id", None)
    if not report_ids:
        return {"reports": [], "aggregated": {}}
    reports = load_local_video_templates(session, report_ids)
    return {
        "reports": reports,
        "aggregated": aggregate_story_sources(reports, primary_report_id),
    }


def _payload(session, project_id: str) -> dict:
    project = get_picturebook_project(session, project_id)
    if project is None or project.status == "archived":
        raise HTTPException(status_code=404, detail="绘本项目不存在。")
    return {
        "project": serialize_project(project),
        "pages": [serialize_page(page) for page in list_picturebook_pages(session, project_id)],
        "assets": [serialize_asset(asset) for asset in list_picturebook_assets(session, project_id)],
    }


def _build_story_preview(project, request: PicturebookPlanRequest) -> dict:
    if request.generation_mode != "story_narrative_v1":
        raise _http_400("故事预览只支持连续故事模式")
    if not request.story_template_id and not request.custom_story_brief:
        raise _http_400("故事预览需要选择内置童话模板或填写自定义故事")
    try:
        plan = build_picturebook_plan(request)
    except ValueError as exc:
        raise _http_400(str(exc)) from exc
    issues = validate_fairy_tale_structure(plan)
    plan_payload = plan.model_dump()
    plan_hash = build_plan_hash(plan_payload)
    return {
        "project_id": project.project_id,
        "story_template_id": request.story_template_id or "custom_story",
        "story_plan_version": "v1",
        "plan_hash": plan_hash,
        "age_range": request.age_range,
        "story_adaptation": plan.safety_rules.get("age_adaptation", {}),
        "pages": [page.model_dump() for page in plan.pages],
        "quality": {"blocking": any(item["severity"] == "error" for item in issues), "issues": issues},
        "assets": [],
    }


@router.get("/view", response_class=HTMLResponse, summary="绘本短视频工作台页面")
def picturebooks_view() -> HTMLResponse:
    return HTMLResponse(render_picturebooks_page({}))


@router.get("", summary="查询绘本短视频项目")
def list_projects(limit: int = 20, offset: int = 0, generation_mode: str | None = None) -> dict:
    with session_scope(Settings().database_url) as session:
        modes = [item.strip() for item in (generation_mode or "").split(",") if item.strip()]
        rows = list_picturebook_projects(
            session, limit=max(1, min(limit, 100)), offset=max(0, offset), generation_modes=modes or None
        )
        return {"projects": [serialize_project(row) for row in rows]}


@router.post("", summary="创建绘本短视频项目")
def create_project(request: PicturebookCreateRequest) -> dict:
    try:
        validate_mode_payload(request.generation_mode, request.model_dump(exclude_none=True), strict_required=False)
    except ValueError as exc:
        raise _http_400(str(exc)) from exc
    with session_scope(Settings().database_url) as session:
        project = create_picturebook_project(session, request)
        get_project_dir(project.project_id)
        return _payload(session, project.project_id)


@router.get("/sources/local-video", summary="列出可用的本地视频分析报告")
def list_local_video_sources(limit: int = 20, offset: int = 0) -> dict:
    with session_scope(Settings().database_url) as session:
        return {
            "limit": max(1, min(limit, 100)),
            "offset": max(0, offset),
            **list_available_local_video_templates(
                session,
                limit=max(1, min(limit, 100)),
                offset=max(0, offset),
            ),
        }


@router.get("/story-templates", summary="列出内置童话故事模板")
def list_story_templates() -> dict:
    return {
        "templates": [
            {
                **template.model_dump(exclude={"required_beats", "optional_beats", "characters"}),
                "character_count": len(template.characters),
                "required_beat_count": len(template.required_beats),
                "validation_issues": validate_story_blueprint(template),
            }
            for template in get_story_templates()
        ]
    }


@router.get("/story-templates/{story_id}", summary="查看童话故事模板详情")
def get_story_template_detail(story_id: str) -> dict:
    try:
        template = get_story_template(story_id)
    except ValueError as exc:
        raise _http_400(str(exc)) from exc
    return {"template": template.model_dump(), "validation_issues": validate_story_blueprint(template)}


@router.post("/story-preview", summary="预览童话绘本故事分页")
def story_preview(request: PicturebookPlanRequest) -> dict:
    if not request.story_template_id and not request.custom_story_brief:
        raise _http_400("story-preview 需要 story_template_id 或 custom_story_brief")
    try:
        plan = build_picturebook_plan(request)
    except ValueError as exc:
        raise _http_400(str(exc)) from exc
    issues = validate_fairy_tale_structure(plan)
    return {
        "story_template_id": request.story_template_id or "custom_story",
        "age_range": request.age_range,
        "pages": [page.model_dump() for page in plan.pages],
        "quality": {"blocking": any(item["severity"] == "error" for item in issues), "issues": issues},
    }


@router.post("/{project_id}/story-preview", summary="保存项目童话故事预览")
def save_project_story_preview(project_id: str, request: PicturebookPlanRequest) -> dict:
    with session_scope(Settings().database_url) as session:
        project = get_picturebook_project(session, project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="绘本项目不存在。")
        preview = _build_story_preview(project, request)
        project.story_template_id = request.story_template_id
        project.story_template_version = "v1"
        project.story_plan_version = preview["story_plan_version"]
        project.story_plan_hash = preview["plan_hash"]
        project.story_adaptation_json = preview["story_adaptation"]
        project.settings = dict(project.settings or {}, story_preview=preview)
        session.flush()
        return preview


@router.get("/{project_id}/story-preview", summary="查看项目最近一次童话故事预览")
def get_project_story_preview(project_id: str) -> dict:
    with session_scope(Settings().database_url) as session:
        project = get_picturebook_project(session, project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="绘本项目不存在。")
        preview = (project.settings or {}).get("story_preview")
        if not isinstance(preview, dict):
            raise HTTPException(status_code=404, detail="项目还没有故事预览。")
        return preview


@router.get("/{project_id}", summary="查看绘本短视频项目详情")
def get_project(project_id: str) -> dict:
    with session_scope(Settings().database_url) as session:
        return _payload(session, project_id)


@router.patch("/{project_id}", summary="更新绘本短视频项目")
def update_project(project_id: str, request: PicturebookUpdateRequest) -> dict:
    with session_scope(Settings().database_url) as session:
        project = get_picturebook_project(session, project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="绘本项目不存在。")
        update_picturebook_project(session, project, request.model_dump(exclude_unset=True))
        return _payload(session, project_id)


@router.delete("/{project_id}", summary="归档绘本短视频项目")
def delete_project(project_id: str) -> dict:
    with session_scope(Settings().database_url) as session:
        project = get_picturebook_project(session, project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="绘本项目不存在。")
        archive_picturebook_project(session, project)
        return {"ok": True, "project_id": project_id}


@router.post("/{project_id}/plan", summary="生成绘本分页脚本与 Prompt")
def plan_project(project_id: str, request: PicturebookPlanRequest) -> dict:
    try:
        validate_mode_payload(request.generation_mode, request.model_dump(exclude_none=True), strict_required=False)
    except ValueError as exc:
        raise _http_400(str(exc)) from exc
    with session_scope(Settings().database_url) as session:
        project = get_picturebook_project(session, project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="绘本项目不存在。")
        try:
            if request.source_local_video_run_ids:
                source_reports = load_local_video_templates(session, request.source_local_video_run_ids)
                source_reference = aggregate_story_sources(source_reports, request.primary_source_local_video_run_id)
            else:
                source_reports = []
                source_reference = {}
                source_asset = load_local_video_template(session, request.source_local_video_run_id)
                if source_asset:
                    source_reference = source_asset
            plan = build_picturebook_plan(request, source_asset=source_reference)
        except ValueError as exc:
            raise _http_400(str(exc)) from exc
        plan_hash = build_plan_hash(plan.model_dump())
        previous_version = str(getattr(project, "story_plan_version", None) or "v0")
        try:
            version_number = int(previous_version.lstrip("v")) + 1
        except ValueError:
            version_number = 1
        if request.generation_mode == "story_narrative_v1" and request.primary_learning_word:
            project.target_word = request.primary_learning_word
        elif request.generation_mode == "simple_theme_v1":
            project.target_word = request.primary_learning_word or (
                request.target_vocabulary[0] if request.target_vocabulary else request.target_word
            )
        else:
            project.target_word = request.target_word
        project.target_word_cn = request.target_word_cn
        project.age_range = request.age_range
        project.template_id = request.template_id
        project.generation_mode = request.generation_mode
        project.story_template_id = request.story_template_id
        project.story_template_version = "v1" if request.story_template_id else None
        project.story_plan_version = f"v{version_number}"
        project.story_plan_hash = plan_hash
        project.story_adaptation_json = dict(plan.safety_rules.get("age_adaptation") or {})
        project.source_report_ids = list(request.source_local_video_run_ids)
        project.primary_source_report_id = request.primary_source_local_video_run_id
        project.story_brief = {
            "topic_name": request.topic_name,
            "topic_brief": request.topic_brief,
            "primary_learning_word": request.primary_learning_word,
            "target_vocabulary": request.target_vocabulary,
            "target_duration_seconds": request.target_duration_seconds,
        }
        project.continuity_bible = {
            "generation_mode": request.generation_mode,
            "page_count": len(plan.pages),
            "source_report_ids": list(request.source_local_video_run_ids),
        }
        project.character_bible = plan.character_bible
        project.style_bible = plan.style_bible
        project.safety_rules = plan.safety_rules
        project.settings = dict(
            project.settings or {},
            bgm_prompt=plan.bgm_prompt,
            voice_prompt=plan.voice_prompt,
            negative_prompt=plan.negative_prompt,
            page_count=request.page_count,
            subtitle_style=request.subtitle_style,
            story_template_id=request.story_template_id,
            learning_pattern=request.learning_pattern,
            learning_vocabulary=request.learning_vocabulary,
            story_plan_version=project.story_plan_version,
            story_plan_hash=plan_hash,
        )
        replace_picturebook_pages(session, project, plan.pages)
        payload = _payload(session, project_id)
        payload["sources"] = {
            "reports": source_reports,
            "aggregated": source_reference if request.source_local_video_run_ids else {},
        }
        return payload


@router.get("/{project_id}/sources", summary="查看绘本项目来源与聚合摘要")
def get_project_sources(project_id: str) -> dict:
    with session_scope(Settings().database_url) as session:
        project = get_picturebook_project(session, project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="绘本项目不存在。")
        try:
            sources = _build_project_sources(session, project)
        except ValueError as exc:
            raise _http_400(str(exc)) from exc
        return {"project_id": project_id, **sources}


@router.get("/{project_id}/quality", summary="查看绘本项目质量检查")
def get_project_quality(project_id: str) -> dict:
    with session_scope(Settings().database_url) as session:
        project = get_picturebook_project(session, project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="绘本项目不存在。")
        return run_project_quality_checks(session, project_id)


@router.patch("/{project_id}/pages/{page_id}", summary="编辑单页脚本与 Prompt")
def update_page(project_id: str, page_id: str, request: PicturebookPageUpdateRequest) -> dict:
    with session_scope(Settings().database_url) as session:
        page = get_picturebook_page(session, page_id)
        if page is None or page.project_id != project_id:
            raise HTTPException(status_code=404, detail="绘本分页不存在。")
        update_picturebook_page(session, page, request.model_dump(exclude_unset=True))
        return _payload(session, project_id)


@router.get("/{project_id}/report", response_class=PlainTextResponse, summary="查看绘本报告")
def get_report(project_id: str) -> PlainTextResponse:
    with session_scope(Settings().database_url) as session:
        project = get_picturebook_project(session, project_id)
        if project is None or not project.report_path:
            raise HTTPException(status_code=404, detail="绘本报告还没有生成。")
        path = Path(project.report_path)
    if not path.exists():
        raise HTTPException(status_code=404, detail="绘本报告文件不存在。")
    return PlainTextResponse(path.read_text(encoding="utf-8"))


@router.get("/{project_id}/video/download", summary="下载绘本短视频")
def download_video(project_id: str) -> FileResponse:
    with session_scope(Settings().database_url) as session:
        project = get_picturebook_project(session, project_id)
        if project is None or not project.final_video_path:
            raise HTTPException(status_code=404, detail="绘本短视频还没有生成。")
        path = Path(project.final_video_path)
    if not path.exists():
        raise HTTPException(status_code=404, detail="绘本短视频文件不存在。")
    return FileResponse(path, media_type="video/mp4", filename=path.name)


@router.get("/{project_id}/assets/download", summary="下载绘本资产包")
def download_assets(project_id: str) -> FileResponse:
    with session_scope(Settings().database_url) as session:
        project = get_picturebook_project(session, project_id)
        if project is None or not project.asset_bundle_path:
            raise HTTPException(status_code=404, detail="绘本资产包还没有生成。")
        path = Path(project.asset_bundle_path)
    if not path.exists():
        raise HTTPException(status_code=404, detail="绘本资产包文件不存在。")
    return FileResponse(path, media_type="application/zip", filename=path.name)
