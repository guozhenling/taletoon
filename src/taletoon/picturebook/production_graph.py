from __future__ import annotations

from collections.abc import Iterable, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from taletoon.db.models import (
    FairyTaleCharacterDesignSheet,
    FairyTaleComicPanel,
    FairyTaleNarrativeSegment,
    FairyTaleVisualVersion,
    PicturebookDeliveryVariant,
    PicturebookLocalizedSegment,
    PicturebookNarrationRevisionSegment,
    StoryAdaptationRecord,
    StoryEpisodeRecord,
)
from taletoon.picturebook.comic_panel_service import list_canonical_comic_pages
from taletoon.picturebook.fairy_tale_production import EpisodeNotConfirmedError
from taletoon.picturebook.production_models import (
    ProductionJobStatus,
    ProductionNode,
    ProductionNodeStatus,
)
from taletoon.picturebook.series_production import (
    SeriesChapterActionRequiredError,
    get_chapter_continue_target,
)


def build_full_story_graph(session: Session, project_id: str, variant_id: str) -> list[ProductionNode]:
    variant = _require_variant(session, project_id=project_id, variant_id=variant_id)
    adaptation = _require_adaptation(session, project_id=project_id)
    episodes = (
        session.execute(
            select(StoryEpisodeRecord)
            .where(StoryEpisodeRecord.adaptation_id == adaptation.adaptation_id)
            .where(StoryEpisodeRecord.status == "confirmed")
            .order_by(StoryEpisodeRecord.episode_no.asc(), StoryEpisodeRecord.id.asc())
        )
        .scalars()
        .all()
    )
    if not episodes:
        raise ValueError(f"project {project_id} has no confirmed episodes for adaptation {adaptation.adaptation_id}")
    _assert_adaptation_quality_unblocked(adaptation)
    visual = _require_visual_version(session, project_id=project_id, adaptation_id=adaptation.adaptation_id)
    _require_character_design_assets(session, visual_version_id=visual.visual_version_id)
    _require_series_chapter_forms(session, adaptation=adaptation, visual_version_id=visual.visual_version_id)
    return _build_graph(
        session,
        variant=variant,
        adaptation=adaptation,
        visual=visual,
        episodes=episodes,
    )


def build_episode_graph(
    session: Session,
    project_id: str,
    variant_id: str,
    episode_no: int,
) -> list[ProductionNode]:
    variant = _require_variant(session, project_id=project_id, variant_id=variant_id)
    adaptation = _require_adaptation(session, project_id=project_id)
    episode = session.execute(
        select(StoryEpisodeRecord)
        .where(StoryEpisodeRecord.adaptation_id == adaptation.adaptation_id)
        .where(StoryEpisodeRecord.episode_no == episode_no)
        .where(StoryEpisodeRecord.status == "confirmed")
        .limit(1)
    ).scalar_one_or_none()
    if episode is None:
        raise ValueError(
            f"project {project_id} has no confirmed episode {episode_no} for adaptation {adaptation.adaptation_id}"
        )
    _assert_adaptation_quality_unblocked(adaptation)
    visual = _require_visual_version(session, project_id=project_id, adaptation_id=adaptation.adaptation_id)
    _require_character_design_assets(session, visual_version_id=visual.visual_version_id)
    _require_series_chapter_forms(session, adaptation=adaptation, visual_version_id=visual.visual_version_id)
    return _build_graph(
        session,
        variant=variant,
        adaptation=adaptation,
        visual=visual,
        episodes=[episode],
    )


def build_series_chapter_graph(
    session: Session,
    *,
    series_id: str,
    chapter_key: str,
    variant_id: str,
) -> list[ProductionNode]:
    target = get_chapter_continue_target(
        session,
        series_id=series_id,
        chapter_key=chapter_key,
    )
    if target.stage != "production":
        raise SeriesChapterActionRequiredError(target)

    variant = _require_variant(
        session,
        project_id=target.project_id,
        variant_id=variant_id,
    )
    adaptation = session.execute(
        select(StoryAdaptationRecord).where(StoryAdaptationRecord.adaptation_id == target.adaptation_id).limit(1)
    ).scalar_one_or_none()
    if adaptation is None:
        raise ValueError(f"adaptation {target.adaptation_id} does not exist")
    episode = session.execute(
        select(StoryEpisodeRecord).where(StoryEpisodeRecord.episode_id == target.episode_id).limit(1)
    ).scalar_one_or_none()
    if episode is None:
        raise ValueError(f"episode {target.episode_id} does not exist")
    visual = session.execute(
        select(FairyTaleVisualVersion)
        .where(FairyTaleVisualVersion.visual_version_id == target.visual_version_id)
        .where(FairyTaleVisualVersion.project_id == target.project_id)
        .where(FairyTaleVisualVersion.adaptation_id == target.adaptation_id)
        .where(FairyTaleVisualVersion.status == "approved")
        .limit(1)
    ).scalar_one_or_none()
    if visual is None:
        raise ValueError(f"visual version {target.visual_version_id} is not approved for chapter {chapter_key}")
    _assert_adaptation_quality_unblocked(adaptation)
    scoped_nodes = _build_graph(
        session,
        variant=variant,
        adaptation=adaptation,
        visual=visual,
        episodes=[episode],
    )
    return _scope_graph_to_chapter_run(
        scoped_nodes,
        chapter_run_id=target.run_id,
        visual_version_id=target.visual_version_id,
    )


def build_bilingual_autonomous_graph(
    session: Session,
    *,
    project_id: str,
    english_variant_id: str,
    chinese_variant_id: str,
) -> list[ProductionNode]:
    """Compose both delivery branches under one parent task.

    English owns the approved visual work. Chinese retains its own localization,
    TTS, external subtitle, video, and quality nodes while depending on the
    shared English image nodes.
    """
    english_nodes = build_full_story_graph(session, project_id, english_variant_id)
    chinese_nodes = build_full_story_graph(session, project_id, chinese_variant_id)
    english_node_keys = {node.node_key for node in english_nodes}

    # ``story_plan`` and ``character_design`` are shared completed prerequisites.
    # Chinese image nodes intentionally disappear: its compose nodes reference the
    # identically keyed English image nodes left in the combined graph.
    combined = [
        *english_nodes,
        *[
            node
            for node in chinese_nodes
            if node.node_key not in english_node_keys and node.node_type != "comic_page_image"
        ],
    ]
    return _validate_graph(combined)


def build_fairy_tale_packaging_graph(
    session: Session,
    *,
    project_id: str,
    english_variant_id: str,
    chinese_variant_id: str,
    bilingual_english_variant_id: str | None = None,
) -> list[ProductionNode]:
    """Build only the new delivery wrapper around verified body media.

    The cover and Chinese channel intro are shared work owned by the English
    branch. Each language still owns its shifted SRT, final MP4, and quality
    check, while no body image, localization, or segment-TTS node is queued.
    """
    english = _require_variant(session, project_id=project_id, variant_id=english_variant_id)
    chinese = _require_variant(session, project_id=project_id, variant_id=chinese_variant_id)
    bilingual = (
        _require_variant(session, project_id=project_id, variant_id=bilingual_english_variant_id)
        if bilingual_english_variant_id
        else None
    )
    if (
        english.language != "en"
        or chinese.language != "zh"
        or chinese.base_variant_id != english_variant_id
        or (bilingual is not None and bilingual.language != "en")
    ):
        raise ValueError("包装任务需要同一制作版本的英文和中文交付分支")
    adaptation = _require_adaptation(session, project_id=project_id)
    visual = _require_visual_version(session, project_id=project_id, adaptation_id=adaptation.adaptation_id)
    episodes = (
        session.execute(
            select(StoryEpisodeRecord)
            .where(StoryEpisodeRecord.adaptation_id == adaptation.adaptation_id)
            .where(StoryEpisodeRecord.status == "confirmed")
            .order_by(StoryEpisodeRecord.episode_no.asc(), StoryEpisodeRecord.id.asc())
        )
        .scalars()
        .all()
    )
    if not episodes:
        raise ValueError("包装任务缺少已确认分集")

    nodes: list[ProductionNode] = []
    for episode in episodes:
        cover_key = f"cover_generation:{episode.episode_id}"
        intro_key = f"channel_intro:{episode.episode_id}"
        cover = _make_node(
            node_key=cover_key,
            node_type="cover_generation",
            idempotency_key=_idempotency_key(
                project_id=project_id,
                adaptation_id=adaptation.adaptation_id,
                variant_id=english.delivery_variant_id,
                episode_id=episode.episode_id,
                task_type="cover_generation",
                visual_version_id=visual.visual_version_id,
                config_hash=english.config_hash,
            ),
            max_attempts=_retry_limit(english),
        )
        intro = _make_node(
            node_key=intro_key,
            node_type="channel_intro",
            depends_on=(cover_key,),
            idempotency_key=_idempotency_key(
                project_id=project_id,
                adaptation_id=adaptation.adaptation_id,
                variant_id=english.delivery_variant_id,
                episode_id=episode.episode_id,
                task_type="channel_intro",
                config_hash=english.config_hash,
            ),
            max_attempts=_retry_limit(english),
        )
        nodes.extend([cover, intro])
        variant_entries = [("en", english), ("zh", chinese)]
        if bilingual is not None:
            variant_entries.append(("en_bilingual", bilingual))
        for variant_key, variant in variant_entries:
            subtitle_key = f"subtitle_timeline:{episode.episode_id}:{variant_key}"
            subtitle = _make_node(
                node_key=subtitle_key,
                node_type="subtitle_timeline",
                depends_on=(intro_key,),
                idempotency_key=_idempotency_key(
                    project_id=project_id,
                    adaptation_id=adaptation.adaptation_id,
                    variant_id=variant.delivery_variant_id,
                    episode_id=episode.episode_id,
                    task_type="subtitle_timeline",
                    language=variant.language,
                    config_hash=variant.config_hash,
                ),
                max_attempts=_retry_limit(variant),
            )
            compose = _make_node(
                node_key=f"video_compose:{episode.episode_id}:{variant_key}",
                node_type="video_compose",
                depends_on=(cover_key, intro_key, subtitle_key),
                idempotency_key=_idempotency_key(
                    project_id=project_id,
                    adaptation_id=adaptation.adaptation_id,
                    variant_id=variant.delivery_variant_id,
                    episode_id=episode.episode_id,
                    task_type="video_compose",
                    language=variant.language,
                    config_hash=variant.config_hash,
                ),
                max_attempts=_retry_limit(variant),
            )
            nodes.extend(
                [
                    subtitle,
                    compose,
                    _make_node(
                        node_key=f"quality_check:{episode.episode_id}:{variant_key}",
                        node_type="quality_check",
                        depends_on=(compose.node_key,),
                        idempotency_key=_idempotency_key(
                            project_id=project_id,
                            adaptation_id=adaptation.adaptation_id,
                            variant_id=variant.delivery_variant_id,
                            episode_id=episode.episode_id,
                            task_type="quality_check",
                            language=variant.language,
                            config_hash=variant.config_hash,
                        ),
                        max_attempts=_retry_limit(variant),
                    ),
                ]
            )
    return _validate_graph(nodes)


def build_fairy_tale_page_turn_recompose_graph(
    session: Session,
    *,
    project_id: str,
    english_variant_id: str,
    chinese_variant_id: str,
) -> list[ProductionNode]:
    """Build the media-only graph for a new page-turn delivery version."""
    english = _require_variant(session, project_id=project_id, variant_id=english_variant_id)
    chinese = _require_variant(session, project_id=project_id, variant_id=chinese_variant_id)
    if (
        english.language != "en"
        or chinese.language != "zh"
        or chinese.base_variant_id != english.delivery_variant_id
        or not (english.asset_reuse_policy_json or {}).get("recompose_only")
        or not (chinese.asset_reuse_policy_json or {}).get("recompose_only")
    ):
        raise ValueError("翻页重合成需要同一制作版本的双语媒体复用交付分支")
    adaptation = _require_adaptation(session, project_id=project_id)
    episodes = (
        session.execute(
            select(StoryEpisodeRecord)
            .where(StoryEpisodeRecord.adaptation_id == adaptation.adaptation_id)
            .where(StoryEpisodeRecord.status == "confirmed")
            .order_by(StoryEpisodeRecord.episode_no.asc(), StoryEpisodeRecord.id.asc())
        )
        .scalars()
        .all()
    )
    if not episodes:
        raise ValueError("翻页重合成缺少已确认分集")

    nodes: list[ProductionNode] = []
    for episode in episodes:
        for variant in (english, chinese):
            subtitle = _make_node(
                node_key=f"subtitle_timeline:{episode.episode_id}:{variant.language}",
                node_type="subtitle_timeline",
                idempotency_key=_idempotency_key(
                    project_id=project_id,
                    adaptation_id=adaptation.adaptation_id,
                    variant_id=variant.delivery_variant_id,
                    episode_id=episode.episode_id,
                    task_type="subtitle_timeline",
                    language=variant.language,
                    config_hash=variant.config_hash,
                ),
                max_attempts=_retry_limit(variant),
            )
            compose = _make_node(
                node_key=f"video_compose:{episode.episode_id}:{variant.language}",
                node_type="video_compose",
                depends_on=(subtitle.node_key,),
                idempotency_key=_idempotency_key(
                    project_id=project_id,
                    adaptation_id=adaptation.adaptation_id,
                    variant_id=variant.delivery_variant_id,
                    episode_id=episode.episode_id,
                    task_type="video_compose",
                    language=variant.language,
                    config_hash=variant.config_hash,
                ),
                max_attempts=_retry_limit(variant),
            )
            nodes.extend(
                [
                    subtitle,
                    compose,
                    _make_node(
                        node_key=f"quality_check:{episode.episode_id}:{variant.language}",
                        node_type="quality_check",
                        depends_on=(compose.node_key,),
                        idempotency_key=_idempotency_key(
                            project_id=project_id,
                            adaptation_id=adaptation.adaptation_id,
                            variant_id=variant.delivery_variant_id,
                            episode_id=episode.episode_id,
                            task_type="quality_check",
                            language=variant.language,
                            config_hash=variant.config_hash,
                        ),
                        max_attempts=_retry_limit(variant),
                    ),
                ]
            )
    return _validate_graph(nodes)


def build_autonomous_preparation_graph(
    *,
    project_id: str,
    delivery_variant_id: str,
    settings_hash: str,
) -> list[ProductionNode]:
    """Return real, dependency-ordered planning work for a fresh project."""
    story_key = f"story_plan:autonomous:{project_id}"
    review_key = f"script_review:autonomous:{project_id}"
    return _validate_graph(
        [
            _make_node(
                node_key=story_key,
                node_type="story_plan",
                idempotency_key=f"{project_id}|autonomous|{delivery_variant_id}|story_plan|{settings_hash}",
            ),
            # A person confirms the script here before any image is paid for
            # (passes at once when the production did not ask for confirmation).
            _make_node(
                node_key=review_key,
                node_type="script_review",
                depends_on=(story_key,),
                idempotency_key=f"{project_id}|autonomous|{delivery_variant_id}|script_review|{settings_hash}",
            ),
            _make_node(
                node_key=f"character_design:autonomous:{project_id}",
                node_type="character_design",
                depends_on=(review_key,),
                idempotency_key=f"{project_id}|autonomous|{delivery_variant_id}|character_design|{settings_hash}",
            ),
        ]
    )


def runnable_nodes(nodes: Sequence[ProductionNode]) -> list[ProductionNode]:
    graph = _validate_graph(nodes)
    nodes_by_key = {node.node_key: node for node in graph}
    runnable: list[ProductionNode] = []
    for node in graph:
        if not _is_runnable_candidate(node):
            continue
        if all(nodes_by_key[key].status == ProductionNodeStatus.succeeded for key in node.depends_on):
            runnable.append(node)
    return runnable


def aggregate_job_status(nodes: Sequence[ProductionNode]) -> ProductionJobStatus:
    graph = _validate_graph(nodes)
    if not graph:
        return ProductionJobStatus.queued
    statuses = [node.status for node in graph]
    if any(status == ProductionNodeStatus.running for status in statuses):
        return ProductionJobStatus.running
    if any(status in {ProductionNodeStatus.retryable_failed, ProductionNodeStatus.blocked} for status in statuses):
        return ProductionJobStatus.paused
    if all(status == ProductionNodeStatus.succeeded for status in statuses):
        return ProductionJobStatus.succeeded
    if any(status == ProductionNodeStatus.cancelled for status in statuses) and all(
        status in {ProductionNodeStatus.succeeded, ProductionNodeStatus.cancelled} for status in statuses
    ):
        return ProductionJobStatus.cancelled
    return ProductionJobStatus.queued


def retry_targets(nodes: Sequence[ProductionNode]) -> list[str]:
    graph = _validate_graph(nodes)
    nodes_by_key = {node.node_key: node for node in graph}
    targets: list[str] = []
    for node in graph:
        if not _is_retry_target_candidate(node):
            continue
        if all(nodes_by_key[key].status == ProductionNodeStatus.succeeded for key in node.depends_on):
            targets.append(node.node_key)
    return targets


def _build_graph(
    session: Session,
    *,
    variant: PicturebookDeliveryVariant,
    adaptation: StoryAdaptationRecord,
    visual: FairyTaleVisualVersion,
    episodes: Sequence[StoryEpisodeRecord],
) -> list[ProductionNode]:
    max_attempts = _retry_limit(variant)
    story_node = _make_node(
        node_key=f"story_plan:{adaptation.adaptation_id}",
        node_type="story_plan",
        idempotency_key=_idempotency_key(
            project_id=variant.project_id,
            adaptation_id=adaptation.adaptation_id,
            variant_id=variant.delivery_variant_id,
            task_type="story_plan",
            config_hash=variant.config_hash,
        ),
        status=ProductionNodeStatus.succeeded,
        max_attempts=max_attempts,
    )
    character_node = _make_node(
        node_key=f"character_design:{visual.visual_version_id}",
        node_type="character_design",
        depends_on=(story_node.node_key,),
        idempotency_key=_idempotency_key(
            project_id=variant.project_id,
            adaptation_id=adaptation.adaptation_id,
            variant_id=variant.delivery_variant_id,
            task_type="character_design",
            visual_version_id=visual.visual_version_id,
            config_hash=variant.config_hash,
        ),
        status=ProductionNodeStatus.succeeded,
        max_attempts=max_attempts,
    )
    nodes: list[ProductionNode] = [story_node, character_node]

    for episode in episodes:
        pages = list_canonical_comic_pages(
            session,
            episode_id=episode.episode_id,
            visual_version_id=visual.visual_version_id,
            status="confirmed",
        )
        if not pages:
            raise ValueError(
                f"episode {episode.episode_id} has no confirmed comic pages for visual version {visual.visual_version_id}"
            )
        cover_node = _make_node(
            node_key=f"cover_generation:{episode.episode_id}",
            node_type="cover_generation",
            depends_on=(story_node.node_key, character_node.node_key),
            idempotency_key=_idempotency_key(
                project_id=variant.project_id,
                adaptation_id=adaptation.adaptation_id,
                variant_id=variant.delivery_variant_id,
                episode_id=episode.episode_id,
                task_type="cover_generation",
                visual_version_id=visual.visual_version_id,
                config_hash=variant.config_hash,
            ),
            max_attempts=max_attempts,
        )
        intro_node = _make_node(
            node_key=f"channel_intro:{episode.episode_id}",
            node_type="channel_intro",
            depends_on=(cover_node.node_key,),
            idempotency_key=_idempotency_key(
                project_id=variant.project_id,
                adaptation_id=adaptation.adaptation_id,
                variant_id=variant.delivery_variant_id,
                episode_id=episode.episode_id,
                task_type="channel_intro",
                config_hash=variant.config_hash,
            ),
            max_attempts=max_attempts,
        )
        segments, has_localized_segments = _episode_segments(
            session,
            delivery_variant_id=variant.delivery_variant_id,
            language=variant.language,
            pages=pages,
        )
        if not segments:
            raise ValueError(
                f"episode {episode.episode_id} has no narrative segments for delivery variant {variant.delivery_variant_id}"
            )
        localization_node: ProductionNode | None = None
        tts_dependencies = (story_node.node_key,)
        if variant.language != "en":
            localization_node = _make_node(
                node_key=f"localization_script:{episode.episode_id}:{variant.language}",
                node_type="localization_script",
                depends_on=(story_node.node_key,),
                idempotency_key=_idempotency_key(
                    project_id=variant.project_id,
                    adaptation_id=adaptation.adaptation_id,
                    variant_id=variant.delivery_variant_id,
                    episode_id=episode.episode_id,
                    task_type="localization_script",
                    language=variant.language,
                    config_hash=variant.config_hash,
                ),
                status=(ProductionNodeStatus.succeeded if has_localized_segments else ProductionNodeStatus.pending),
                max_attempts=max_attempts,
            )
            tts_dependencies = (localization_node.node_key,)

        image_nodes: list[ProductionNode] = []
        for page in pages:
            image_nodes.append(
                _make_node(
                    node_key=f"page_image:{episode.episode_id}:{page.comic_page_id}",
                    node_type="comic_page_image",
                    depends_on=(story_node.node_key, character_node.node_key),
                    idempotency_key=_idempotency_key(
                        project_id=variant.project_id,
                        adaptation_id=adaptation.adaptation_id,
                        variant_id=variant.delivery_variant_id,
                        episode_id=episode.episode_id,
                        page_id=page.comic_page_id,
                        task_type="comic_page_image",
                        visual_version_id=visual.visual_version_id,
                        config_hash=variant.config_hash,
                    ),
                    max_attempts=max(max_attempts, 3),
                )
            )

        # No narration may begin until every image for the episode has passed
        # its page-level production gate. This turns a character/image failure
        # into a normal dependency block instead of a late video mismatch.
        tts_dependencies = (*tts_dependencies, *(node.node_key for node in image_nodes))

        tts_nodes: list[ProductionNode] = []
        for segment in segments:
            segment_id = _segment_id(segment)
            tts_nodes.append(
                _make_node(
                    node_key=f"tts_segment:{episode.episode_id}:{segment_id}",
                    node_type="tts_segment",
                    depends_on=tts_dependencies,
                    idempotency_key=_idempotency_key(
                        project_id=variant.project_id,
                        adaptation_id=adaptation.adaptation_id,
                        variant_id=variant.delivery_variant_id,
                        episode_id=episode.episode_id,
                        page_id=_segment_page_id(segment),
                        segment_id=segment_id,
                        task_type="tts_segment",
                        config_hash=variant.config_hash,
                    ),
                    max_attempts=max_attempts,
                )
            )

        subtitle_dependencies = (intro_node.node_key, *(node.node_key for node in tts_nodes))
        if localization_node is not None:
            subtitle_dependencies = (localization_node.node_key, *subtitle_dependencies)
        subtitle_node = _make_node(
            node_key=f"subtitle_timeline:{episode.episode_id}:{variant.language}",
            node_type="subtitle_timeline",
            depends_on=subtitle_dependencies,
            idempotency_key=_idempotency_key(
                project_id=variant.project_id,
                adaptation_id=adaptation.adaptation_id,
                variant_id=variant.delivery_variant_id,
                episode_id=episode.episode_id,
                task_type="subtitle_timeline",
                language=variant.language,
                config_hash=variant.config_hash,
            ),
            max_attempts=max_attempts,
        )
        compose_node = _make_node(
            node_key=f"video_compose:{episode.episode_id}:{variant.language}",
            node_type="video_compose",
            depends_on=tuple(
                [
                    cover_node.node_key,
                    intro_node.node_key,
                    *(node.node_key for node in image_nodes),
                    *(node.node_key for node in tts_nodes),
                    subtitle_node.node_key,
                ]
            ),
            idempotency_key=_idempotency_key(
                project_id=variant.project_id,
                adaptation_id=adaptation.adaptation_id,
                variant_id=variant.delivery_variant_id,
                episode_id=episode.episode_id,
                task_type="video_compose",
                language=variant.language,
                config_hash=variant.config_hash,
            ),
            max_attempts=max_attempts,
        )
        quality_node = _make_node(
            node_key=f"quality_check:{episode.episode_id}:{variant.language}",
            node_type="quality_check",
            depends_on=(compose_node.node_key,),
            idempotency_key=_idempotency_key(
                project_id=variant.project_id,
                adaptation_id=adaptation.adaptation_id,
                variant_id=variant.delivery_variant_id,
                episode_id=episode.episode_id,
                task_type="quality_check",
                language=variant.language,
                config_hash=variant.config_hash,
            ),
            max_attempts=max_attempts,
        )
        if localization_node is not None:
            nodes.append(localization_node)
        nodes.extend([cover_node, intro_node, *image_nodes, *tts_nodes, subtitle_node, compose_node, quality_node])

    return _validate_graph(nodes)


def _scope_graph_to_chapter_run(
    nodes: Sequence[ProductionNode],
    *,
    chapter_run_id: str,
    visual_version_id: str,
) -> list[ProductionNode]:
    scoped_keys = {node.node_key: f"{node.node_key}:run:{chapter_run_id}" for node in nodes}
    return [
        node.model_copy(
            update={
                "node_key": scoped_keys[node.node_key],
                "depends_on": tuple(scoped_keys[dependency] for dependency in node.depends_on),
                "idempotency_key": (
                    f"{node.idempotency_key}|chapter_run_id={chapter_run_id}"
                    f"|locked_visual_version_id={visual_version_id}"
                ),
            }
        )
        for node in nodes
    ]


def _require_variant(session: Session, *, project_id: str, variant_id: str) -> PicturebookDeliveryVariant:
    variant = session.execute(
        select(PicturebookDeliveryVariant).where(PicturebookDeliveryVariant.delivery_variant_id == variant_id).limit(1)
    ).scalar_one_or_none()
    if variant is None:
        raise ValueError(f"delivery variant {variant_id} does not exist")
    if variant.project_id != project_id:
        raise ValueError(f"delivery variant {variant_id} does not belong to project {project_id}")
    return variant


def _require_adaptation(session: Session, *, project_id: str) -> StoryAdaptationRecord:
    adaptation = session.execute(
        select(StoryAdaptationRecord)
        .where(StoryAdaptationRecord.project_id == project_id)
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
        raise ValueError(f"project {project_id} has no confirmed adaptation")
    return adaptation


def _assert_adaptation_quality_unblocked(adaptation: StoryAdaptationRecord) -> None:
    quality = adaptation.quality_result_json or {}
    if quality.get("blocked"):
        raise EpisodeNotConfirmedError("故事质量门禁未通过，不能生产")


def _require_visual_version(
    session: Session,
    *,
    project_id: str,
    adaptation_id: str,
) -> FairyTaleVisualVersion:
    visual = session.execute(
        select(FairyTaleVisualVersion)
        .where(FairyTaleVisualVersion.project_id == project_id)
        .where(FairyTaleVisualVersion.adaptation_id == adaptation_id)
        .where(FairyTaleVisualVersion.status == "approved")
        .order_by(
            FairyTaleVisualVersion.approved_at.desc(),
            FairyTaleVisualVersion.version_no.desc(),
            FairyTaleVisualVersion.id.desc(),
        )
        .limit(1)
    ).scalar_one_or_none()
    if visual is None:
        raise ValueError(f"project {project_id} has no approved visual version for adaptation {adaptation_id}")
    return visual


def _require_character_design_assets(session: Session, *, visual_version_id: str) -> None:
    sheet_count = session.execute(
        select(FairyTaleCharacterDesignSheet.id)
        .where(FairyTaleCharacterDesignSheet.visual_version_id == visual_version_id)
        .where(FairyTaleCharacterDesignSheet.status == "approved")
    ).all()
    if not sheet_count:
        raise ValueError(f"visual version {visual_version_id} has no approved character design sheets")


def _require_series_chapter_forms(
    session: Session,
    *,
    adaptation: StoryAdaptationRecord,
    visual_version_id: str,
) -> None:
    source_id = str(adaptation.source_id or "")
    if not source_id.startswith("odyssey-"):
        return
    from taletoon.picturebook.series_production import require_chapter_character_forms

    require_chapter_character_forms(session, visual_version_id=visual_version_id, chapter_key=source_id)


def _episode_segments(
    session: Session,
    *,
    delivery_variant_id: str,
    language: str,
    pages: Sequence,
) -> tuple[list[PicturebookLocalizedSegment | FairyTaleNarrativeSegment], bool]:
    page_ids = [page.comic_page_id for page in pages]
    variant = session.execute(
        select(PicturebookDeliveryVariant).where(PicturebookDeliveryVariant.delivery_variant_id == delivery_variant_id)
    ).scalar_one_or_none()
    if variant is not None and variant.narration_revision_id:
        revision_segments = (
            session.execute(
                select(PicturebookNarrationRevisionSegment)
                .where(PicturebookNarrationRevisionSegment.narration_revision_id == variant.narration_revision_id)
                .order_by(PicturebookNarrationRevisionSegment.sequence_no)
            )
            .scalars()
            .all()
        )
        return revision_segments, True
    localized_segments = (
        session.execute(
            select(PicturebookLocalizedSegment)
            .where(PicturebookLocalizedSegment.delivery_variant_id == delivery_variant_id)
            .where(PicturebookLocalizedSegment.page_id.in_(page_ids))
        )
        .scalars()
        .all()
    )
    if localized_segments:
        page_order = {page.comic_page_id: index for index, page in enumerate(pages, start=1)}
        return sorted(
            localized_segments,
            key=lambda segment: (
                page_order.get(segment.page_id, 0),
                segment.sequence_no,
                segment.segment_id,
            ),
        ), True

    return _source_episode_segments(session, pages), language == "en"


def _source_episode_segments(
    session: Session,
    pages: Sequence,
) -> list[FairyTaleNarrativeSegment]:
    segments: list[FairyTaleNarrativeSegment] = []
    for page in pages:
        panels = (
            session.execute(
                select(FairyTaleComicPanel)
                .where(FairyTaleComicPanel.comic_page_id == page.comic_page_id)
                .order_by(FairyTaleComicPanel.panel_no.asc(), FairyTaleComicPanel.id.asc())
            )
            .scalars()
            .all()
        )
        for panel in panels:
            segments.extend(
                session.execute(
                    select(FairyTaleNarrativeSegment)
                    .where(FairyTaleNarrativeSegment.panel_id == panel.panel_id)
                    .order_by(
                        FairyTaleNarrativeSegment.segment_no.asc(),
                        FairyTaleNarrativeSegment.id.asc(),
                    )
                )
                .scalars()
                .all()
            )
    return segments


def _segment_id(segment: PicturebookLocalizedSegment | FairyTaleNarrativeSegment) -> str:
    if isinstance(segment, PicturebookNarrationRevisionSegment):
        return segment.revision_segment_id
    return segment.segment_id


def _segment_page_id(segment: PicturebookLocalizedSegment | FairyTaleNarrativeSegment) -> str | None:
    if isinstance(segment, PicturebookLocalizedSegment):
        return segment.page_id
    return None


def _retry_limit(variant: PicturebookDeliveryVariant) -> int:
    retry = (variant.production_config_snapshot_json or {}).get("retry") or {}
    return max(1, int(retry.get("max_attempts") or 2))


def _make_node(
    *,
    node_key: str,
    node_type: str,
    idempotency_key: str,
    depends_on: Iterable[str] = (),
    status: ProductionNodeStatus = ProductionNodeStatus.pending,
    max_attempts: int = 2,
) -> ProductionNode:
    progress_current = 1 if status == ProductionNodeStatus.succeeded else 0
    return ProductionNode(
        node_key=node_key,
        node_type=node_type,
        depends_on=tuple(depends_on),
        status=status,
        attempt_no=0,
        max_attempts=max_attempts,
        idempotency_key=idempotency_key,
        progress_current=progress_current,
        progress_total=1,
    )


def _idempotency_key(
    *,
    project_id: str,
    adaptation_id: str,
    variant_id: str,
    task_type: str,
    config_hash: str,
    episode_id: str | None = None,
    page_id: str | None = None,
    segment_id: str | None = None,
    visual_version_id: str | None = None,
    language: str | None = None,
) -> str:
    parts = [
        project_id,
        adaptation_id,
        variant_id,
        episode_id or "",
        page_id or "",
        segment_id or "",
        visual_version_id or "",
        language or "",
        task_type,
        config_hash,
    ]
    return "|".join(parts)


def _validate_graph(nodes: Sequence[ProductionNode]) -> list[ProductionNode]:
    return list(ProductionNode.validate_graph(nodes))


def _is_runnable_candidate(node: ProductionNode) -> bool:
    if node.status == ProductionNodeStatus.pending:
        return True
    if node.status == ProductionNodeStatus.retryable_failed:
        return node.can_retry
    if node.status == ProductionNodeStatus.blocked and node.node_type != "quality_check":
        return node.can_retry
    return False


def _is_retry_target_candidate(node: ProductionNode) -> bool:
    if node.node_type == "quality_check":
        return False
    if node.status == ProductionNodeStatus.retryable_failed:
        return node.can_retry
    if node.status == ProductionNodeStatus.blocked:
        return node.can_retry
    return False


__all__ = [
    "aggregate_job_status",
    "build_autonomous_preparation_graph",
    "build_bilingual_autonomous_graph",
    "build_episode_graph",
    "build_full_story_graph",
    "retry_targets",
    "runnable_nodes",
]
