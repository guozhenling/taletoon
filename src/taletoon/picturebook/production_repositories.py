from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
import json
from pathlib import Path
from typing import Any
import uuid

from sqlalchemy import desc, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from taletoon.db.models import (
    AutonomousProductionSubmission,
    FairyTaleComicPage,
    FairyTaleComicPanel,
    FairyTaleNarrativeSegment,
    FairyTaleVisualVersion,
    PicturebookAsset,
    PicturebookDeliveryVariant,
    PicturebookLocalizedSegment,
    PicturebookProductionNode,
    StoryAdaptationRecord,
    StoryEpisodeRecord,
    WorkbenchTask,
)
from taletoon.db.workbench_repositories import (
    STALE_AFTER_SECONDS,
    append_workbench_task_event,
    update_workbench_task,
)
from taletoon.picturebook.production_models import (
    FairyTaleCreativeSettings,
    LocalizedSegment,
    ProductionConfigSnapshot,
    ProductionNode,
    ProductionNodeStatus,
    is_fairy_tale_creative_settings_payload,
    normalize_delivery_config,
    normalize_fairy_tale_creative_settings,
)
from taletoon.picturebook.storage import get_picturebook_output_root


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def _now() -> datetime:
    return datetime.now(UTC)


def _coerce_config(
    language: str,
    config: ProductionConfigSnapshot | FairyTaleCreativeSettings | dict[str, Any],
) -> ProductionConfigSnapshot | FairyTaleCreativeSettings:
    if isinstance(config, (ProductionConfigSnapshot, FairyTaleCreativeSettings)):
        return config
    if is_fairy_tale_creative_settings_payload(config):
        return normalize_fairy_tale_creative_settings(config)
    return normalize_delivery_config(language, config)


def _coerce_segment(segment: LocalizedSegment | dict[str, Any]) -> LocalizedSegment:
    if isinstance(segment, LocalizedSegment):
        return segment
    return LocalizedSegment.model_validate(segment)


def _coerce_node_spec(node_spec: ProductionNode | dict[str, Any]) -> ProductionNode:
    if isinstance(node_spec, ProductionNode):
        return node_spec
    return ProductionNode.model_validate(node_spec)


class AutonomousProductionIdempotencyConflictError(ValueError):
    """A caller key was previously bound to a different autonomous request."""


def assert_autonomous_submission_identity(
    submission: AutonomousProductionSubmission,
    *,
    source_id: str,
    settings_snapshot_hash: str,
) -> None:
    if submission.source_id != source_id:
        raise AutonomousProductionIdempotencyConflictError("幂等键已用于不同的童话来源")
    if submission.settings_snapshot_hash != settings_snapshot_hash:
        raise AutonomousProductionIdempotencyConflictError("幂等键已用于不同的创作设定")


def get_autonomous_production_submission(
    session: Session,
    *,
    idempotency_key: str,
) -> AutonomousProductionSubmission | None:
    return session.execute(
        select(AutonomousProductionSubmission)
        .where(AutonomousProductionSubmission.idempotency_key == idempotency_key)
        .limit(1)
    ).scalar_one_or_none()


def _resolve_variant_id(session: Session, job_id: str) -> str:
    task = session.execute(select(WorkbenchTask).where(WorkbenchTask.task_id == job_id)).scalar_one_or_none()
    if task is not None:
        for payload in (task.input_payload or {}, task.input_summary or {}, task.result_payload or {}):
            variant_id = payload.get("delivery_variant_id") or payload.get("variant_id")
            if variant_id:
                return str(variant_id)

    existing = session.execute(
        select(PicturebookProductionNode.delivery_variant_id)
        .where(PicturebookProductionNode.parent_task_id == job_id)
        .limit(1)
    ).scalar_one_or_none()
    if existing:
        return existing
    raise ValueError(f"job {job_id} does not resolve to a delivery_variant_id")


def _get_node(
    session: Session,
    node: PicturebookProductionNode | int,
) -> PicturebookProductionNode:
    if isinstance(node, PicturebookProductionNode):
        return node
    row = session.get(PicturebookProductionNode, node)
    if row is None:
        raise ValueError(f"production node {node} not found")
    return row


def _set_status(node: PicturebookProductionNode, target: ProductionNodeStatus) -> None:
    current = ProductionNodeStatus(node.status)
    if not current.can_transition_to(target):
        raise ValueError(f"cannot transition node from {current.value} to {target.value}")
    node.status = target.value


def _validate_execution_attempt(
    node: PicturebookProductionNode,
    execution_attempt: int,
) -> int:
    if execution_attempt < 1:
        raise ValueError("execution_attempt must be >= 1")
    if execution_attempt > node.max_attempts:
        raise ValueError(f"execution_attempt {execution_attempt} exceeds max_attempts {node.max_attempts}")
    return execution_attempt


def create_delivery_variant(
    session: Session,
    project_id: str,
    base_variant_id: str | None,
    language: str,
    config: ProductionConfigSnapshot | FairyTaleCreativeSettings | dict[str, Any],
    *,
    asset_reuse_policy: dict[str, Any] | None = None,
) -> PicturebookDeliveryVariant:
    config_snapshot = _coerce_config(language, config)
    record = PicturebookDeliveryVariant(
        delivery_variant_id=_id("variant"),
        project_id=project_id,
        base_variant_id=base_variant_id,
        language=language,
        status="draft",
        script_version=1,
        production_config_snapshot_json=config_snapshot.model_dump(mode="json"),
        config_hash=config_snapshot.config_hash,
        creative_settings_hash=(
            config_snapshot.config_hash if isinstance(config_snapshot, FairyTaleCreativeSettings) else None
        ),
        asset_reuse_policy_json=dict(asset_reuse_policy or {}),
        output_manifest_json={},
        error_payload_json=None,
    )
    session.add(record)
    session.flush()
    return record


def get_series_chapter_variant(
    session: Session,
    *,
    project_id: str,
    chapter_run_id: str,
    language: str = "en",
) -> PicturebookDeliveryVariant | None:
    variants = (
        session.execute(
            select(PicturebookDeliveryVariant)
            .where(PicturebookDeliveryVariant.project_id == project_id)
            .where(PicturebookDeliveryVariant.language == language)
            .order_by(desc(PicturebookDeliveryVariant.id))
        )
        .scalars()
        .all()
    )
    for variant in variants:
        policy = dict(variant.asset_reuse_policy_json or {})
        if str(policy.get("chapter_run_id") or "") == chapter_run_id:
            return variant
    return None


def create_revision_delivery_variant(
    session: Session, *, source_variant_id: str, narration_revision_id: str
) -> PicturebookDeliveryVariant:
    source = get_delivery_variant(session, source_variant_id)
    if source is None:
        raise ValueError("source delivery variant does not exist")
    record = PicturebookDeliveryVariant(
        delivery_variant_id=_id("variant"),
        project_id=source.project_id,
        base_variant_id=source.delivery_variant_id,
        language=source.language,
        status="draft",
        script_version=source.script_version + 1,
        production_config_snapshot_json=dict(source.production_config_snapshot_json or {}),
        config_hash=source.config_hash,
        creative_settings_hash=source.creative_settings_hash,
        narration_revision_id=narration_revision_id,
        asset_reuse_policy_json=dict(source.asset_reuse_policy_json or {}),
        output_manifest_json={},
        error_payload_json=None,
    )
    session.add(record)
    session.flush()
    return record


def get_delivery_variant(session: Session, variant_id: str) -> PicturebookDeliveryVariant | None:
    return session.execute(
        select(PicturebookDeliveryVariant).where(PicturebookDeliveryVariant.delivery_variant_id == variant_id)
    ).scalar_one_or_none()


def create_or_reuse_bilingual_delivery_variants(
    session: Session,
    *,
    project_id: str,
    settings: FairyTaleCreativeSettings,
) -> tuple[PicturebookDeliveryVariant, PicturebookDeliveryVariant]:
    """Return the one English/Chinese pair frozen to a creative-settings hash."""
    english = session.execute(
        select(PicturebookDeliveryVariant)
        .where(PicturebookDeliveryVariant.project_id == project_id)
        .where(PicturebookDeliveryVariant.language == "en")
        .where(PicturebookDeliveryVariant.creative_settings_hash == settings.config_hash)
        .order_by(PicturebookDeliveryVariant.id.asc())
        .limit(1)
    ).scalar_one_or_none()
    if english is None:
        english = session.execute(
            select(PicturebookDeliveryVariant)
            .where(PicturebookDeliveryVariant.project_id == project_id)
            .where(PicturebookDeliveryVariant.language == "en")
            .where(PicturebookDeliveryVariant.creative_settings_hash.is_(None))
            .where(PicturebookDeliveryVariant.config_hash == settings.config_hash)
            .order_by(PicturebookDeliveryVariant.id.asc())
            .limit(1)
        ).scalar_one_or_none()
        if english is not None:
            english.creative_settings_hash = settings.config_hash
            session.flush()
    if english is None:
        english = create_delivery_variant(session, project_id, None, "en", settings)

    chinese = session.execute(
        select(PicturebookDeliveryVariant)
        .where(PicturebookDeliveryVariant.project_id == project_id)
        .where(PicturebookDeliveryVariant.language == "zh")
        .where(PicturebookDeliveryVariant.base_variant_id == english.delivery_variant_id)
        .where(PicturebookDeliveryVariant.creative_settings_hash == settings.config_hash)
        .order_by(PicturebookDeliveryVariant.id.asc())
        .limit(1)
    ).scalar_one_or_none()
    if chinese is None:
        chinese = session.execute(
            select(PicturebookDeliveryVariant)
            .where(PicturebookDeliveryVariant.project_id == project_id)
            .where(PicturebookDeliveryVariant.language == "zh")
            .where(PicturebookDeliveryVariant.base_variant_id == english.delivery_variant_id)
            .where(PicturebookDeliveryVariant.creative_settings_hash.is_(None))
            .where(PicturebookDeliveryVariant.config_hash == settings.config_hash)
            .order_by(PicturebookDeliveryVariant.id.asc())
            .limit(1)
        ).scalar_one_or_none()
        if chinese is not None:
            chinese.creative_settings_hash = settings.config_hash
            session.flush()
    if chinese is None:
        chinese = create_delivery_variant(
            session,
            project_id,
            english.delivery_variant_id,
            "zh",
            settings,
        )
        chinese.asset_reuse_policy_json = {
            "reuse_visual_assets": True,
            "reuse_bgm_assets": True,
            "regenerate_images": False,
            "image_internal_text_policy": "retain",
        }
        session.flush()
    ensure_chinese_localized_segments(
        session,
        english_variant_id=english.delivery_variant_id,
        chinese_variant_id=chinese.delivery_variant_id,
    )
    return english, chinese


def create_new_bilingual_delivery_variants(
    session: Session,
    *,
    project_id: str,
    settings: FairyTaleCreativeSettings,
) -> tuple[PicturebookDeliveryVariant, PicturebookDeliveryVariant]:
    """Create a fresh bilingual pair for a targeted production revision."""
    previous_english = session.execute(
        select(PicturebookDeliveryVariant)
        .where(PicturebookDeliveryVariant.project_id == project_id)
        .where(PicturebookDeliveryVariant.language == "en")
        .order_by(PicturebookDeliveryVariant.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    english = create_delivery_variant(
        session, project_id, previous_english.delivery_variant_id if previous_english else None, "en", settings
    )
    chinese = create_delivery_variant(session, project_id, english.delivery_variant_id, "zh", settings)
    chinese.asset_reuse_policy_json = {
        "reuse_visual_assets": True,
        "reuse_bgm_assets": True,
        "regenerate_images": False,
        "image_internal_text_policy": "retain",
    }
    ensure_chinese_localized_segments(
        session,
        english_variant_id=english.delivery_variant_id,
        chinese_variant_id=chinese.delivery_variant_id,
    )
    session.flush()
    return english, chinese


def create_page_turn_recompose_bilingual_delivery_variants(
    session: Session,
    *,
    source_english_variant_id: str,
    source_chinese_variant_id: str | None = None,
    page_turn: dict[str, Any],
) -> tuple[PicturebookDeliveryVariant, PicturebookDeliveryVariant]:
    """Create fresh delivery records that reuse completed media for page-turn composition."""
    english_source = get_delivery_variant(session, source_english_variant_id)
    if english_source is None or english_source.language != "en":
        raise ValueError("翻页重合成需要英文来源交付版本")
    if english_source.status != "succeeded":
        raise ValueError("翻页重合成需要已完成的英文来源交付版本")
    if source_chinese_variant_id:
        chinese_source = get_delivery_variant(session, source_chinese_variant_id)
        if (
            chinese_source is None
            or chinese_source.project_id != english_source.project_id
            or chinese_source.language != "zh"
        ):
            raise ValueError("指定的中文媒体来源不存在或不属于当前项目")
    else:
        chinese_source = session.execute(
            select(PicturebookDeliveryVariant)
            .where(PicturebookDeliveryVariant.base_variant_id == english_source.delivery_variant_id)
            .where(PicturebookDeliveryVariant.language == "zh")
            .where(PicturebookDeliveryVariant.status == "succeeded")
            .order_by(PicturebookDeliveryVariant.id.desc())
            .limit(1)
        ).scalar_one_or_none()
    if chinese_source is None:
        raise ValueError("翻页重合成需要同一制作版本中已完成的中文交付版本")

    english_snapshot = _coerce_config(
        "en",
        {**dict(english_source.production_config_snapshot_json or {}), "page_turn": page_turn},
    )
    chinese_snapshot = _coerce_config(
        "zh",
        {**dict(chinese_source.production_config_snapshot_json or {}), "page_turn": page_turn},
    )
    english = create_delivery_variant(
        session,
        english_source.project_id,
        english_source.delivery_variant_id,
        "en",
        english_snapshot,
    )
    chinese = create_delivery_variant(
        session,
        english_source.project_id,
        english.delivery_variant_id,
        "zh",
        chinese_snapshot,
    )
    chinese.narration_revision_id = chinese_source.narration_revision_id
    reuse_policy = {
        "recompose_only": True,
        "reuse_visual_assets": True,
        "reuse_audio_assets": True,
        "reuse_channel_intro": True,
    }
    english.asset_reuse_policy_json = {
        **reuse_policy,
        "source_variant_id": english_source.delivery_variant_id,
    }
    chinese.asset_reuse_policy_json = {
        **reuse_policy,
        "source_variant_id": chinese_source.delivery_variant_id,
    }
    source_segments = list(
        session.execute(
            select(PicturebookLocalizedSegment)
            .where(PicturebookLocalizedSegment.delivery_variant_id == chinese_source.delivery_variant_id)
            .order_by(PicturebookLocalizedSegment.sequence_no.asc(), PicturebookLocalizedSegment.id.asc())
        )
        .scalars()
        .all()
    )
    if not source_segments:
        timeline_paths = sorted(
            (
                get_picturebook_output_root()
                / english_source.project_id
                / "variants"
                / chinese_source.delivery_variant_id
            ).glob("ep*/video/timeline.json")
        )
        if not timeline_paths:
            raise ValueError("指定的中文历史版本缺少可导入时间线")
        try:
            timeline = json.loads(timeline_paths[0].read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError("指定的中文历史版本时间线不可读取") from exc
        if not isinstance(timeline, list):
            raise ValueError("指定的中文历史版本时间线格式无效")
        historical_rows = [item for item in timeline if isinstance(item, dict) and item.get("kind") != "intro"]
        if not historical_rows:
            raise ValueError("指定的中文历史版本没有正文分镜")
        for sequence_no, item in enumerate(historical_rows, start=1):
            audio_asset_id = str(item.get("audio_asset_id") or "")
            image_asset_id = str(item.get("image_asset_id") or "")
            asset_rows = (
                session.execute(
                    select(PicturebookAsset).where(PicturebookAsset.asset_id.in_([audio_asset_id, image_asset_id]))
                )
                .scalars()
                .all()
            )
            assets = {asset.asset_id: asset for asset in asset_rows}
            if (
                not audio_asset_id
                or not image_asset_id
                or not all(
                    Path(assets[asset_id].path).is_file()
                    for asset_id in (audio_asset_id, image_asset_id)
                    if asset_id in assets
                )
                or len(assets) != 2
            ):
                raise ValueError(f"历史分镜 {sequence_no} 缺少可读取的图片或音频资产")
            source_segments.append(
                PicturebookLocalizedSegment(
                    segment_id=_id("localized"),
                    delivery_variant_id=chinese.delivery_variant_id,
                    page_id=str(item.get("page_id") or ""),
                    source_segment_id=str(item.get("source_segment_id") or ""),
                    language="zh",
                    text=str(item.get("subtitle_text") or ""),
                    subtitle_text=str(item.get("subtitle_text") or ""),
                    sequence_no=sequence_no,
                    duration_ms=int(item.get("duration_ms") or 0),
                    audio_asset_id=audio_asset_id,
                    status="succeeded",
                    error_payload_json=None,
                )
            )
    for source_segment in source_segments:
        session.add(
            PicturebookLocalizedSegment(
                segment_id=_id("localized"),
                delivery_variant_id=chinese.delivery_variant_id,
                page_id=source_segment.page_id,
                source_segment_id=source_segment.source_segment_id,
                language="zh",
                text=source_segment.text,
                subtitle_text=source_segment.subtitle_text,
                sequence_no=source_segment.sequence_no,
                duration_ms=source_segment.duration_ms,
                audio_asset_id=source_segment.audio_asset_id,
                status="succeeded",
                error_payload_json=None,
            )
        )
    session.flush()
    return english, chinese


def ensure_chinese_localized_segments(
    session: Session,
    *,
    english_variant_id: str,
    chinese_variant_id: str,
) -> None:
    existing = session.execute(
        select(PicturebookLocalizedSegment.segment_id)
        .where(PicturebookLocalizedSegment.delivery_variant_id == chinese_variant_id)
        .limit(1)
    ).scalar_one_or_none()
    if existing is not None:
        return

    english = get_delivery_variant(session, english_variant_id)
    chinese_variant = get_delivery_variant(session, chinese_variant_id)
    if english is None or chinese_variant is None:
        raise ValueError("delivery variant does not exist")
    if english.project_id != chinese_variant.project_id:
        raise ValueError("delivery variants must belong to the same project")
    adaptation = session.execute(
        select(StoryAdaptationRecord)
        .where(StoryAdaptationRecord.project_id == english.project_id)
        .where(StoryAdaptationRecord.status == "confirmed")
        .order_by(
            StoryAdaptationRecord.is_current.desc(),
            StoryAdaptationRecord.confirmed_at.desc(),
            StoryAdaptationRecord.version.desc(),
            StoryAdaptationRecord.id.desc(),
        )
        .limit(1)
    ).scalar_one_or_none()
    if adaptation is None:
        return
    visual = session.execute(
        select(FairyTaleVisualVersion)
        .where(FairyTaleVisualVersion.project_id == english.project_id)
        .where(FairyTaleVisualVersion.adaptation_id == adaptation.adaptation_id)
        .where(FairyTaleVisualVersion.status == "approved")
        .order_by(FairyTaleVisualVersion.approved_at.desc(), FairyTaleVisualVersion.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    if visual is None:
        return
    rows = (
        session.execute(
            select(FairyTaleNarrativeSegment)
            .join(FairyTaleComicPanel, FairyTaleComicPanel.panel_id == FairyTaleNarrativeSegment.panel_id)
            .join(FairyTaleComicPage, FairyTaleComicPage.comic_page_id == FairyTaleComicPanel.comic_page_id)
            .join(StoryEpisodeRecord, StoryEpisodeRecord.episode_id == FairyTaleComicPage.episode_id)
            .where(StoryEpisodeRecord.adaptation_id == adaptation.adaptation_id)
            .where(FairyTaleComicPage.visual_version_id == visual.visual_version_id)
            .where(FairyTaleComicPage.status == "confirmed")
            .order_by(FairyTaleComicPage.episode_id, FairyTaleComicPage.page_no, FairyTaleComicPanel.panel_no)
        )
        .scalars()
        .all()
    )
    translations: dict[str, str] = {}
    for segment in rows:
        chinese = str(segment.subtitle_zh or "").strip()
        if not chinese:
            raise ValueError("已确认故事缺少中文旁白，不能创建中文交付版本")
        for english in (segment.tts_text_en, segment.subtitle_en):
            key = str(english or "").strip()
            if key:
                translations[key] = chinese

    from taletoon.picturebook.delivery_variants import build_localized_segments

    def translate(english: str) -> str:
        chinese = translations.get(english.strip())
        if not chinese:
            raise ValueError("已确认故事缺少对应的中文旁白")
        return chinese

    build_localized_segments(session, chinese_variant_id, english_variant_id, translate)


def find_autonomous_production_task(
    session: Session,
    *,
    idempotency_key: str,
) -> WorkbenchTask | None:
    """Find the canonical task for a caller-provided autonomous-job key."""
    submission = get_autonomous_production_submission(session, idempotency_key=idempotency_key)
    if submission is not None:
        return session.execute(
            select(WorkbenchTask).where(WorkbenchTask.task_id == submission.task_id)
        ).scalar_one_or_none()
    candidates = session.execute(
        select(WorkbenchTask)
        .where(WorkbenchTask.task_type == "picturebook_production_job")
        .order_by(WorkbenchTask.id.asc())
    ).scalars()
    return next(
        (
            task
            for task in candidates
            if str((task.input_payload or {}).get("autonomous_idempotency_key") or "") == idempotency_key
        ),
        None,
    )


def reserve_autonomous_production_submission(
    session: Session,
    *,
    idempotency_key: str,
    task_id: str,
    project_id: str | None,
    source_id: str,
    settings_snapshot_hash: str,
) -> tuple[AutonomousProductionSubmission, bool]:
    """Atomically reserve the sole task owner for an autonomous submission."""
    existing = get_autonomous_production_submission(session, idempotency_key=idempotency_key)
    if existing is not None:
        assert_autonomous_submission_identity(
            existing,
            source_id=source_id,
            settings_snapshot_hash=settings_snapshot_hash,
        )
        return existing, False
    try:
        with session.begin_nested():
            record = AutonomousProductionSubmission(
                idempotency_key=idempotency_key,
                task_id=task_id,
                project_id=project_id,
                source_id=source_id,
                settings_snapshot_hash=settings_snapshot_hash,
            )
            session.add(record)
            session.flush()
    except IntegrityError:
        existing = get_autonomous_production_submission(session, idempotency_key=idempotency_key)
        if existing is None:
            raise
        assert_autonomous_submission_identity(
            existing,
            source_id=source_id,
            settings_snapshot_hash=settings_snapshot_hash,
        )
        return existing, False
    return record, True


def upsert_localized_segment(
    session: Session,
    segment: LocalizedSegment | dict[str, Any],
) -> PicturebookLocalizedSegment:
    payload = _coerce_segment(segment)
    record = session.execute(
        select(PicturebookLocalizedSegment).where(PicturebookLocalizedSegment.segment_id == payload.segment_id)
    ).scalar_one_or_none()
    values = {
        "delivery_variant_id": payload.delivery_variant_id,
        "page_id": payload.page_id,
        "source_segment_id": payload.source_segment_id,
        "language": payload.language,
        "text": payload.text,
        "subtitle_text": payload.subtitle_text,
        "sequence_no": payload.sequence_no,
        "duration_ms": payload.duration_ms,
        "audio_asset_id": payload.audio_asset_id,
        "status": payload.status,
        "error_payload_json": payload.error_payload,
    }
    if record is None:
        record = PicturebookLocalizedSegment(
            segment_id=payload.segment_id,
            **values,
        )
        session.add(record)
    else:
        for key, value in values.items():
            setattr(record, key, value)
    session.flush()
    return record


def create_or_get_node(
    session: Session,
    job_id: str,
    node_spec: ProductionNode | dict[str, Any],
    *,
    delivery_variant_id: str | None = None,
) -> PicturebookProductionNode:
    spec = _coerce_node_spec(node_spec)
    delivery_variant_id = delivery_variant_id or _resolve_variant_id(session, job_id)

    existing_by_idempotency = session.execute(
        select(PicturebookProductionNode)
        .where(PicturebookProductionNode.delivery_variant_id == delivery_variant_id)
        .where(PicturebookProductionNode.idempotency_key == spec.idempotency_key)
        .order_by(desc(PicturebookProductionNode.id))
        .limit(1)
    ).scalar_one_or_none()
    if existing_by_idempotency is not None:
        if existing_by_idempotency.node_key != spec.node_key:
            raise ValueError(
                f"idempotency_key {spec.idempotency_key} is already bound to {existing_by_idempotency.node_key}"
            )
        return existing_by_idempotency

    existing_by_node_key = session.execute(
        select(PicturebookProductionNode)
        .where(PicturebookProductionNode.delivery_variant_id == delivery_variant_id)
        .where(PicturebookProductionNode.node_key == spec.node_key)
        .limit(1)
    ).scalar_one_or_none()
    if existing_by_node_key is not None:
        if existing_by_node_key.idempotency_key != spec.idempotency_key:
            raise ValueError(f"node_key {spec.node_key} is already bound to {existing_by_node_key.idempotency_key}")
        return existing_by_node_key

    record = PicturebookProductionNode(
        parent_task_id=job_id,
        delivery_variant_id=delivery_variant_id,
        node_key=spec.node_key,
        node_type=spec.node_type,
        depends_on_json=list(spec.depends_on),
        status=spec.status.value,
        attempt_no=spec.attempt_no,
        max_attempts=spec.max_attempts,
        progress_current=spec.progress_current,
        progress_total=spec.progress_total,
        artifact_ids_json=[],
        idempotency_key=spec.idempotency_key,
        retryable=spec.status.is_retryable,
        blocked_reason=None,
    )
    session.add(record)
    session.flush()
    return record


def _list_nodes_for_job(session: Session, job_id: str) -> list[PicturebookProductionNode]:
    owned_nodes = (
        session.execute(
            select(PicturebookProductionNode)
            .where(PicturebookProductionNode.parent_task_id == job_id)
            .order_by(PicturebookProductionNode.id.asc())
        )
        .scalars()
        .all()
    )

    try:
        delivery_variant_id = _resolve_variant_id(session, job_id)
    except ValueError:
        return owned_nodes

    variant_nodes = (
        session.execute(
            select(PicturebookProductionNode)
            .where(PicturebookProductionNode.delivery_variant_id == delivery_variant_id)
            .order_by(PicturebookProductionNode.id.asc())
        )
        .scalars()
        .all()
    )
    if not owned_nodes:
        # Duplicate submissions reuse variant-scoped canonical nodes instead of
        # creating new rows or moving ownership away from the first job.
        return variant_nodes

    nodes_by_identity: dict[tuple[int | None, str], PicturebookProductionNode] = {}
    for node in [*owned_nodes, *variant_nodes]:
        identity = (node.id, node.node_key)
        nodes_by_identity.setdefault(identity, node)
    return sorted(nodes_by_identity.values(), key=lambda node: node.id)


def find_reusable_asset(
    session: Session,
    idempotency_key: str,
    *,
    delivery_variant_id: str | None = None,
) -> PicturebookAsset | None:
    node_query = (
        select(PicturebookProductionNode)
        .where(PicturebookProductionNode.idempotency_key == idempotency_key)
        .where(PicturebookProductionNode.status == ProductionNodeStatus.succeeded.value)
        .order_by(desc(PicturebookProductionNode.id))
    )
    if delivery_variant_id is not None:
        node_query = node_query.where(PicturebookProductionNode.delivery_variant_id == delivery_variant_id)
    nodes = session.execute(node_query).scalars().all()
    if delivery_variant_id is None:
        delivery_variants = {node.delivery_variant_id for node in nodes}
        if len(delivery_variants) > 1:
            return None

    for node in nodes:
        for asset_id in node.artifact_ids_json or []:
            asset = session.execute(
                select(PicturebookAsset).where(PicturebookAsset.asset_id == asset_id)
            ).scalar_one_or_none()
            if asset is not None:
                return asset
    return None


def list_runnable_nodes(
    session: Session,
    job_id: str,
    *,
    include_manually_remediated: bool = False,
) -> list[PicturebookProductionNode]:
    nodes = _list_nodes_for_job(session, job_id)
    nodes_by_key = {node.node_key: node for node in nodes}
    runnable: list[PicturebookProductionNode] = []
    for node in nodes:
        if node.status == ProductionNodeStatus.pending.value:
            candidate = True
        elif node.status in {
            ProductionNodeStatus.retryable_failed.value,
            ProductionNodeStatus.blocked.value,
        }:
            candidate = (bool(node.retryable) or include_manually_remediated) and node.attempt_no < node.max_attempts
        else:
            candidate = False
        if not candidate:
            continue

        if not all(
            dependency_key in nodes_by_key
            and nodes_by_key[dependency_key].status == ProductionNodeStatus.succeeded.value
            for dependency_key in (node.depends_on_json or [])
        ):
            continue
        runnable.append(node)
    return runnable


def mark_node_succeeded(
    session: Session,
    node: PicturebookProductionNode | int,
    *,
    artifact_ids: list[str] | None,
    execution_attempt: int | None = None,
) -> PicturebookProductionNode:
    record = _get_node(session, node)
    _set_status(record, ProductionNodeStatus.succeeded)
    record.attempt_no = _validate_execution_attempt(
        record,
        execution_attempt if execution_attempt is not None else max(record.attempt_no, 1),
    )
    record.artifact_ids_json = list(artifact_ids or [])
    record.progress_current = record.progress_total
    record.retryable = False
    record.blocked_reason = None
    session.flush()
    return record


def mark_node_running(
    session: Session,
    node: PicturebookProductionNode | int,
    *,
    execution_attempt: int | None = None,
) -> PicturebookProductionNode:
    record = _get_node(session, node)
    if record.status != ProductionNodeStatus.running.value:  # the runner claims steps as running first
        _set_status(record, ProductionNodeStatus.running)
    record.attempt_no = _validate_execution_attempt(
        record,
        execution_attempt if execution_attempt is not None else record.attempt_no + 1,
    )
    record.retryable = False
    record.blocked_reason = None
    record.progress_current = 0
    session.flush()
    return record


def mark_node_failed(
    session: Session,
    node: PicturebookProductionNode | int,
    *,
    blocked_reason: str,
    execution_attempt: int | None = None,
) -> PicturebookProductionNode:
    return mark_node_blocked(
        session,
        node,
        blocked_reason=blocked_reason,
        retryable=False,
        execution_attempt=execution_attempt,
    )


def mark_node_blocked(
    session: Session,
    node: PicturebookProductionNode | int,
    *,
    blocked_reason: str,
    retryable: bool = False,
    execution_attempt: int | None = None,
) -> PicturebookProductionNode:
    record = _get_node(session, node)
    _set_status(record, ProductionNodeStatus.blocked)
    record.attempt_no = _validate_execution_attempt(
        record,
        execution_attempt if execution_attempt is not None else max(record.attempt_no, 1),
    )
    record.retryable = retryable
    record.blocked_reason = blocked_reason
    session.flush()
    return record


def mark_node_dependency_blocked(
    session: Session,
    node: PicturebookProductionNode | int,
    *,
    blocked_reason: str,
    retryable: bool = False,
) -> PicturebookProductionNode:
    record = _get_node(session, node)
    if record.status == ProductionNodeStatus.pending.value:
        record.status = ProductionNodeStatus.blocked.value
    else:
        _set_status(record, ProductionNodeStatus.blocked)
    # Dependency blocking inherits upstream retryability without consuming an
    # execution attempt for work that never started locally.
    record.retryable = retryable
    record.blocked_reason = blocked_reason
    session.flush()
    return record


def mark_node_paused(
    session: Session,
    node: PicturebookProductionNode | int,
    *,
    blocked_reason: str,
) -> PicturebookProductionNode:
    """Make a scheduled-but-unstarted node resumable without consuming an attempt."""
    record = _get_node(session, node)
    _set_status(record, ProductionNodeStatus.blocked)
    record.attempt_no = max(0, record.attempt_no - 1)
    record.retryable = True
    record.blocked_reason = blocked_reason
    session.flush()
    return record


def reset_nodes_after_configuration_remediation(
    session: Session,
    *,
    parent_task_id: str,
    node_type: str,
    reason: str,
) -> list[PicturebookProductionNode]:
    """Return configuration-blocked nodes to pending without discarding artifacts."""
    nodes = (
        session.execute(
            select(PicturebookProductionNode)
            .where(PicturebookProductionNode.parent_task_id == parent_task_id)
            .where(PicturebookProductionNode.node_type == node_type)
            .where(PicturebookProductionNode.status == ProductionNodeStatus.blocked.value)
        )
        .scalars()
        .all()
    )
    for node in nodes:
        if "缺少 API Key" not in str(node.blocked_reason or ""):
            continue
        node.status = ProductionNodeStatus.pending.value
        node.attempt_no = 0
        node.retryable = False
        node.blocked_reason = reason
    session.flush()
    return nodes


def reset_nodes_for_retry(
    session: Session,
    *,
    parent_task_id: str,
    node_ids: Sequence[int],
) -> list[PicturebookProductionNode]:
    """Make task-owned blocked production rows runnable for an explicit retry."""
    if not node_ids:
        return []
    nodes = (
        session.execute(
            select(PicturebookProductionNode)
            .where(PicturebookProductionNode.parent_task_id == parent_task_id)
            .where(PicturebookProductionNode.id.in_(tuple(node_ids)))
        )
        .scalars()
        .all()
    )
    for node in nodes:
        if node.status in {
            ProductionNodeStatus.blocked.value,
            ProductionNodeStatus.retryable_failed.value,
        }:
            node.status = ProductionNodeStatus.pending.value
            node.attempt_no = 0
            node.retryable = False
            node.blocked_reason = None
    session.flush()
    return nodes


def mark_node_retryable(
    session: Session,
    node: PicturebookProductionNode | int,
    *,
    blocked_reason: str,
    execution_attempt: int | None = None,
) -> PicturebookProductionNode:
    record = _get_node(session, node)
    current_attempt = _validate_execution_attempt(
        record,
        execution_attempt if execution_attempt is not None else max(record.attempt_no, 1),
    )
    if current_attempt >= record.max_attempts:
        raise ValueError(f"node {record.node_key} has no retry attempts remaining")
    _set_status(record, ProductionNodeStatus.retryable_failed)
    record.attempt_no = current_attempt
    record.retryable = True
    record.blocked_reason = blocked_reason
    session.flush()
    return record


def recover_stale_nodes(session: Session, stale_before: datetime) -> list[str]:
    stale_tasks = (
        session.execute(
            select(WorkbenchTask)
            .where(WorkbenchTask.status == "running")
            .where(WorkbenchTask.updated_at < stale_before)
            .order_by(WorkbenchTask.id.asc())
        )
        .scalars()
        .all()
    )
    if not stale_tasks:
        return []

    recovered_job_ids: list[str] = []
    for task in stale_tasks:
        running_nodes = (
            session.execute(
                select(PicturebookProductionNode)
                .where(PicturebookProductionNode.parent_task_id == task.task_id)
                .where(PicturebookProductionNode.status == ProductionNodeStatus.running.value)
                .order_by(PicturebookProductionNode.id.asc())
            )
            .scalars()
            .all()
        )
        if not running_nodes:
            continue

        recovered_job_ids.append(task.task_id)
        stale_updated_at = task.updated_at
        error_message = "任务长时间没有进度更新，已自动标记失败。请检查模型配置后重新执行。"
        error_payload = {
            "updated_at": stale_updated_at.isoformat() if stale_updated_at else None,
            "stale_after_seconds": STALE_AFTER_SECONDS,
            "recovered_node_count": len(running_nodes),
        }
        update_workbench_task(
            session,
            task.task_id,
            status="failed",
            error_code="task_stale",
            error_message=error_message,
            error_payload=error_payload,
            finished_at=_now(),
        )
        append_workbench_task_event(
            session,
            task.task_id,
            level="error",
            stage=task.stage,
            message=error_message,
            details=error_payload,
        )
        for node in running_nodes:
            if node.attempt_no + 1 < node.max_attempts:
                _set_status(node, ProductionNodeStatus.retryable_failed)
                node.attempt_no += 1
                node.retryable = True
                node.blocked_reason = "recovered stale running node after missing parent task heartbeat"
            else:
                _set_status(node, ProductionNodeStatus.blocked)
                node.attempt_no = min(node.attempt_no + 1, node.max_attempts)
                node.retryable = False
                node.blocked_reason = "recovered stale running node with no retry attempts remaining"
    session.flush()
    return recovered_job_ids


__all__ = [
    "create_delivery_variant",
    "create_or_reuse_bilingual_delivery_variants",
    "create_page_turn_recompose_bilingual_delivery_variants",
    "ensure_chinese_localized_segments",
    "find_autonomous_production_task",
    "reserve_autonomous_production_submission",
    "get_delivery_variant",
    "upsert_localized_segment",
    "create_or_get_node",
    "find_reusable_asset",
    "list_runnable_nodes",
    "mark_node_dependency_blocked",
    "mark_node_running",
    "mark_node_succeeded",
    "mark_node_failed",
    "mark_node_blocked",
    "mark_node_retryable",
    "reset_nodes_for_retry",
    "recover_stale_nodes",
]
