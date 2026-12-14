"""童话漫画短片 v2 API 路由。

The routes live in ``taletoon.api.fairy_tale`` (one module per resource); this
module assembles them, in their original order, under ``/picturebooks``, and
re-exports the names other modules and tests use. Tests patch helpers such as
``_runtime_chat_json`` here; the route modules look them up on this module at
call time, so a patch here applies everywhere.

预览阶段（来源/草稿/分集/分镜/确认）不触发任何图片、TTS、视频 provider 调用。
"""

from __future__ import annotations

from fastapi import APIRouter

from taletoon.api.fairy_tale import automatic, delivery, jobs, library, story, visual
from taletoon.api.fairy_tale.automatic import (  # noqa: F401  (re-exported)
    _chapter_production_task_id,
    _serialize_series_chapter,
    automatic_production_details,
    continue_series_chapter,
    migrate_series_chapter_visual_version,
    pause_automatic_production,
    resume_automatic_production,
    retry_automatic_production,
    series_chapter_character_preparation,
    series_chapter_storyboard,
    series_overview,
    submit_automatic_chapter_production,
    submit_automatic_series_production,
)
from taletoon.api.fairy_tale.common import (  # noqa: F401  (re-exported; tests patch names here)
    _FORBIDDEN_TEACHING_FIELDS,
    _SEEDED_DATABASES,
    AcceptRequest,
    AutomaticProductionRequest,
    AutomaticRetryRequest,
    AutomaticSeriesProductionRequest,
    AutonomousProductionRequest,
    CharacterDesignGenerateRequest,
    ComicPageApproveRequest,
    ComicPlanRequest,
    DeliveryVariantCreateRequest,
    EpisodePlanRequest,
    FairyTaleProjectCreateRequest,
    LocalizedSegmentUpdateRequest,
    PageTurnRecomposeRequest,
    ProductionJobRequest,
    StoryDraftRequest,
    VisualVersionApproveRequest,
    VisualVersionCreateRequest,
    _automatic_http_error,
    _chapter_visual_version_lock_detail,
    _http_400,
    _http_404,
    _http_409,
    _http_422,
    _picturebook_asset_preview_url,
    _planning_error_http,
    _quality_gate_error,
    _require_providers_ready,
    _resolve_production_source,
    _resolve_safe_picturebook_asset_path,
    _restore_source_context,
    _runtime_chat_json,
    _seed_sources,
    _serialize_chapter_target,
    _submit_automatic_production,
    runner,
)
from taletoon.api.fairy_tale.delivery import (  # noqa: F401  (re-exported)
    __all__,
    _serialize_delivery_variant,
    compose_delivery_variant,
    create_delivery_variant_route,
    download_readable_delivery_file,
    download_readable_delivery_zip,
    generate_delivery_tts,
    get_delivery_variant_route,
    import_narration_revision_srt,
    list_delivery_variants,
    readable_delivery_manifest,
    recompose_delivery_variant_with_page_turn,
    update_delivery_segment,
)
from taletoon.api.fairy_tale.jobs import (  # noqa: F401  (re-exported)
    _production_task_for_project,
    cancel_production_job,
    create_production_job,
    get_production_job,
    pause_production_job,
    resume_production_job,
    retry_failed_production_job,
)
from taletoon.api.fairy_tale.library import (  # noqa: F401  (re-exported)
    archive_fairy_tale_project,
    delete_fairy_tale_project,
    fairy_tale_comic_view,
    fairy_tale_workbench_detail,
    get_source_detail,
    list_fairy_tale_projects,
    list_fairy_tale_voices_route,
    list_source_projects,
    list_sources,
    preview_fairy_tale_voice,
    preview_picturebook_asset,
    production_status,
    restore_fairy_tale_project,
)
from taletoon.api.fairy_tale.story import (  # noqa: F401  (re-exported)
    accept_storyboard,
    create_autonomous_fairy_tale_production,
    create_fairy_tale_project,
    episode_plan,
    episode_plan_task,
    get_storyboard,
    story_draft,
)
from taletoon.api.fairy_tale.visual import (  # noqa: F401  (re-exported)
    _serialize_comic_page,
    _serialize_visual_version,
    approve_comic_page,
    approve_visual_version_endpoint,
    create_comic_page_plan,
    create_visual_version_endpoint,
    generate_character_designs,
    inherit_visual_version_assets,
    list_comic_pages,
    list_visual_versions,
)
from taletoon.picturebook.fairy_tale_quality import evaluate_adaptation_quality  # noqa: F401  (patch target)
from taletoon.picturebook.fairy_tale_repositories import confirm_adaptation  # noqa: F401  (patch target)
from taletoon.picturebook.fairy_tale_review_service import review_plan  # noqa: F401  (patch target)

router = APIRouter(prefix="/picturebooks", tags=["fairy-tale-comic"])
for _module in (automatic, library, visual, story, jobs, delivery):
    router.include_router(_module.router)
