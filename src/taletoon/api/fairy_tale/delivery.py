"""Delivery variants, narration edits and readable downloads."""

from __future__ import annotations

from fastapi import APIRouter, File, Form, Query, Request, UploadFile
from fastapi.responses import Response

from taletoon.api.fairy_tale.common import (
    DeliveryVariantCreateRequest,
    LocalizedSegmentUpdateRequest,
    PageTurnRecomposeRequest,
    _http_400,
    _http_404,
    _http_409,
    _http_422,
)
from taletoon.config import Settings
from taletoon.db.models import (
    FairyTaleVisualVersion,
    PicturebookDeliveryVariant,
    PicturebookProject,
    StoryEpisodeRecord,
)
from taletoon.db.session import session_scope
from taletoon.downloads import deliver
from taletoon.picturebook.repositories import (
    get_picturebook_project,
)
from taletoon.workbench.runner import (
    runner,
)

router = APIRouter()


def _ft():
    """The facade module, looked up at call time so tests can patch names on it."""
    from taletoon.api import fairy_tale_routes

    return fairy_tale_routes


@router.get("/{project_id}/delivery-variants", summary="列出童话漫画交付版本")
def list_delivery_variants(project_id: str) -> dict:
    from taletoon.db.models import PicturebookDeliveryVariant

    with session_scope(Settings().database_url) as session:
        rows = (
            session.query(PicturebookDeliveryVariant)
            .filter_by(project_id=project_id)
            .order_by(PicturebookDeliveryVariant.id.asc())
            .all()
        )
        return {"project_id": project_id, "variants": [_serialize_delivery_variant(row) for row in rows]}


@router.post("/{project_id}/delivery-variants", summary="创建中文童话漫画交付版本")
def create_delivery_variant_route(project_id: str, request: DeliveryVariantCreateRequest) -> dict:
    from taletoon.picturebook.delivery_variants import build_asset_reuse_manifest, create_delivery_variant
    from taletoon.picturebook.production_models import ProductionConfigSnapshot

    try:
        with session_scope(Settings().database_url) as session:
            project = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
            if project is None:
                raise ValueError("项目不存在")
            snapshot = ProductionConfigSnapshot.from_project(project, language="zh", payload=request.config)
            variant = create_delivery_variant(session, project_id, request.base_variant_id, "zh", snapshot)
            manifest = build_asset_reuse_manifest(session, request.base_variant_id, variant.delivery_variant_id)
            return _serialize_delivery_variant(variant) | {"asset_reuse_manifest": manifest}
    except ValueError as exc:
        raise _http_400(str(exc)) from exc


@router.get("/{project_id}/delivery-variants/{variant_id}", summary="查询童话漫画交付版本")
def get_delivery_variant_route(project_id: str, variant_id: str) -> dict:
    from taletoon.db.models import PicturebookDeliveryVariant, PicturebookLocalizedSegment

    with session_scope(Settings().database_url) as session:
        variant = (
            session.query(PicturebookDeliveryVariant)
            .filter_by(project_id=project_id, delivery_variant_id=variant_id)
            .one_or_none()
        )
        if variant is None:
            raise _http_404("交付版本不存在")
        payload = _serialize_delivery_variant(variant)
        payload["segments"] = [
            {
                "segment_id": row.segment_id,
                "source_segment_id": row.source_segment_id,
                "page_id": row.page_id,
                "sequence_no": row.sequence_no,
                "text": row.text,
                "subtitle_text": row.subtitle_text,
                "duration_ms": row.duration_ms,
                "status": row.status,
            }
            for row in session.query(PicturebookLocalizedSegment)
            .filter_by(delivery_variant_id=variant_id)
            .order_by(PicturebookLocalizedSegment.sequence_no.asc())
            .all()
        ]
        return payload


@router.post(
    "/{project_id}/delivery-variants/{variant_id}/recompose",
    summary="复用媒体重新合成童话漫画翻页视频",
)
def recompose_delivery_variant_with_page_turn(
    project_id: str,
    variant_id: str,
    request: PageTurnRecomposeRequest,
) -> dict:
    try:
        return runner.submit_fairy_tale_page_turn_recompose_job(
            project_id=project_id,
            source_english_variant_id=variant_id,
            page_turn=request.page_turn,
            source_chinese_variant_id=request.source_chinese_variant_id,
        )
    except ValueError as exc:
        raise _http_400(str(exc)) from exc


@router.patch("/{project_id}/delivery-variants/{variant_id}/segments/{segment_id}", summary="编辑中文童话漫画台词")
def update_delivery_segment(
    project_id: str, variant_id: str, segment_id: str, request: LocalizedSegmentUpdateRequest
) -> dict:
    from taletoon.picturebook.delivery_variants import update_localized_segment

    try:
        with session_scope(Settings().database_url) as session:
            variant = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
            if variant is None:
                raise ValueError("项目不存在")
            row = update_localized_segment(session, variant_id, segment_id, request.text, request.subtitle_text)
            return {
                "segment_id": row.segment_id,
                "text": row.text,
                "subtitle_text": row.subtitle_text,
                "status": row.status,
            }
    except ValueError as exc:
        raise _http_400(str(exc)) from exc


@router.post("/{project_id}/delivery-variants/{variant_id}/generate-tts", summary="生成交付版本配音")
def generate_delivery_tts(project_id: str, variant_id: str) -> dict:
    try:
        return runner.submit_picturebook_production_job(
            project_id,
            variant_id,
            production_stage="tts",
        )
    except ValueError as exc:
        raise _http_400(str(exc)) from exc


@router.post("/{project_id}/delivery-variants/{variant_id}/compose", summary="合成交付版本视频")
def compose_delivery_variant(project_id: str, variant_id: str) -> dict:
    try:
        return runner.submit_picturebook_production_job(
            project_id,
            variant_id,
            production_stage="compose",
        )
    except ValueError as exc:
        raise _http_400(str(exc)) from exc


def _serialize_delivery_variant(row) -> dict:
    return {
        "delivery_variant_id": row.delivery_variant_id,
        "project_id": row.project_id,
        "base_variant_id": row.base_variant_id,
        "language": row.language,
        "status": row.status,
        "script_version": row.script_version,
        "config_hash": row.config_hash,
        "config_snapshot": row.production_config_snapshot_json,
        "asset_reuse_policy": row.asset_reuse_policy_json,
        "output_manifest": row.output_manifest_json,
    }


@router.get("/{project_id}/readable-delivery", summary="生成并读取可读童话交付包")
def readable_delivery_manifest(project_id: str) -> dict:
    from taletoon.picturebook.readable_delivery import build_readable_delivery_package

    try:
        with session_scope(Settings().database_url) as session:
            package = build_readable_delivery_package(session, project_id)
            payload = dict(package.manifest)
            payload["zip_url"] = f"/picturebooks/{project_id}/readable-delivery.zip"
            delivery_set = dict(payload.get("delivery_set") or {})
            for episode in delivery_set.get("episodes") or []:
                episode_no = episode["episode_no"]
                artifacts = dict(episode.get("artifacts") or {})
                urls = {
                    "english_video": ("en", "plain_video"),
                    "chinese_video": ("zh", "plain_video"),
                    "english_subtitle": ("en", "subtitle"),
                    "chinese_subtitle": ("zh", "subtitle"),
                }
                for artifact_key, (language, kind) in urls.items():
                    if artifact_key in artifacts:
                        episode[f"{artifact_key}_url"] = (
                            f"/picturebooks/{project_id}/readable-delivery/{language}/{kind}?episode_no={episode_no}"
                        )
            for language, data in payload["languages"].items():
                if language == "zh" and data.get("cover"):
                    data["cover_url"] = f"/picturebooks/{project_id}/readable-delivery/zh/cover"
                for episode in data["episodes"]:
                    if episode["ready"]:
                        episode["video_url"] = (
                            f"/picturebooks/{project_id}/readable-delivery/{language}/video?episode_no={episode['episode_no']}"
                        )
                        episode["subtitle_url"] = (
                            f"/picturebooks/{project_id}/readable-delivery/{language}/subtitle?episode_no={episode['episode_no']}"
                        )
            return payload
    except LookupError as exc:
        raise _http_404(str(exc)) from exc


@router.post("/{project_id}/delivery-variants/{variant_id}/narration-revisions/import-srt", summary="导入旁白 SRT 修订")
async def import_narration_revision_srt(
    project_id: str,
    variant_id: str,
    srt_file: UploadFile = File(...),
    speed: float = Form(1.05),
) -> dict:
    from taletoon.picturebook.fairy_tale_intro_package import build_channel_intro_text
    from taletoon.picturebook.narration_revisions import import_chinese_srt_revision
    from taletoon.picturebook.production_repositories import create_revision_delivery_variant

    content = (await srt_file.read()).decode("utf-8-sig")
    try:
        with session_scope(Settings().database_url) as session:
            variant = (
                session.query(PicturebookDeliveryVariant)
                .filter_by(delivery_variant_id=variant_id, project_id=project_id, language="zh")
                .one_or_none()
            )
            if variant is None:
                raise ValueError("中文历史交付版本不存在")
            project = get_picturebook_project(session, project_id)
            if project is None:
                raise ValueError("绘本项目不存在")
            episode = (
                session.query(StoryEpisodeRecord)
                .filter_by(
                    adaptation_id=session.query(FairyTaleVisualVersion.adaptation_id)
                    .filter_by(project_id=project_id, status="approved")
                    .scalar(),
                    status="confirmed",
                    episode_no=1,
                )
                .one_or_none()
            )
            if episode is None:
                raise ValueError("没有可映射的已确认第 1 集")
            revision = import_chinese_srt_revision(
                session,
                project_id=project_id,
                source_delivery_variant_id=variant_id,
                episode_id=episode.episode_id,
                locked_intro=build_channel_intro_text(project.title),
                speed=speed,
                srt_content=content,
            )
            delivery = create_revision_delivery_variant(
                session,
                source_variant_id=variant_id,
                narration_revision_id=revision.narration_revision_id,
            )
            session.commit()
            task = runner.submit_picturebook_production_job(
                project_id=project_id,
                variant_id=delivery.delivery_variant_id,
                episode_no=episode.episode_no,
                production_stage="tts",
            )
            return {
                "narration_revision_id": revision.narration_revision_id,
                "delivery_variant_id": delivery.delivery_variant_id,
                "task": task,
                "status": "queued",
            }
    except UnicodeDecodeError as exc:
        raise _http_400("SRT 必须使用 UTF-8 编码") from exc
    except ValueError as exc:
        raise _http_422(str(exc)) from exc


@router.get("/{project_id}/readable-delivery/{language}/{kind}", summary="下载童话 MP4 或 SRT")
@router.post("/{project_id}/readable-delivery/{language}/{kind}", summary="把童话 MP4 或 SRT 存到 VIDEO_DOWNLOAD_DIR")
def download_readable_delivery_file(
    request: Request,
    project_id: str,
    language: str,
    kind: str,
    episode_no: int = Query(default=1, ge=1),
) -> Response:
    from taletoon.picturebook.readable_delivery import (
        build_readable_delivery_package,
        get_delivery_file,
        story_folder,
    )

    try:
        with session_scope(Settings().database_url) as session:
            package = build_readable_delivery_package(session, project_id)
            path = get_delivery_file(package, language, kind, episode_no)
            folder = story_folder(session, project_id)
    except LookupError as exc:
        raise _http_404(str(exc)) from exc
    except RuntimeError as exc:
        raise _http_409(str(exc)) from exc
    media_type = (
        "video/mp4"
        if kind in {"video", "plain_video", "captioned_video"}
        else "image/jpeg"
        if kind == "cover"
        else "application/x-subrip"
    )
    return deliver(request, path, name=path.name, media_type=media_type, kind="video", subfolder=folder)


@router.get("/{project_id}/readable-delivery.zip", summary="下载童话全部 MP4 和 SRT")
@router.post("/{project_id}/readable-delivery.zip", summary="把童话全部 MP4 和 SRT 存到 VIDEO_DOWNLOAD_DIR")
def download_readable_delivery_zip(request: Request, project_id: str) -> Response:
    from taletoon.picturebook.readable_delivery import (
        build_delivery_zip,
        build_readable_delivery_package,
        story_folder,
    )

    try:
        with session_scope(Settings().database_url) as session:
            package = build_readable_delivery_package(session, project_id)
            zip_path = build_delivery_zip(package)
            folder = story_folder(session, project_id)
    except LookupError as exc:
        raise _http_404(str(exc)) from exc
    except RuntimeError as exc:
        raise _http_409(str(exc)) from exc
    return deliver(request, zip_path, name=zip_path.name, media_type="application/zip", kind="video", subfolder=folder)


__all__ = ["router"]
