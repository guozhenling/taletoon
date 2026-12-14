"""Submitting graph-based production, packaging, recompose and autonomous jobs."""

from __future__ import annotations

from typing import Any
import uuid

from taletoon.db.models import PicturebookProject
from taletoon.db.session import session_scope
from taletoon.db.workbench_repositories import (
    append_workbench_task_event,
    create_workbench_task,
)
from taletoon.picturebook.story_tasks import (
    build_picturebook_event_details,
    get_picturebook_generation_mode,
)
from taletoon.workbench.task_store import STAGE_VALIDATING, _get_task, _serialize_with_events


class ProductionSubmissionMixin:
    """Submitting graph-based production, packaging, recompose and autonomous jobs."""

    def submit_series_chapter_production(
        self,
        *,
        series_id: str,
        chapter_key: str,
    ) -> dict:
        from taletoon.picturebook.series_production import get_chapter_continue_target

        with session_scope(self._database_url) as session:
            target = get_chapter_continue_target(
                session,
                series_id=series_id,
                chapter_key=chapter_key,
            )
            generation_mode = get_picturebook_generation_mode(session, target.project_id)
            if generation_mode != "fairy_tale_comic_v2":
                raise ValueError("系列章节生产仅支持童话漫画短片项目")
            variant_id = self._resolve_series_chapter_variant(
                session,
                project_id=target.project_id,
                series_id=series_id,
                chapter_key=chapter_key,
                chapter_run_id=target.run_id,
                adaptation_id=target.adaptation_id,
                episode_id=target.episode_id,
                episode_no=target.episode_no,
                visual_version_id=target.visual_version_id,
            )
            identity = {
                "series_id": series_id,
                "chapter_key": chapter_key,
                "chapter_run_id": target.run_id,
                "adaptation_id": target.adaptation_id,
                "episode_id": target.episode_id,
                "episode_no": target.episode_no,
                "visual_version_id": target.visual_version_id,
                "production_scope": "episode",
                "target_boundary": {
                    "series_id": series_id,
                    "chapter_key": chapter_key,
                    "chapter_run_id": target.run_id,
                    "episode_id": target.episode_id,
                    "visual_version_id": target.visual_version_id,
                },
                "series_chapter": True,
            }

        return self._submit(
            task_type="picturebook_production_job",
            input_payload={
                "project_id": target.project_id,
                "generation_mode": generation_mode,
                "delivery_variant_id": variant_id,
                "variant_id": variant_id,
                **identity,
            },
            input_summary={
                "project_id": target.project_id,
                "generation_mode": generation_mode,
                "delivery_variant_id": variant_id,
                "series_id": series_id,
                "chapter_key": chapter_key,
                "chapter_run_id": target.run_id,
            },
            worker=self._run_picturebook_production_job,
            worker_kwargs={
                "project_id": target.project_id,
                "variant_id": variant_id,
                "episode_no": target.episode_no,
                "production_stage": None,
            },
            kickoff_message=f"任务已创建，等待续制章节 {chapter_key}",
            kickoff_details=build_picturebook_event_details(
                project_id=target.project_id,
                generation_mode=generation_mode,
                extra=identity,
            ),
        )

    def submit_picturebook_production_job(
        self,
        project_id: str,
        variant_id: str,
        episode_no: int | None = None,
        production_stage: str | None = None,
    ) -> dict:
        from taletoon.picturebook.production_repositories import get_delivery_variant

        with session_scope(self._database_url) as session:
            project = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
            if project is None:
                raise ValueError("项目不存在")
            variant = get_delivery_variant(session, variant_id)
            if variant is None or variant.project_id != project_id:
                raise ValueError("交付版本不存在或不属于该项目")
            generation_mode = get_picturebook_generation_mode(session, project_id)

        production_scope = "full_story" if episode_no is None else "episode"
        if production_stage not in {None, "tts", "compose"}:
            raise ValueError("不支持的童话漫画生产阶段")
        return self._submit(
            task_type="picturebook_production_job",
            input_payload={
                "project_id": project_id,
                "generation_mode": generation_mode,
                "delivery_variant_id": variant_id,
                "variant_id": variant_id,
                "episode_no": episode_no,
                "production_scope": production_scope,
                "production_stage": production_stage,
            },
            input_summary={
                "project_id": project_id,
                "generation_mode": generation_mode,
                "delivery_variant_id": variant_id,
                "episode_no": episode_no,
                "production_stage": production_stage,
                "production_scope": production_scope,
            },
            worker=self._run_picturebook_production_job,
            worker_kwargs={
                "project_id": project_id,
                "variant_id": variant_id,
                "episode_no": episode_no,
                "production_stage": production_stage,
            },
            kickoff_message="任务已创建，等待执行童话漫画自动生产任务",
            kickoff_details=build_picturebook_event_details(
                project_id=project_id,
                generation_mode=generation_mode,
                extra={
                    "delivery_variant_id": variant_id,
                    "episode_no": episode_no,
                    "production_scope": production_scope,
                },
            ),
        )

    def submit_fairy_tale_page_turn_recompose_job(
        self,
        *,
        project_id: str,
        source_english_variant_id: str,
        page_turn: dict[str, Any],
        source_chinese_variant_id: str | None = None,
    ) -> dict:
        """Queue a fresh bilingual delivery that only recomposes final media."""
        from taletoon.picturebook.production_repositories import (
            create_page_turn_recompose_bilingual_delivery_variants,
        )

        task_id = uuid.uuid4().hex
        with session_scope(self._database_url) as session:
            english, chinese = create_page_turn_recompose_bilingual_delivery_variants(
                session,
                source_english_variant_id=source_english_variant_id,
                source_chinese_variant_id=source_chinese_variant_id,
                page_turn=page_turn,
            )
            if english.project_id != project_id:
                raise ValueError("来源交付版本不属于该项目")
            payload = {
                "project_id": project_id,
                "generation_mode": "fairy_tale_comic_v2",
                "delivery_variant_ids": {
                    "en": english.delivery_variant_id,
                    "zh": chinese.delivery_variant_id,
                },
                "delivery_variant_id": english.delivery_variant_id,
                "variant_id": english.delivery_variant_id,
                "recompose_only": True,
                "source_delivery_variant_ids": {
                    "en": source_english_variant_id,
                    "zh": str((chinese.asset_reuse_policy_json or {}).get("source_variant_id") or ""),
                },
            }
            create_workbench_task(
                session,
                task_id=task_id,
                task_type="fairy_tale_recompose",
                input_payload=payload,
                input_summary={
                    "project_id": project_id,
                    "delivery_variant_ids": payload["delivery_variant_ids"],
                    "recompose_only": True,
                },
            )
            append_workbench_task_event(
                session,
                task_id,
                level="info",
                stage=STAGE_VALIDATING,
                message="任务已创建，复用既有图片、旁白、字幕和频道片头重新合成翻页视频",
                details=build_picturebook_event_details(
                    project_id=project_id,
                    generation_mode="fairy_tale_comic_v2",
                    extra={"delivery_variant_ids": payload["delivery_variant_ids"], "recompose_only": True},
                ),
            )
        self._start_picturebook_production_thread(task_id)
        return self.get_task(task_id) or {"task_id": task_id}

    def submit_fairy_tale_autonomous_job(
        self,
        project_id: str,
        source_id: str,
        settings: Any,
        *,
        idempotency_key: str | None = None,
        new_production_version: bool = False,
        target_page_numbers: list[int] | None = None,
        confirm_script: bool = False,
    ) -> dict:
        """Submit one idempotent bilingual production graph with frozen settings.

        ``confirm_script`` stops the job after the storyboard until a person
        confirms the script (the API turns it on by default).
        """
        from taletoon.picturebook.production_models import FairyTaleCreativeSettings
        from taletoon.picturebook.production_repositories import (
            assert_autonomous_submission_identity,
            create_new_bilingual_delivery_variants,
            create_or_reuse_bilingual_delivery_variants,
            find_autonomous_production_task,
            get_autonomous_production_submission,
            reserve_autonomous_production_submission,
        )

        if not isinstance(settings, FairyTaleCreativeSettings):
            raise TypeError("settings must be FairyTaleCreativeSettings")
        canonical_key = idempotency_key or (f"fairy-tale-autonomous:{project_id}:{source_id}:{settings.config_hash}")
        task_id = uuid.uuid4().hex
        with session_scope(self._database_url) as session:
            submission = get_autonomous_production_submission(
                session,
                idempotency_key=canonical_key,
            )
            if submission is not None:
                assert_autonomous_submission_identity(
                    submission,
                    source_id=source_id,
                    settings_snapshot_hash=settings.config_hash,
                )
            existing = find_autonomous_production_task(
                session,
                idempotency_key=canonical_key,
            )
            if existing is not None:
                return _serialize_with_events(session, existing) | {
                    "project_id": str((existing.input_payload or {}).get("project_id") or ""),
                    "settings_snapshot_hash": str((existing.input_payload or {}).get("settings_snapshot_hash") or ""),
                }
            project = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
            if project is None:
                raise ValueError("项目不存在")
            project_source_id = str((project.story_brief or {}).get("source_id") or project.story_library_id or "")
            if project_source_id and project_source_id != source_id:
                raise ValueError("选择的童话来源与项目不一致")
            if get_picturebook_generation_mode(session, project_id) != "fairy_tale_comic_v2":
                raise ValueError("项目不是童话漫画短片")
            submission, is_owner = reserve_autonomous_production_submission(
                session,
                idempotency_key=canonical_key,
                task_id=task_id,
                project_id=project_id,
                source_id=source_id,
                settings_snapshot_hash=settings.config_hash,
            )
            if not is_owner:
                existing = _get_task(session, submission.task_id)
                if existing is None:
                    # The winner reserves the key before inserting the task. Give
                    # that transaction a short handoff window before declaring the
                    # submission unavailable.
                    import time

                    session.rollback()
                    for _ in range(50):
                        time.sleep(0.01)
                        with session_scope(self._database_url) as retry_session:
                            existing = _get_task(retry_session, submission.task_id)
                            if existing is not None:
                                return _serialize_with_events(retry_session, existing) | {
                                    "project_id": str((existing.input_payload or {}).get("project_id") or ""),
                                    "settings_snapshot_hash": str(
                                        (existing.input_payload or {}).get("settings_snapshot_hash") or ""
                                    ),
                                }
                if existing is not None:
                    return _serialize_with_events(session, existing) | {
                        "project_id": str((existing.input_payload or {}).get("project_id") or ""),
                        "settings_snapshot_hash": str(
                            (existing.input_payload or {}).get("settings_snapshot_hash") or ""
                        ),
                    }
                raise RuntimeError("自动生产任务正在初始化，请使用同一幂等键重试")
            if new_production_version and idempotency_key is None:
                raise ValueError("新制作版本必须提供唯一 idempotency_key")
            variant_factory = (
                create_new_bilingual_delivery_variants
                if new_production_version
                else create_or_reuse_bilingual_delivery_variants
            )
            english, chinese = variant_factory(
                session,
                project_id=project_id,
                settings=settings,
            )
            payload = {
                "project_id": project_id,
                "source_id": source_id,
                "generation_mode": "fairy_tale_comic_v2",
                "autonomous_idempotency_key": canonical_key,
                "settings_snapshot": settings.model_dump(mode="json"),
                "settings_snapshot_hash": settings.config_hash,
                "delivery_variant_ids": {
                    "en": english.delivery_variant_id,
                    "zh": chinese.delivery_variant_id,
                },
                # Existing readers continue to resolve the English branch.
                "delivery_variant_id": english.delivery_variant_id,
                "variant_id": english.delivery_variant_id,
                "production_scope": "full_story",
                "target_page_numbers": [int(page_no) for page_no in target_page_numbers or []],
                "new_production_version": new_production_version,
                "autonomous": True,
                "confirm_script": bool(confirm_script),
            }
            create_workbench_task(
                session,
                task_id=task_id,
                task_type="picturebook_production_job",
                input_payload=payload,
                input_summary={
                    "project_id": project_id,
                    "source_id": source_id,
                    "settings_snapshot_hash": settings.config_hash,
                    "delivery_variant_ids": payload["delivery_variant_ids"],
                    "autonomous": True,
                },
            )
            append_workbench_task_event(
                session,
                task_id,
                level="info",
                stage=STAGE_VALIDATING,
                message="任务已创建，等待执行双语童话漫画自动生产",
                details=build_picturebook_event_details(
                    project_id=project_id,
                    generation_mode="fairy_tale_comic_v2",
                    extra={
                        "settings_snapshot_hash": settings.config_hash,
                        "delivery_variant_ids": payload["delivery_variant_ids"],
                    },
                ),
            )

        self._start_picturebook_production_thread(task_id)
        task = self.get_task(task_id) or {
            "task_id": task_id,
        }
        return task | {
            "project_id": project_id,
            "settings_snapshot_hash": settings.config_hash,
        }
