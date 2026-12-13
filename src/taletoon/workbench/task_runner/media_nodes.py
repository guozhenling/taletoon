"""Production-graph node handlers for media generation, composition and delivery."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from taletoon.db.models import ModelSetting
from taletoon.db.session import session_scope
from taletoon.db.workbench_repositories import (
    append_workbench_task_event,
)
from taletoon.workbench.task_store import _task_event_details


def channel_intro_story_text(
    session: Any, *, project: Any, adaptation: Any, source: Any, chat: Any
) -> tuple[str, str, str, dict[str, str]]:
    """Titles, summary and the generated opening line for a project's channel intro.

    The English title falls back to the story library when the project only
    knows the Chinese one. The opening line is generated once per adaptation and
    cached on it (see ``story_intro``).
    """
    from taletoon.db.models import StoryLibraryItem
    from taletoon.picturebook.story_intro import ensure_story_intro

    brief = dict(project.story_brief or {})
    title_zh = str(
        (source.title_zh if source is not None else "") or brief.get("source_title_zh") or project.title
    ).replace("童话漫画-", "", 1)
    title_en = str((source.title_en if source is not None else "") or brief.get("source_title_en") or "")
    if not title_en and project.story_library_id:
        item = session.query(StoryLibraryItem).filter_by(story_id=str(project.story_library_id)).one_or_none()
        title_en = str(item.title_en or "") if item is not None else ""
    title_en = title_en or title_zh
    summary = str(
        (adaptation.full_synopsis if adaptation is not None else "")
        or (source.adaptation_policy if source is not None else "")
        or brief.get("summary")
        or ""
    ).strip()
    intro: dict[str, str] = {}
    if adaptation is not None:
        intro, updated = ensure_story_intro(
            dict(adaptation.story_contract_snapshot_json or {}),
            title_zh=title_zh,
            title_en=title_en,
            synopsis=str(adaptation.full_synopsis or ""),
            age_range=str(project.age_range or "3-5"),
            chat=chat,
        )
        if updated is not None:
            adaptation.story_contract_snapshot_json = updated
            session.flush()
    return title_zh, title_en, summary, intro


class MediaNodeHandlersMixin:
    """Production-graph node handlers for media generation, composition and delivery."""

    def _intro_chat(self) -> Any:
        """The text model for the intro hook: the injected one, none when other providers
        are faked (tests), else the configured runtime model."""
        seams = self._automatic_provider_seams
        if seams.planning_chat_json is not None:
            return seams.planning_chat_json
        if any(
            provider is not None
            for provider in (seams.image_provider, seams.tts_provider, seams.ffmpeg_runner, seams.character_reviewer)
        ):
            return None
        from taletoon.api.fairy_tale_routes import _runtime_chat_json

        return _runtime_chat_json

    def _handle_automatic_localize_and_deliver_node(self, **context: Any) -> dict[str, Any]:
        """Build Chinese delivery from completed English assets through existing services."""
        from taletoon.db.models import FairyTaleComicPage, PicturebookDeliveryVariant, PicturebookLocalizedSegment
        from taletoon.picturebook.image_pipeline import generate_fairy_tale_page_image_node
        from taletoon.picturebook.production_models import normalize_delivery_config
        from taletoon.picturebook.production_repositories import (
            create_delivery_variant,
            ensure_chinese_localized_segments,
        )
        from taletoon.picturebook.tts_client import generate_fairy_tale_tts_segment_node
        from taletoon.picturebook.video_composer import (
            build_fairy_tale_subtitle_timeline_node,
            compose_fairy_tale_video_node,
        )

        english_id = str(context.get("delivery_variant_id") or "")
        episode_id = str(context.get("episode_id") or "").strip()
        if not english_id:
            raise ValueError("英文交付版本缺失，不能创建中文交付")
        if not episode_id:
            raise ValueError("中文交付缺少锁定的 episode_id，不能继续本地化生产")
        with session_scope(self._database_url) as session:
            english = (
                session.query(PicturebookDeliveryVariant).filter_by(delivery_variant_id=english_id, language="en").one()
            )
            chinese = (
                session.query(PicturebookDeliveryVariant)
                .filter_by(project_id=english.project_id, base_variant_id=english_id, language="zh")
                .order_by(PicturebookDeliveryVariant.id.desc())
                .first()
            )
            if chinese is None:
                chinese = create_delivery_variant(
                    session,
                    english.project_id,
                    english_id,
                    "zh",
                    normalize_delivery_config("zh", {}),
                    asset_reuse_policy={"reuse_visual_assets": True, "regenerate_images": False},
                )
            ensure_chinese_localized_segments(
                session, english_variant_id=english_id, chinese_variant_id=chinese.delivery_variant_id
            )
            pages = (
                session.query(FairyTaleComicPage)
                .filter_by(
                    visual_version_id=str(context.get("visual_version_id") or ""),
                    episode_id=episode_id,
                    status="confirmed",
                )
                .all()
            )
            page_ids = [page.comic_page_id for page in pages]
            localized_query = session.query(PicturebookLocalizedSegment).filter_by(
                delivery_variant_id=chinese.delivery_variant_id
            )
            if page_ids:
                localized_query = localized_query.filter(PicturebookLocalizedSegment.page_id.in_(page_ids))
            localized = localized_query.order_by(PicturebookLocalizedSegment.sequence_no).all()
            if not pages or not localized:
                raise ValueError("中文交付缺少可复用漫画页或本地化片段")
            config = self._load_delivery_variant_snapshot(session, chinese.delivery_variant_id)
            project_id = english.project_id
            chinese_id = chinese.delivery_variant_id
            segment_ids = [segment.segment_id for segment in localized]
            episode_ids = sorted({str(page.episode_id) for page in pages})

        for page_id in page_ids:
            with session_scope(self._database_url) as session:
                generate_fairy_tale_page_image_node(
                    session,
                    project_id=project_id,
                    delivery_variant_id=chinese_id,
                    comic_page_id=page_id,
                    config_snapshot=config,
                    output_relative_dir=f"variants/{chinese_id}",
                    idempotency_key=f"{context['node_id']}:image:{page_id}",
                    provider=self._automatic_provider_seams.image_provider,
                    character_reviewer=self._automatic_provider_seams.character_reviewer,
                )
        for segment_id in segment_ids:
            with session_scope(self._database_url) as session:
                generate_fairy_tale_tts_segment_node(
                    session,
                    project_id=project_id,
                    delivery_variant_id=chinese_id,
                    segment_id=segment_id,
                    config_snapshot=config,
                    output_relative_dir=f"variants/{chinese_id}",
                    idempotency_key=f"{context['node_id']}:tts:{segment_id}",
                    provider=self._automatic_provider_seams.tts_provider,
                )
        episodes = []
        for episode_id in episode_ids:
            with session_scope(self._database_url) as session:
                relative_dir = f"variants/{chinese_id}/{episode_id}"
                build_fairy_tale_subtitle_timeline_node(
                    session,
                    project_id=project_id,
                    delivery_variant_id=chinese_id,
                    episode_id=episode_id,
                    config_snapshot=config,
                    output_relative_dir=relative_dir,
                    idempotency_key=f"{context['node_id']}:subtitle:{episode_id}",
                )
                episodes.append(
                    compose_fairy_tale_video_node(
                        session,
                        project_id=project_id,
                        delivery_variant_id=chinese_id,
                        episode_id=episode_id,
                        config_snapshot=config,
                        output_relative_dir=relative_dir,
                        idempotency_key=f"{context['node_id']}:video:{episode_id}",
                        ffmpeg_runner=self._automatic_provider_seams.ffmpeg_runner,
                    )
                )
        return {
            "delivery_variant_id": chinese_id,
            "language": "zh",
            "reused_image_assets": True,
            "episodes": episodes,
            "artifact_ids": [],
        }

    def _handle_localization_script_node(self, **context: Any) -> dict[str, Any]:
        from taletoon.db.models import FairyTaleComicPage, PicturebookLocalizedSegment
        from taletoon.picturebook.fairy_tale_reporting import record_fairy_tale_production_node_report

        episode_id = self._episode_id_from_node_context(context["node_type"], str(context["node_key"]))
        if episode_id is None:
            raise RuntimeError("localization_script 节点缺少 episode_id，无法检查本地化脚本。")
        with session_scope(self._database_url) as session:
            page_ids = [
                page_id
                for (page_id,) in session.query(FairyTaleComicPage.comic_page_id)
                .filter(FairyTaleComicPage.episode_id == episode_id)
                .all()
            ]
            localized_count = (
                session.query(PicturebookLocalizedSegment)
                .filter(PicturebookLocalizedSegment.delivery_variant_id == str(context["delivery_variant_id"]))
                .filter(PicturebookLocalizedSegment.page_id.in_(page_ids))
                .count()
                if page_ids
                else 0
            )
            if localized_count <= 0:
                raise RuntimeError("当前交付版本缺少本地化脚本片段，请先生成 localized segments 后再恢复任务。")
            episode_no = self._require_episode_no(session, episode_id)
            report = record_fairy_tale_production_node_report(
                session,
                delivery_variant_id=str(context["delivery_variant_id"]),
                episode_no=episode_no,
                node_type=str(context["node_type"]),
                node_key=str(context["node_key"]),
                artifact_ids=[],
                reused_asset_ids=[],
                output_paths={},
            )
        return {"status": report["status"], "artifact_ids": [], "report": report}

    def _handle_comic_page_image_node(self, **context: Any) -> dict[str, Any]:
        from taletoon.db.models import FairyTaleComicPage, PicturebookProductionNode
        from taletoon.picturebook.image_pipeline import generate_fairy_tale_page_image_node

        page_id = self._third_node_key_part(str(context["node_key"]))
        if not page_id:
            raise RuntimeError("comic_page_image 节点缺少 comic_page_id。")
        with session_scope(self._database_url) as session:
            node = session.get(PicturebookProductionNode, int(context["node_id"]))
            if node is None:
                raise ValueError(f"production node {context['node_id']} 不存在")
            snapshot = self._load_delivery_variant_snapshot(session, str(context["delivery_variant_id"]))
            output_relative_dir = self._node_output_relative_dir(
                session,
                delivery_variant_id=str(context["delivery_variant_id"]),
                node_type=str(context["node_type"]),
                node_key=str(context["node_key"]),
            )
            image_setting = session.scalar(select(ModelSetting).where(ModelSetting.model_type == "image"))
            append_workbench_task_event(
                session,
                str(context["job_id"]),
                level="info",
                stage="comic_page_image",
                message="已提交图片模型请求",
                details=_task_event_details(
                    session,
                    str(context["job_id"]),
                    {
                        "node_key": str(context["node_key"]),
                        "node_type": "comic_page_image",
                        "request_mode": "image_text_with_text_fallback",
                        "provider": getattr(image_setting, "provider", None),
                        "model": getattr(image_setting, "model_name", None),
                        "base_url": getattr(image_setting, "base_url", None),
                    },
                ),
            )
            session.commit()
            return generate_fairy_tale_page_image_node(
                session,
                project_id=str(context["project_id"]),
                delivery_variant_id=str(context["delivery_variant_id"]),
                comic_page_id=page_id,
                config_snapshot=snapshot,
                output_relative_dir=output_relative_dir,
                idempotency_key=node.idempotency_key,
                force_regenerate=(
                    int(session.query(FairyTaleComicPage).filter_by(comic_page_id=page_id).one().page_no)
                    in set(context.get("target_page_numbers") or ())
                ),
                enforce_character_review=True,
                provider=self._automatic_provider_seams.image_provider,
                character_reviewer=self._automatic_provider_seams.character_reviewer,
            )

    def _handle_tts_segment_node(self, **context: Any) -> dict[str, Any]:
        from taletoon.db.models import PicturebookProductionNode
        from taletoon.picturebook.tts_client import generate_fairy_tale_tts_segment_node

        segment_id = self._third_node_key_part(str(context["node_key"]))
        if not segment_id:
            raise RuntimeError("tts_segment 节点缺少 segment_id。")
        with session_scope(self._database_url) as session:
            node = session.get(PicturebookProductionNode, int(context["node_id"]))
            if node is None:
                raise ValueError(f"production node {context['node_id']} 不存在")
            snapshot = self._load_delivery_variant_snapshot(session, str(context["delivery_variant_id"]))
            output_relative_dir = self._node_output_relative_dir(
                session,
                delivery_variant_id=str(context["delivery_variant_id"]),
                node_type=str(context["node_type"]),
                node_key=str(context["node_key"]),
            )
            return generate_fairy_tale_tts_segment_node(
                session,
                project_id=str(context["project_id"]),
                delivery_variant_id=str(context["delivery_variant_id"]),
                segment_id=segment_id,
                config_snapshot=snapshot,
                output_relative_dir=output_relative_dir,
                idempotency_key=node.idempotency_key,
                provider=self._automatic_provider_seams.tts_provider,
            )

    def _handle_cover_generation_node(self, **context: Any) -> dict[str, Any]:
        from taletoon.db.models import FairyTaleVisualVersion, PicturebookProductionNode
        from taletoon.picturebook.fairy_tale_cover_service import generate_fairy_tale_covers
        from taletoon.picturebook.fairy_tale_reporting import record_fairy_tale_production_node_report

        episode_id = self._episode_id_from_node_context(str(context["node_type"]), str(context["node_key"]))
        if episode_id is None:
            raise RuntimeError("cover_generation 节点缺少 episode_id。")
        with session_scope(self._database_url) as session:
            node = session.get(PicturebookProductionNode, int(context["node_id"]))
            visual_query = session.query(FairyTaleVisualVersion).filter_by(
                project_id=str(context["project_id"]),
                status="approved",
            )
            if context.get("visual_version_id"):
                visual_query = visual_query.filter_by(
                    visual_version_id=str(context["visual_version_id"]),
                )
            visual = visual_query.order_by(FairyTaleVisualVersion.id.desc()).first()
            if node is None or visual is None:
                raise ValueError("封面节点缺少生产节点或已审核视觉版本")
            result = generate_fairy_tale_covers(
                session,
                project_id=str(context["project_id"]),
                visual_version_id=visual.visual_version_id,
                episode_id=episode_id,
                chapter_key=str(context.get("chapter_key") or "") or None,
                chapter_run_id=str(context.get("chapter_run_id") or "") or None,
            )
            episode_no = self._require_episode_no(session, episode_id)
            report = record_fairy_tale_production_node_report(
                session,
                delivery_variant_id=str(context["delivery_variant_id"]),
                episode_no=episode_no,
                node_type="cover_generation",
                node_key=str(context["node_key"]),
                artifact_ids=[result.landscape_asset_id, result.portrait_asset_id],
                output_paths={},
                errors=[],
            )
            return {
                "status": report["status"],
                "artifact_ids": [result.landscape_asset_id, result.portrait_asset_id],
                "reused_asset_ids": [],
                "output_paths": {},
                "report": report,
            }

    def _handle_channel_intro_node(self, **context: Any) -> dict[str, Any]:
        from taletoon.db.models import (
            FairyTaleSourceRecord,
            FairyTaleVisualVersion,
            PicturebookAsset,
            PicturebookDeliveryVariant,
            PicturebookProductionNode,
            PicturebookProject,
            StoryAdaptationRecord,
        )
        from taletoon.picturebook.fairy_tale_intro_package import (
            build_channel_intro_text,
            build_channel_outro_text,
            latest_channel_intro_package,
            latest_channel_outro_package,
            persist_channel_intro_audio,
            persist_channel_outro_audio,
        )
        from taletoon.picturebook.fairy_tale_reporting import record_fairy_tale_production_node_report
        from taletoon.picturebook.tts_client import (
            _default_tts_provider,
            _invoke_tts_provider,
            fairy_tale_narration_prompt,
        )
        from taletoon.story_library.odyssey_catalog import is_odyssey_chapter_key

        episode_id = self._episode_id_from_node_context(str(context["node_type"]), str(context["node_key"]))
        if episode_id is None:
            raise RuntimeError("channel_intro 节点缺少 episode_id。")
        with session_scope(self._database_url) as session:
            node = session.get(PicturebookProductionNode, int(context["node_id"]))
            visual_query = session.query(FairyTaleVisualVersion).filter_by(
                project_id=str(context["project_id"]),
                status="approved",
            )
            if context.get("visual_version_id"):
                visual_query = visual_query.filter_by(
                    visual_version_id=str(context["visual_version_id"]),
                )
            visual = visual_query.order_by(FairyTaleVisualVersion.id.desc()).first()
            if node is None or visual is None:
                raise ValueError("片头节点缺少生产节点或已审核视觉版本")
            project = session.query(PicturebookProject).filter_by(project_id=str(context["project_id"])).one_or_none()
            if project is None:
                raise ValueError("片头节点缺少故事项目")
            adaptation_query = session.query(StoryAdaptationRecord).filter_by(
                project_id=str(context["project_id"]),
            )
            if context.get("adaptation_id"):
                adaptation_query = adaptation_query.filter_by(
                    adaptation_id=str(context["adaptation_id"]),
                )
            else:
                adaptation_query = adaptation_query.filter_by(is_current=True)
            adaptation = adaptation_query.order_by(StoryAdaptationRecord.id.desc()).first()
            source = (
                session.query(FairyTaleSourceRecord)
                .filter_by(
                    source_id=str(adaptation.source_id or "") if adaptation is not None else "",
                )
                .one_or_none()
            )
            story_title_zh, story_title_en, story_summary, story_intro = channel_intro_story_text(
                session, project=project, adaptation=adaptation, source=source, chat=self._intro_chat()
            )
            variants = (
                session.query(PicturebookDeliveryVariant)
                .filter_by(
                    project_id=str(context["project_id"]),
                )
                .order_by(PicturebookDeliveryVariant.id.desc())
                .all()
            )
            by_language: dict[str, PicturebookDeliveryVariant] = {}
            for item in variants:
                by_language.setdefault(str(item.language), item)
            cover = next(
                (
                    asset
                    for asset in session.query(PicturebookAsset)
                    .filter_by(project_id=str(context["project_id"]))
                    .order_by(PicturebookAsset.id.desc())
                    .all()
                    if (asset.asset_metadata or {}).get("cover_kind") == "landscape_opening"
                ),
                None,
            )
            if cover is None:
                raise ValueError("横版封面资产缺失，不能生成频道片头")
            packages = {}
            outro_packages = {}
            reused: list[str] = []
            for language, title, subtitle_key in (
                ("zh", story_title_zh, "subtitle_zh"),
                ("en", story_title_en, "subtitle_en"),
            ):
                variant = by_language.get(language)
                if variant is None:
                    continue
                snapshot = self._load_delivery_variant_snapshot(session, variant.delivery_variant_id)
                narration_prompt = fairy_tale_narration_prompt(language)
                variant_policy = dict(variant.asset_reuse_policy_json or {})
                chapter_key = str(
                    variant_policy.get("chapter_key") or (adaptation.source_id if adaptation is not None else "") or ""
                )
                if not is_odyssey_chapter_key(chapter_key):
                    chapter_key = ""  # a standalone story's own ID, not a series chapter
                intro_text = build_channel_intro_text(
                    title,
                    story_summary="" if chapter_key else story_summary,
                    language=language,
                    chapter_key=chapter_key or None,
                    chapter_beats=list((adaptation.narrative_beats_json if adaptation is not None else []) or []),
                    intro=story_intro,
                )
                existing = latest_channel_intro_package(
                    session,
                    project_id=str(context["project_id"]),
                    episode_id=episode_id,
                    language=language,
                    voice=snapshot.voice.voice,
                    speed=snapshot.voice.speed,
                    narration_prompt=narration_prompt,
                )
                if existing is not None and getattr(existing, subtitle_key) != intro_text:
                    existing = None
                if existing is not None:
                    packages[language] = existing
                    reused.append(existing.asset_id)
                else:
                    audio = _invoke_tts_provider(
                        _default_tts_provider,
                        intro_text,
                        snapshot.voice.voice,
                        snapshot.voice.speed,
                        narration_prompt,
                    )
                    packages[language] = persist_channel_intro_audio(
                        session,
                        project_id=str(context["project_id"]),
                        episode_id=episode_id,
                        visual_version_id=visual.visual_version_id,
                        audio=audio,
                        landscape_transition_path=cover.path,
                        voice=snapshot.voice.voice,
                        speed=snapshot.voice.speed,
                        narration_prompt=narration_prompt,
                        subtitle_zh=intro_text if language == "zh" else "",
                        subtitle_en=intro_text if language == "en" else "",
                        language=language,
                    )
                outro_text = build_channel_outro_text(language)
                existing_outro = latest_channel_outro_package(
                    session,
                    project_id=str(context["project_id"]),
                    episode_id=episode_id,
                    language=language,
                    voice=snapshot.voice.voice,
                    speed=snapshot.voice.speed,
                    narration_prompt=narration_prompt,
                )
                outro_key = "subtitle_en" if language == "en" else "subtitle_zh"
                if existing_outro is not None and getattr(existing_outro, outro_key) == outro_text:
                    outro_packages[language] = existing_outro
                    reused.append(existing_outro.asset_id)
                else:
                    outro_audio = _invoke_tts_provider(
                        _default_tts_provider,
                        outro_text,
                        snapshot.voice.voice,
                        snapshot.voice.speed,
                        narration_prompt,
                    )
                    outro_packages[language] = persist_channel_outro_audio(
                        session,
                        project_id=str(context["project_id"]),
                        episode_id=episode_id,
                        visual_version_id=visual.visual_version_id,
                        audio=outro_audio,
                        landscape_transition_path=cover.path,
                        voice=snapshot.voice.voice,
                        speed=snapshot.voice.speed,
                        narration_prompt=narration_prompt,
                        subtitle_zh=outro_text if language == "zh" else "",
                        subtitle_en=outro_text if language == "en" else "",
                        language=language,
                    )
            if not packages:
                raise ValueError("片头节点缺少可用的中英文交付分支")
            episode_no = self._require_episode_no(session, episode_id)
            artifact_ids = [package.asset_id for package in (*packages.values(), *outro_packages.values())]
            output_paths = {f"audio_{language}": package.audio_path for language, package in packages.items()}
            output_paths.update(
                {f"outro_audio_{language}": package.audio_path for language, package in outro_packages.items()}
            )
            output_paths["cover"] = cover.path
            report = record_fairy_tale_production_node_report(
                session,
                delivery_variant_id=str(context["delivery_variant_id"]),
                episode_no=episode_no,
                node_type="channel_intro",
                node_key=str(context["node_key"]),
                artifact_ids=artifact_ids,
                reused_asset_ids=reused,
                output_paths=output_paths,
                errors=[],
            )
            return {
                "status": report["status"],
                "artifact_ids": artifact_ids,
                "reused_asset_ids": reused,
                "output_paths": output_paths,
                "intro_languages": sorted(packages),
                "outro_languages": sorted(outro_packages),
                "report": report,
            }

    def _handle_subtitle_timeline_node(self, **context: Any) -> dict[str, Any]:
        from taletoon.db.models import PicturebookDeliveryVariant, PicturebookProductionNode
        from taletoon.picturebook.video_composer import (
            build_fairy_tale_packaging_subtitle_node,
            build_fairy_tale_subtitle_timeline_node,
        )

        episode_id = self._episode_id_from_node_context(str(context["node_type"]), str(context["node_key"]))
        if episode_id is None:
            raise RuntimeError("subtitle_timeline 节点缺少 episode_id。")
        with session_scope(self._database_url) as session:
            node = session.get(PicturebookProductionNode, int(context["node_id"]))
            if node is None:
                raise ValueError(f"production node {context['node_id']} 不存在")
            snapshot = self._load_delivery_variant_snapshot(session, str(context["delivery_variant_id"]))
            output_relative_dir = self._node_output_relative_dir(
                session,
                delivery_variant_id=str(context["delivery_variant_id"]),
                node_type=str(context["node_type"]),
                node_key=str(context["node_key"]),
            )
            variant = (
                session.query(PicturebookDeliveryVariant)
                .filter_by(delivery_variant_id=str(context["delivery_variant_id"]))
                .one()
            )
            if (variant.asset_reuse_policy_json or {}).get("packaging_only"):
                return build_fairy_tale_packaging_subtitle_node(
                    session,
                    project_id=str(context["project_id"]),
                    delivery_variant_id=str(context["delivery_variant_id"]),
                    episode_id=episode_id,
                    output_relative_dir=output_relative_dir,
                    idempotency_key=node.idempotency_key,
                )
            return build_fairy_tale_subtitle_timeline_node(
                session,
                project_id=str(context["project_id"]),
                delivery_variant_id=str(context["delivery_variant_id"]),
                episode_id=episode_id,
                config_snapshot=snapshot,
                output_relative_dir=output_relative_dir,
                idempotency_key=node.idempotency_key,
            )

    def _handle_video_compose_node(self, **context: Any) -> dict[str, Any]:
        from taletoon.db.models import PicturebookDeliveryVariant, PicturebookProductionNode
        from taletoon.picturebook.video_composer import (
            compose_fairy_tale_packaging_video_node,
            compose_fairy_tale_video_node,
        )

        episode_id = self._episode_id_from_node_context(str(context["node_type"]), str(context["node_key"]))
        if episode_id is None:
            raise RuntimeError("video_compose 节点缺少 episode_id。")
        with session_scope(self._database_url) as session:
            node = session.get(PicturebookProductionNode, int(context["node_id"]))
            if node is None:
                raise ValueError(f"production node {context['node_id']} 不存在")
            snapshot = self._load_delivery_variant_snapshot(session, str(context["delivery_variant_id"]))
            output_relative_dir = self._node_output_relative_dir(
                session,
                delivery_variant_id=str(context["delivery_variant_id"]),
                node_type=str(context["node_type"]),
                node_key=str(context["node_key"]),
            )
            variant = (
                session.query(PicturebookDeliveryVariant)
                .filter_by(delivery_variant_id=str(context["delivery_variant_id"]))
                .one()
            )
            if (variant.asset_reuse_policy_json or {}).get("packaging_only"):
                return compose_fairy_tale_packaging_video_node(
                    session,
                    project_id=str(context["project_id"]),
                    delivery_variant_id=str(context["delivery_variant_id"]),
                    episode_id=episode_id,
                    output_relative_dir=output_relative_dir,
                    idempotency_key=node.idempotency_key,
                )
            from taletoon.picturebook.video_composer import build_fairy_tale_subtitle_timeline_node

            build_fairy_tale_subtitle_timeline_node(
                session,
                project_id=str(context["project_id"]),
                delivery_variant_id=str(context["delivery_variant_id"]),
                episode_id=episode_id,
                config_snapshot=snapshot,
                output_relative_dir=output_relative_dir,
                idempotency_key=f"{node.idempotency_key}:subtitle",
            )
            return compose_fairy_tale_video_node(
                session,
                project_id=str(context["project_id"]),
                delivery_variant_id=str(context["delivery_variant_id"]),
                episode_id=episode_id,
                config_snapshot=snapshot,
                output_relative_dir=output_relative_dir,
                idempotency_key=node.idempotency_key,
                ffmpeg_runner=self._automatic_provider_seams.ffmpeg_runner,
            )

    def _handle_quality_check_node(self, **context: Any) -> dict[str, Any]:
        from taletoon.db.models import PicturebookDeliveryVariant
        from taletoon.picturebook.fairy_tale_reporting import (
            get_episode_manifest_entry,
            record_fairy_tale_production_node_report,
        )
        from taletoon.picturebook.video_composer import validate_segment_manifest

        episode_id = self._episode_id_from_node_context(str(context["node_type"]), str(context["node_key"]))
        if episode_id is None:
            raise RuntimeError("quality_check 节点缺少 episode_id。")
        with session_scope(self._database_url) as session:
            variant = (
                session.query(PicturebookDeliveryVariant)
                .filter_by(delivery_variant_id=str(context["delivery_variant_id"]))
                .one_or_none()
            )
            if variant is None:
                raise ValueError(f"delivery variant {context['delivery_variant_id']} 不存在")
            episode_no = self._require_episode_no(session, episode_id)
            episode_entry = get_episode_manifest_entry(
                variant.output_manifest_json,
                episode_no,
                chapter_run_id=(
                    str(context.get("chapter_run_id") or "")
                    or str((variant.asset_reuse_policy_json or {}).get("chapter_run_id") or "")
                    or None
                ),
            )
            nodes = dict(episode_entry.get("nodes") or {})
            compose_entry = nodes.get("video_compose") or nodes.get(str(context["node_key"]))
            if not compose_entry:
                raise RuntimeError("视频合成节点尚未写入产物清单，不能通过质量检查。")
            output_paths = dict(compose_entry.get("output_paths") or {})
            video_path = str(output_paths.get("video") or "")
            if not video_path or not Path(video_path).exists():
                raise RuntimeError("视频合成产物缺失，请修复视频节点后重试质量检查。")
            subtitle_path = str(output_paths.get("subtitle") or "")
            if not subtitle_path or not Path(subtitle_path).exists():
                raise RuntimeError("外置 SRT 字幕产物缺失，请修复字幕节点后重试质量检查。")
            packaging_only = bool((variant.asset_reuse_policy_json or {}).get("packaging_only"))
            manifest_path = str(output_paths.get("segment_manifest") or "")
            if packaging_only:
                source_media = dict((variant.asset_reuse_policy_json or {}).get("body_media") or {})
                source_video = str(dict(source_media.get(str(episode_no)) or {}).get("video") or "")
                if not Path(source_video).is_file():
                    raise RuntimeError("复用的正文视频缺失，不能通过包装交付质量检查。")
            else:
                if not manifest_path or not Path(manifest_path).exists():
                    raise RuntimeError("视频分段清单缺失，请修复视频节点后重试质量检查。")
                try:
                    validate_segment_manifest(json.loads(Path(manifest_path).read_text(encoding="utf-8")))
                except (OSError, json.JSONDecodeError, ValueError) as exc:
                    raise RuntimeError(f"视频分段清单校验失败: {exc}") from exc
            report = record_fairy_tale_production_node_report(
                session,
                delivery_variant_id=str(context["delivery_variant_id"]),
                episode_no=episode_no,
                node_type=str(context["node_type"]),
                node_key=str(context["node_key"]),
                artifact_ids=list(compose_entry.get("artifact_ids") or []),
                reused_asset_ids=list(compose_entry.get("reused_asset_ids") or []),
                output_paths={"video": video_path, "subtitle": subtitle_path},
                errors=[],
            )
        return {
            "status": report["status"],
            "artifact_ids": list(report.get("artifact_ids") or []),
            "reused_asset_ids": list(report.get("reused_asset_ids") or []),
            "output_paths": dict(report.get("output_paths") or {}),
            "report": report,
        }

    def _load_delivery_variant_snapshot(self, session: Session, delivery_variant_id: str) -> Any:
        from taletoon.db.models import PicturebookDeliveryVariant
        from taletoon.picturebook.production_models import load_production_config_snapshot

        variant = (
            session.query(PicturebookDeliveryVariant).filter_by(delivery_variant_id=delivery_variant_id).one_or_none()
        )
        if variant is None:
            raise ValueError(f"delivery variant {delivery_variant_id} 不存在")
        return load_production_config_snapshot(
            variant.language,
            variant.production_config_snapshot_json,
        )

    def _node_output_relative_dir(
        self,
        session: Session,
        *,
        delivery_variant_id: str,
        node_type: str,
        node_key: str,
    ) -> str:
        episode_id = self._episode_id_from_node_context(node_type, node_key)
        if episode_id is None:
            return f"variants/{delivery_variant_id}"
        episode_no = self._require_episode_no(session, episode_id)
        return f"variants/{delivery_variant_id}/ep{episode_no:02d}"

    def _require_episode_no(self, session: Session, episode_id: str) -> int:
        from taletoon.db.models import StoryEpisodeRecord

        episode = session.query(StoryEpisodeRecord).filter_by(episode_id=episode_id).one_or_none()
        if episode is None:
            raise ValueError(f"episode {episode_id} 不存在")
        return int(episode.episode_no)

    def _episode_id_from_node_context(self, node_type: str, node_key: str) -> str | None:
        parts = node_key.split(":")
        if (
            node_type
            in {
                "cover_generation",
                "channel_intro",
                "comic_page_image",
                "tts_segment",
                "subtitle_timeline",
                "video_compose",
                "quality_check",
                "localization_script",
            }
            and len(parts) >= 2
        ):
            return parts[1]
        return None

    def _third_node_key_part(self, node_key: str) -> str | None:
        parts = node_key.split(":")
        if len(parts) < 3:
            return None
        return ":".join(parts[2:]).split(":run:", 1)[0]
