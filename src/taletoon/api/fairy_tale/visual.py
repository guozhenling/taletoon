"""Character visual versions and comic page plans."""

from __future__ import annotations

from fastapi import APIRouter, Query

from taletoon.api.fairy_tale.common import (
    CharacterDesignGenerateRequest,
    ComicPageApproveRequest,
    ComicPlanRequest,
    VisualVersionApproveRequest,
    VisualVersionCreateRequest,
    _http_400,
    _http_404,
    _http_409,
    _picturebook_asset_preview_url,
)
from taletoon.config import Settings
from taletoon.db.models import (
    FairyTaleCharacterDesignSheet,
    FairyTaleComicPage,
    FairyTaleComicPanel,
    FairyTaleNarrativeSegment,
    FairyTaleVisualVersion,
    PicturebookAsset,
    PicturebookProject,
)
from taletoon.db.session import session_scope
from taletoon.picturebook.fairy_tale_repositories import (
    get_latest_adaptation,
)

router = APIRouter()


def _ft():
    """The facade module, looked up at call time so tests can patch names on it."""
    from taletoon.api import fairy_tale_routes

    return fairy_tale_routes


def _serialize_visual_version(session, version: FairyTaleVisualVersion) -> dict:
    sheets = session.query(FairyTaleCharacterDesignSheet).filter_by(visual_version_id=version.visual_version_id).all()
    asset_ids = [asset_id for sheet in sheets for asset_id in (sheet.asset_ids_json or {}).values()]
    assets = (
        {
            asset.asset_id: {
                "asset_id": asset.asset_id,
                "path": asset.path,
                "mime_type": asset.mime_type,
                "preview_url": _picturebook_asset_preview_url(asset),
            }
            for asset in session.query(PicturebookAsset).filter(PicturebookAsset.asset_id.in_(asset_ids)).all()
        }
        if asset_ids
        else {}
    )
    return {
        "visual_version_id": version.visual_version_id,
        "adaptation_id": version.adaptation_id,
        "version_no": version.version_no,
        "style_preset": version.style_preset,
        "status": version.status,
        "parent_visual_version_id": version.parent_visual_version_id,
        "design_spec": version.design_spec_json,
        "approved_at": version.approved_at.isoformat() if version.approved_at else None,
        "character_sheets": [
            {
                "sheet_id": sheet.sheet_id,
                "character_id": sheet.character_id,
                "form_key": sheet.form_key,
                "is_recurring": sheet.is_recurring,
                "status": sheet.status,
                "design_spec": sheet.design_spec_json,
                "asset_ids": sheet.asset_ids_json,
                "assets": {view: assets.get(asset_id) for view, asset_id in (sheet.asset_ids_json or {}).items()},
            }
            for sheet in sheets
        ],
    }


def _serialize_comic_page(session, page: FairyTaleComicPage) -> dict:
    panels = (
        session.query(FairyTaleComicPanel)
        .filter_by(comic_page_id=page.comic_page_id)
        .order_by(FairyTaleComicPanel.panel_no)
        .all()
    )
    audit = dict(page.visual_audit_json or {})
    try:
        from taletoon.picturebook.comic_panel_service import resolve_page_character_contract

        character_contract = resolve_page_character_contract(session, page)
    except ValueError:
        character_contract = {
            "required_character_ids": [],
            "forbidden_character_ids": [],
            "legacy": True,
        }
    visual = session.query(FairyTaleVisualVersion).filter_by(visual_version_id=page.visual_version_id).one_or_none()
    assets = (
        session.query(PicturebookAsset)
        .filter_by(project_id=visual.project_id)
        .order_by(
            PicturebookAsset.created_at.desc(),
            PicturebookAsset.id.desc(),
        )
        .all()
        if visual
        else []
    )
    page_assets = [asset for asset in assets if (asset.asset_metadata or {}).get("comic_page_id") == page.comic_page_id]
    raw_asset = next(
        (asset for asset in page_assets if (asset.asset_metadata or {}).get("asset_role") == "raw_image"),
        None,
    )
    rendered_asset = (
        session.query(PicturebookAsset).filter_by(asset_id=page.image_asset_id).one_or_none()
        if page.image_asset_id
        else None
    )

    def asset_summary(asset: PicturebookAsset | None) -> dict:
        if asset is None:
            return {"asset_id": "", "preview_url": "", "width": 0, "height": 0}
        metadata = asset.asset_metadata or {}
        actual = list(metadata.get("actual_size") or [])
        return {
            "asset_id": asset.asset_id,
            "preview_url": _picturebook_asset_preview_url(asset),
            "width": int(actual[0]) if len(actual) > 0 else 0,
            "height": int(actual[1]) if len(actual) > 1 else 0,
            "path": asset.path,
        }

    image_audit = {
        "status": str(audit.get("status") or "legacy_unverified"),
        "code": str(audit.get("code") or ""),
        "message": str(audit.get("message") or audit.get("provider_error") or ""),
    }
    return {
        "comic_page_id": page.comic_page_id,
        "episode_id": page.episode_id,
        "visual_version_id": page.visual_version_id,
        "page_no": page.page_no,
        "layout_template": page.layout_template,
        "canvas_aspect_ratio": page.canvas_aspect_ratio,
        "panel_aspect_ratio": page.panel_aspect_ratio,
        "prompt_asset_id": page.prompt_asset_id,
        "reference_asset_ids": page.reference_asset_ids_json,
        "visual_audit": page.visual_audit_json,
        "status": page.status,
        "image_asset_id": page.image_asset_id,
        "canvas_contract": audit.get("canvas_contract") or {},
        "required_character_ids": list(character_contract.get("required_character_ids") or []),
        "forbidden_character_ids": list(character_contract.get("forbidden_character_ids") or []),
        "reference_set_hash": str(audit.get("reference_set_hash") or ""),
        "raw_image_asset": asset_summary(raw_asset),
        "rendered_image_asset": asset_summary(rendered_asset),
        "image_audit": image_audit,
        "retry_eligible": bool(page.status == "confirmed" and image_audit["status"] == "failed"),
        "panels": [
            {
                "panel_id": panel.panel_id,
                "panel_no": panel.panel_no,
                "crop_rect": panel.crop_rect_json,
                "character_ids": panel.character_ids_json,
                "action": panel.action,
                "state_snapshot": panel.state_snapshot_json,
                "segments": [
                    {
                        "segment_id": segment.segment_id,
                        "segment_no": segment.segment_no,
                        "subtitle_en": segment.subtitle_en,
                        "subtitle_zh": segment.subtitle_zh,
                        "tts_text_en": segment.tts_text_en,
                        "duration_ms": segment.duration_ms,
                        "subtitle_layout": segment.subtitle_layout_json,
                    }
                    for segment in session.query(FairyTaleNarrativeSegment)
                    .filter_by(panel_id=panel.panel_id)
                    .order_by(FairyTaleNarrativeSegment.segment_no)
                    .all()
                ],
            }
            for panel in panels
        ],
    }


@router.post("/{project_id}/visual-versions", summary="创建童话漫画角色视觉版本")
def create_visual_version_endpoint(project_id: str, request: VisualVersionCreateRequest) -> dict:
    from taletoon.picturebook.comic_panel_service import create_visual_version

    with session_scope(Settings().database_url) as session:
        project = (
            session.query(PicturebookProject)
            .filter_by(project_id=project_id, generation_mode="fairy_tale_comic_v2")
            .one_or_none()
        )
        latest = get_latest_adaptation(session, project_id)
        if project is None:
            raise _http_404("童话漫画项目不存在")
        if latest is None or latest.adaptation_id != request.adaptation_id or latest.status != "confirmed":
            raise _http_409("请先确认最新的完整故事和分镜计划")
        version = create_visual_version(
            session,
            project_id=project_id,
            adaptation_id=latest.adaptation_id,
            characters=list(latest.character_bible_json or []),
            style_preset=request.style_preset,
            required_forms=request.required_forms,
        )
        return {"visual_version": _serialize_visual_version(session, version)}


@router.post("/{project_id}/visual-versions/{visual_version_id}/inherit-assets", summary="继承已有角色设定资产")
def inherit_visual_version_assets(project_id: str, visual_version_id: str) -> dict:
    from taletoon.picturebook.comic_panel_service import inherit_character_design_assets

    with session_scope(Settings().database_url) as session:
        version = (
            session.query(FairyTaleVisualVersion)
            .filter_by(visual_version_id=visual_version_id, project_id=project_id)
            .one_or_none()
        )
        if version is None:
            raise _http_404("角色视觉版本不存在")
        if version.status == "approved":
            raise _http_409("已确认的视觉版本不能继承资产")
        copied = inherit_character_design_assets(session, visual_version_id)
        return {"copied_sheets": copied, "visual_version": _serialize_visual_version(session, version)}


@router.get("/{project_id}/visual-versions", summary="读取童话漫画角色视觉版本")
def list_visual_versions(project_id: str) -> dict:
    with session_scope(Settings().database_url) as session:
        versions = (
            session.query(FairyTaleVisualVersion)
            .filter_by(project_id=project_id)
            .order_by(FairyTaleVisualVersion.version_no.desc())
            .all()
        )
        return {"visual_versions": [_serialize_visual_version(session, version) for version in versions]}


@router.post("/{project_id}/visual-versions/{visual_version_id}/generate-designs", summary="生成角色三视图设定图")
def generate_character_designs(
    project_id: str, visual_version_id: str, request: CharacterDesignGenerateRequest
) -> dict:
    from taletoon.picturebook.character_design_service import generate_character_design_sheets

    with session_scope(Settings().database_url) as session:
        try:
            summary = generate_character_design_sheets(
                session,
                project_id=project_id,
                visual_version_id=visual_version_id,
                character_ids=request.character_ids or None,
                regenerate=request.regenerate,
            )
        except ValueError as exc:
            raise _http_409(str(exc)) from exc
        version = (
            session.query(FairyTaleVisualVersion)
            .filter_by(visual_version_id=visual_version_id, project_id=project_id)
            .one_or_none()
        )
        if version is None:
            raise _http_404("角色视觉版本不存在")
        return {"summary": summary, "visual_version": _serialize_visual_version(session, version)}


@router.post("/{project_id}/visual-versions/{visual_version_id}/approve", summary="确认角色视觉设定")
def approve_visual_version_endpoint(
    project_id: str, visual_version_id: str, request: VisualVersionApproveRequest
) -> dict:
    from taletoon.picturebook.comic_panel_service import approve_visual_version

    with session_scope(Settings().database_url) as session:
        version = (
            session.query(FairyTaleVisualVersion)
            .filter_by(visual_version_id=visual_version_id, project_id=project_id)
            .one_or_none()
        )
        if version is None:
            raise _http_404("角色视觉版本不存在")
        if version.adaptation_id != request.adaptation_id:
            raise _http_409("视觉版本不属于当前故事版本")
        try:
            version = approve_visual_version(session, visual_version_id)
        except ValueError as exc:
            raise _http_400(str(exc)) from exc
        return {"visual_version": _serialize_visual_version(session, version)}


@router.post("/{project_id}/comic-page-plan", summary="生成多格漫画页规划")
def create_comic_page_plan(project_id: str, request: ComicPlanRequest) -> dict:
    from taletoon.picturebook.comic_panel_service import create_comic_pages, fill_missing_chinese_subtitles

    with session_scope(Settings().database_url) as session:
        latest = get_latest_adaptation(session, project_id)
        if latest is None or latest.adaptation_id != request.adaptation_id or latest.status != "confirmed":
            raise _http_409("只能为最新确认的故事版本规划漫画页")
        try:

            def translate(frames: list[dict[str, str]]) -> dict:
                result = _ft()._runtime_chat_json(
                    [
                        {"role": "system", "content": "你是儿童故事双语编辑。只输出 JSON。"},
                        {
                            "role": "user",
                            "content": "为每条英文旁白写自然、忠实、适合儿童的中文释义。不得省略，不得保留英文。返回 {items:[{frame_id,subtitle_zh}]}："
                            + str(frames),
                        },
                    ]
                )
                return result if isinstance(result, dict) else {}

            fill_missing_chinese_subtitles(session, adaptation_id=request.adaptation_id, translate=translate)
            pages = create_comic_pages(
                session, adaptation_id=request.adaptation_id, visual_version_id=request.visual_version_id
            )
        except ValueError as exc:
            raise _http_409(str(exc)) from exc
        return {"comic_pages": [_serialize_comic_page(session, page) for page in pages]}


@router.get("/{project_id}/comic-pages", summary="读取多格漫画页规划")
def list_comic_pages(project_id: str, visual_version_id: str = Query(...)) -> dict:
    from taletoon.picturebook.comic_panel_service import canonical_comic_pages

    with session_scope(Settings().database_url) as session:
        pages = (
            session.query(FairyTaleComicPage)
            .join(
                FairyTaleVisualVersion, FairyTaleVisualVersion.visual_version_id == FairyTaleComicPage.visual_version_id
            )
            .filter(
                FairyTaleVisualVersion.project_id == project_id,
                FairyTaleComicPage.visual_version_id == visual_version_id,
            )
            .order_by(FairyTaleComicPage.episode_id, FairyTaleComicPage.page_no)
            .all()
        )
        grouped: dict[str, list[FairyTaleComicPage]] = {}
        for page in pages:
            grouped.setdefault(page.episode_id, []).append(page)
        pages = [page for episode_pages in grouped.values() for page in canonical_comic_pages(episode_pages)]
        return {"comic_pages": [_serialize_comic_page(session, page) for page in pages]}


@router.post("/{project_id}/comic-pages/{comic_page_id}/approve", summary="确认单张漫画页规划")
def approve_comic_page(project_id: str, comic_page_id: str, request: ComicPageApproveRequest) -> dict:
    from taletoon.picturebook.comic_panel_service import confirm_comic_page

    with session_scope(Settings().database_url) as session:
        page = (
            session.query(FairyTaleComicPage)
            .join(
                FairyTaleVisualVersion, FairyTaleVisualVersion.visual_version_id == FairyTaleComicPage.visual_version_id
            )
            .filter(FairyTaleComicPage.comic_page_id == comic_page_id, FairyTaleVisualVersion.project_id == project_id)
            .one_or_none()
        )
        if page is None:
            raise _http_404("漫画页不存在")
        if page.visual_version_id != request.visual_version_id:
            raise _http_409("漫画页不属于当前视觉版本")
        try:
            page = confirm_comic_page(session, comic_page_id)
        except ValueError as exc:
            raise _http_409(str(exc)) from exc
        return {"comic_page": _serialize_comic_page(session, page)}
