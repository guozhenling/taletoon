"""Project creation, story drafts, episode plans and storyboards."""

from __future__ import annotations

import hashlib

from fastapi import APIRouter
from sqlalchemy.exc import IntegrityError

from taletoon.api.fairy_tale.common import (
    AcceptRequest,
    AutonomousProductionRequest,
    EpisodePlanRequest,
    FairyTaleProjectCreateRequest,
    StoryDraftRequest,
    _http_400,
    _http_404,
    _http_409,
    _http_422,
    _planning_error_http,
    _quality_gate_error,
    _require_providers_ready,
    _resolve_production_source,
    _seed_sources,
)
from taletoon.config import Settings
from taletoon.db.models import (
    PicturebookProject,
)
from taletoon.db.session import session_scope
from taletoon.picturebook.fairy_tale_models import StorySourceReviewStatus
from taletoon.picturebook.fairy_tale_prompts import ADAPTATION_PROMPT_VERSION
from taletoon.picturebook.fairy_tale_repositories import (
    create_story_adaptation,
    get_latest_adaptation,
    is_plan_stale,
    serialize_adaptation,
)
from taletoon.picturebook.fairy_tale_review_service import review_plan_contract
from taletoon.picturebook.fairy_tale_service import (
    FairyTalePlanningError,
    build_adaptation_draft,
    build_episode_plan,
    compute_plan_hash,
    estimate_costs,
)
from taletoon.picturebook.schemas import ProjectStatus
from taletoon.story_library.fidelity import evaluate_fidelity
from taletoon.workbench.runner import (
    runner,
)

router = APIRouter()


def _ft():
    """The facade module, looked up at call time so tests can patch names on it."""
    from taletoon.api import fairy_tale_routes

    return fairy_tale_routes


@router.post("/fairy-tale-projects", summary="创建童话漫画项目")
def create_fairy_tale_project(
    request: FairyTaleProjectCreateRequest,
    *,
    project_id: str | None = None,
) -> dict:
    with session_scope(Settings().database_url) as session:
        _seed_sources(session)
        try:
            source, origin_kind, source_version = _resolve_production_source(session, request.source_id)
        except ValueError as exc:
            raise _http_400(str(exc)) from exc
        if source.public_domain_review_status is not StorySourceReviewStatus.REVIEWED:
            raise _http_400("来源未通过审核，不能创建童话漫画项目")
        project = PicturebookProject(
            project_id=project_id or f"ft_{__import__('uuid').uuid4().hex[:16]}",
            title=f"童话漫画-{source.title_zh}",
            target_word="",
            target_word_cn="",
            age_range=request.age_range,
            template_id="fairy_tale_comic_v2",
            generation_mode="fairy_tale_comic_v2",
            project_kind="fairy_tale_comic_v2",
            story_library_id=request.source_id if origin_kind != "builtin" else None,
            story_library_version_id=source_version,
            story_source_kind=origin_kind,
            aspect_ratio=request.aspect_ratio,
            status=ProjectStatus.DRAFT.value,
            story_brief={
                "source_id": request.source_id,
                "source_title_zh": source.title_zh,
                "source_title_en": source.title_en,
                "story_library_id": request.source_id if origin_kind != "builtin" else None,
                "story_library_version_id": source_version,
                "story_source_kind": origin_kind,
                "age_range": request.age_range,
                "narration_language": request.narration_language,
                "pacing_preference": request.pacing_preference,
                "visual_style": request.visual_style,
                "visual_style_preset": request.visual_style_preset,
                "character_visual_direction": request.character_visual_direction,
                "reference_report_id": request.reference_report_id,
            },
            character_bible={"source": "fairy_tale_comic_v2"},
            style_bible={"preset": request.visual_style_preset, "aspect_ratio": request.aspect_ratio},
        )
        session.add(project)
        if origin_kind != "builtin":
            from taletoon.db.models import StoryLibraryProjectLink

            session.add(
                StoryLibraryProjectLink(
                    story_id=request.source_id, version_id=source_version, project_id=project.project_id
                )
            )
        session.flush()
        return {
            "project_id": project.project_id,
            "source_id": request.source_id,
            "project_kind": "fairy_tale_comic_v2",
            "status": project.status,
            "story_library_version_id": source_version,
        }


@router.post("/fairy-tale-projects/autonomous-production", summary="提交双语童话漫画自动生产")
def create_autonomous_fairy_tale_production(request: AutonomousProductionRequest) -> dict:
    from taletoon.picturebook.production_models import normalize_fairy_tale_creative_settings
    from taletoon.picturebook.production_repositories import (
        AutonomousProductionIdempotencyConflictError,
        assert_autonomous_submission_identity,
        find_autonomous_production_task,
        get_autonomous_production_submission,
    )

    try:
        settings = normalize_fairy_tale_creative_settings(request.settings)
    except ValueError as exc:
        raise _http_400(str(exc)) from exc

    canonical_key = request.idempotency_key or (f"fairy-tale-autonomous:{request.source_id}:{settings.config_hash}")
    with session_scope(Settings().database_url) as session:
        submission = get_autonomous_production_submission(
            session,
            idempotency_key=canonical_key,
        )
        if submission is not None:
            try:
                assert_autonomous_submission_identity(
                    submission,
                    source_id=request.source_id,
                    settings_snapshot_hash=settings.config_hash,
                )
            except AutonomousProductionIdempotencyConflictError as exc:
                raise _http_409(str(exc)) from exc
        existing = find_autonomous_production_task(session, idempotency_key=canonical_key)
        if existing is not None:
            payload = dict(existing.input_payload or {})
            return {
                "task_id": existing.task_id,
                "project_id": str(payload.get("project_id") or ""),
                "settings_snapshot_hash": str(payload.get("settings_snapshot_hash") or ""),
            }

    _require_providers_ready()

    project_id = "ft_auto_" + hashlib.sha256(canonical_key.encode("utf-8")).hexdigest()[:16]
    project_request = FairyTaleProjectCreateRequest(
        source_id=request.source_id,
        pacing_preference=settings.pacing,
        visual_style=settings.visual_style or "preschool storybook",
        visual_style_preset=settings.visual_style_preset,
        character_visual_direction=settings.character_visual_direction,
        aspect_ratio=settings.aspect_ratio,
        reference_report_id=settings.reference_report_id,
    )
    try:
        project = create_fairy_tale_project(project_request, project_id=project_id)
    except IntegrityError:
        with session_scope(Settings().database_url) as session:
            existing_project = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
            if existing_project is None:
                raise
            project_source_id = str(
                (existing_project.story_brief or {}).get("source_id") or existing_project.story_library_id or ""
            )
            if project_source_id != request.source_id:
                raise _http_409("幂等键已用于不同的童话来源") from None
            project = {"project_id": existing_project.project_id}
    try:
        task = runner.submit_fairy_tale_autonomous_job(
            project["project_id"],
            request.source_id,
            settings,
            idempotency_key=canonical_key,
            new_production_version=request.new_production_version,
            target_page_numbers=request.target_page_numbers,
            confirm_script=(
                request.confirm_script if request.confirm_script is not None else Settings().script_confirmation
            ),
        )
    except AutonomousProductionIdempotencyConflictError as exc:
        raise _http_409(str(exc)) from exc
    except ValueError as exc:
        raise _http_400(str(exc)) from exc
    return {
        "task_id": task["task_id"],
        "project_id": task["project_id"],
        "settings_snapshot_hash": task["settings_snapshot_hash"],
    }


@router.post("/{project_id}/story-draft", summary="生成完整改编故事草稿")
def story_draft(project_id: str, request: StoryDraftRequest) -> dict:
    with session_scope(Settings().database_url) as session:
        project = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
        if project is None:
            raise _http_404("项目不存在")
        brief = dict(project.story_brief or {})
        source_id = brief.get("source_id", "")
        age_range = brief.get("age_range") or project.age_range or "3-5"
        narration_language = request.narration_language or brief.get("narration_language", "en")
        pacing = request.pacing_preference or brief.get("pacing_preference", "auto")
        try:
            source, _, _ = _resolve_production_source(session, source_id)
            draft = build_adaptation_draft(
                source_id=source_id,
                age_range=age_range,
                narration_language=narration_language,
                pacing_preference=pacing,
                chat_json_fn=_ft()._runtime_chat_json,
                allow_preview_fallback=False,
                source_override=source,
            )
            draft = draft.model_copy(update={"source_version_id": source.source_version})
        except FairyTalePlanningError as exc:
            raise _http_422(str(exc)) from exc
        quality = _ft().evaluate_adaptation_quality(draft)
        fidelity = evaluate_fidelity(
            dict(source.story_contract),
            {"full_synopsis": draft.full_synopsis, "summary": " ".join(node.summary for node in draft.story_map)},
        )
        fidelity["production_eligible"] = not fidelity["blockers"]
        draft = draft.model_copy(
            update={
                "fidelity_result": fidelity,
                "quality_result": quality,
                "source_beat_coverage": quality["source_beat_coverage"],
            }
        )
        plan_hash = compute_plan_hash(draft)
        record = create_story_adaptation(session, project_id=project_id, draft=draft, plan_hash=plan_hash)
        return {
            "project_id": project_id,
            "adaptation_id": record.adaptation_id,
            "version": record.version,
            "story_map": [n.model_dump() for n in draft.story_map],
            "full_synopsis": draft.full_synopsis,
            "character_bible": [c.model_dump() for c in draft.character_bible],
            "story_contract": draft.story_contract_snapshot,
            "fidelity_result": fidelity,
            "visual_bible": draft.visual_bible,
            "quality_result": quality,
            "source_beat_coverage": quality["source_beat_coverage"],
            "plan_hash": plan_hash,
        }


@router.post("/{project_id}/episode-plan", summary="生成自动分集与分镜草稿")
def episode_plan(project_id: str, request: EpisodePlanRequest) -> dict:
    with session_scope(Settings().database_url) as session:
        project = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
        if project is None:
            raise _http_404("项目不存在")
        latest = get_latest_adaptation(session, project_id)
        if latest is None:
            raise _http_400("请先生成故事草稿")
        project_source_id = dict(project.story_brief or {}).get("source_id", "")
        source_id = str(latest.source_id or project_source_id)
        draft = _ft()._restore_source_context(
            session, serialize_adaptation(latest, session=session), source_id, latest.source_version_id
        )
        pacing = request.pacing_preference or draft.pacing_preference or "auto"
        try:
            plan = build_episode_plan(
                draft, pacing_preference=pacing, chat_json_fn=_ft()._runtime_chat_json, allow_preview_fallback=False
            )
        except FairyTalePlanningError as exc:
            raise _http_422(str(exc)) from exc
        if plan.error is not None:
            raise _planning_error_http(plan)
        quality = _ft().evaluate_adaptation_quality(plan)
        independent_review = _ft().review_plan(plan)
        contract_review = review_plan_contract(plan)
        plan = plan.model_copy(
            update={
                "quality_result": quality,
                "independent_review": contract_review,
                "review_result": independent_review.model_dump(),
                "planning_prompt_versions": {
                    "adaptation": ADAPTATION_PROMPT_VERSION,
                    "episode": "fairy_tale_v3_episode_v1",
                    "storyboard": "fairy_tale_v3_storyboard_v1",
                    "review": independent_review.reviewer_version,
                },
                "source_beat_coverage": quality["source_beat_coverage"],
            }
        )
        plan_hash = compute_plan_hash(plan)
        record = create_story_adaptation(session, project_id=project_id, draft=plan, plan_hash=plan_hash)
        costs = estimate_costs(plan)
        return {
            "project_id": project_id,
            "adaptation_id": record.adaptation_id,
            "version": record.version,
            "plan_hash": plan_hash,
            "episodes": [
                {
                    "episode_no": ep.episode_no,
                    "title": ep.title,
                    "start_story_beat_id": ep.start_story_beat_id,
                    "end_story_beat_id": ep.end_story_beat_id,
                    "summary": ep.summary,
                    "ending_type": ep.ending_type.value,
                    "is_final_episode": ep.is_final_episode,
                    "estimated_duration_seconds": ep.estimated_duration_seconds,
                    "estimated_image_count": ep.estimated_image_count,
                    "frame_count": len(ep.frames),
                    "episode_hash": ep.episode_hash,
                }
                for ep in plan.episodes
            ],
            "quality_result": quality,
            "review_result": independent_review.model_dump(),
            "cost_estimate": costs,
        }


@router.post("/{project_id}/episode-plan-task", summary="异步生成自动分集与分镜草稿")
def episode_plan_task(project_id: str, request: EpisodePlanRequest) -> dict:
    """Submit planning work to the shared task center instead of holding HTTP open."""
    try:
        return runner.submit_fairy_tale_episode_plan(
            project_id=project_id,
            pacing_preference=request.pacing_preference,
        )
    except ValueError as exc:
        raise _http_400(str(exc)) from exc


@router.get("/{project_id}/storyboard", summary="读取已保存的故事、剧集与分镜版本")
def get_storyboard(project_id: str) -> dict:
    with session_scope(Settings().database_url) as session:
        project = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
        if project is None:
            raise _http_404("项目不存在")
        latest = get_latest_adaptation(session, project_id)
        if latest is None:
            raise _http_400("尚无故事草稿")
        draft = _ft()._restore_source_context(
            session,
            serialize_adaptation(latest, session=session),
            dict(project.story_brief or {}).get("source_id", ""),
            latest.source_version_id,
        )
        return {
            "project_id": project_id,
            "adaptation_id": latest.adaptation_id,
            "version": latest.version,
            "status": latest.status,
            "plan_hash": latest.plan_hash,
            "story_map": [n.model_dump() for n in draft.story_map],
            "story_contract": draft.story_contract_snapshot,
            "fidelity_result": draft.fidelity_result,
            "visual_bible": draft.visual_bible,
            "generation_diagnostics": draft.generation_diagnostics,
            "source_beat_coverage": draft.source_beat_coverage,
            "quality_result": draft.quality_result,
            "episodes": [
                {
                    "episode_no": ep.episode_no,
                    "title": ep.title,
                    "start_story_beat_id": ep.start_story_beat_id,
                    "end_story_beat_id": ep.end_story_beat_id,
                    "summary": ep.summary,
                    "ending_type": ep.ending_type.value,
                    "is_final_episode": ep.is_final_episode,
                    "frames": [f.model_dump() for f in ep.frames],
                }
                for ep in draft.episodes
            ],
        }


@router.post("/{project_id}/storyboard/accept", summary="确认指定故事/分镜计划版本")
def accept_storyboard(project_id: str, request: AcceptRequest) -> dict:
    with session_scope(Settings().database_url) as session:
        project = session.query(PicturebookProject).filter_by(project_id=project_id).one_or_none()
        if project is None:
            raise _http_404("项目不存在")
        latest = get_latest_adaptation(session, project_id)
        if latest is None:
            raise _http_400("尚无故事草稿，不能确认")
        if latest.adaptation_id != request.adaptation_id:
            raise _http_409("adaptation_id 不是最新版本，请刷新后确认")
        if is_plan_stale(session, project_id, request.plan_hash):
            raise _http_409("计划已过期，请基于最新版本重新确认")
        # quality gate: blocked plans cannot be confirmed
        project_source_id = dict(project.story_brief or {}).get("source_id", "")
        source_id = str(latest.source_id or project_source_id)
        draft = _ft()._restore_source_context(
            session,
            serialize_adaptation(latest, session=session),
            source_id,
            latest.source_version_id,
        )
        if draft.fidelity_result and not draft.fidelity_result.get("production_eligible"):
            raise _http_400("来源忠实性门禁未通过，不能确认生产")
        quality = _ft().evaluate_adaptation_quality(draft)
        independent_review = _ft().review_plan(draft)
        if quality["blocked"] or independent_review.blocked:
            raise _quality_gate_error(quality, independent_review)
        confirmed = _ft().confirm_adaptation(session, latest.adaptation_id, quality_result=quality)
        project.status = ProjectStatus.PLANNED.value
        session.flush()
        return {
            "project_id": project_id,
            "adaptation_id": confirmed.adaptation_id,
            "version": confirmed.version,
            "status": confirmed.status,
            "plan_hash": confirmed.plan_hash,
        }
