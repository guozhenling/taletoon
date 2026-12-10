from __future__ import annotations

from collections.abc import Generator

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from taletoon.db.base import Base
from taletoon.db.models import (
    FairyTaleCharacterDesignSheet,
    FairyTaleComicPage,
    FairyTaleComicPanel,
    FairyTaleNarrativeSegment,
    FairyTaleVisualVersion,
    PicturebookDeliveryVariant,
    PicturebookLocalizedSegment,
    PicturebookProject,
    StoryAdaptationRecord,
    StoryEpisodeRecord,
)
from taletoon.picturebook.production_graph import (
    aggregate_job_status,
    build_bilingual_autonomous_graph,
    build_episode_graph,
    build_fairy_tale_packaging_graph,
    build_fairy_tale_page_turn_recompose_graph,
    build_full_story_graph,
    retry_targets,
    runnable_nodes,
)
from taletoon.picturebook.production_models import (
    ProductionJobStatus,
    ProductionNode,
    ProductionNodeStatus,
    normalize_delivery_config,
)
from taletoon.picturebook.production_repositories import (
    create_delivery_variant,
    create_page_turn_recompose_bilingual_delivery_variants,
)


@pytest.fixture
def session() -> Generator[Session, None, None]:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine)
    db_session = session_factory()
    try:
        yield db_session
    finally:
        db_session.close()


def _seed_story_fixture(session: Session) -> str:
    session.add(
        PicturebookProject(
            project_id="project-1",
            title="Three Little Pigs",
            target_word="",
            age_range="3-5",
            template_id="fairy_tale_comic_v2",
            generation_mode="fairy_tale_comic_v2",
            project_kind="fairy_tale_comic_v2",
            aspect_ratio="16:9",
            status="draft",
        )
    )
    session.add(
        StoryAdaptationRecord(
            adaptation_id="adaptation-1",
            project_id="project-1",
            version=1,
            status="confirmed",
            is_current=True,
            story_quality_contract_version="fairy_tale_v3",
            plan_hash="plan-hash-1",
            quality_result_json={"blocked": False, "issues": []},
        )
    )
    session.add_all(
        [
            StoryEpisodeRecord(
                episode_id="episode-1",
                adaptation_id="adaptation-1",
                episode_no=1,
                title="Episode One",
                start_story_beat_id="beat-1",
                end_story_beat_id="beat-2",
                summary="Episode one summary",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=["nb-1", "nb-2"],
                ending_type="phase_resolution",
                is_final_episode=False,
                estimated_cost_json={},
                episode_hash="episode-hash-1",
                status="confirmed",
            ),
            StoryEpisodeRecord(
                episode_id="episode-2",
                adaptation_id="adaptation-1",
                episode_no=2,
                title="Episode Two",
                start_story_beat_id="beat-3",
                end_story_beat_id="beat-4",
                summary="Episode two summary",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=["nb-3", "nb-4"],
                ending_type="final_resolution",
                is_final_episode=True,
                estimated_cost_json={},
                episode_hash="episode-hash-2",
                status="confirmed",
            ),
        ]
    )
    session.add(
        FairyTaleVisualVersion(
            visual_version_id="visual-1",
            project_id="project-1",
            adaptation_id="adaptation-1",
            version_no=1,
            style_preset="storybook_comic_v1",
            status="approved",
            design_spec_json={"style": "storybook comic"},
        )
    )
    session.add(
        FairyTaleCharacterDesignSheet(
            sheet_id="sheet-1",
            visual_version_id="visual-1",
            character_id="pig-1",
            form_key="default",
            is_recurring=True,
            design_spec_json={"silhouette": "round"},
            asset_ids_json={"front": "asset-sheet-1"},
            status="approved",
        )
    )
    session.add_all(
        [
            FairyTaleComicPage(
                comic_page_id="page-1",
                episode_id="episode-1",
                visual_version_id="visual-1",
                page_no=1,
                layout_template="landscape_quad_v2",
                canvas_aspect_ratio="16:9",
                panel_aspect_ratio="16:9",
                reference_asset_ids_json=["asset-sheet-1"],
                status="confirmed",
            ),
            FairyTaleComicPage(
                comic_page_id="page-2",
                episode_id="episode-1",
                visual_version_id="visual-1",
                page_no=2,
                layout_template="landscape_quad_v2",
                canvas_aspect_ratio="16:9",
                panel_aspect_ratio="16:9",
                reference_asset_ids_json=["asset-sheet-1"],
                status="confirmed",
            ),
            FairyTaleComicPage(
                comic_page_id="page-3",
                episode_id="episode-2",
                visual_version_id="visual-1",
                page_no=1,
                layout_template="landscape_quad_v2",
                canvas_aspect_ratio="16:9",
                panel_aspect_ratio="16:9",
                reference_asset_ids_json=["asset-sheet-1"],
                status="confirmed",
            ),
        ]
    )
    session.add_all(
        [
            FairyTaleComicPanel(
                panel_id="panel-1",
                comic_page_id="page-1",
                panel_no=1,
                crop_rect_json={"x": 0, "y": 0, "w": 0.5, "h": 0.5},
                character_ids_json=["pig-1"],
                action="Pig one leaves home",
                state_snapshot_json={},
            ),
            FairyTaleComicPanel(
                panel_id="panel-2",
                comic_page_id="page-2",
                panel_no=1,
                crop_rect_json={"x": 0, "y": 0, "w": 0.5, "h": 0.5},
                character_ids_json=["pig-1"],
                action="Pig one builds the second scene",
                state_snapshot_json={},
            ),
            FairyTaleComicPanel(
                panel_id="panel-3",
                comic_page_id="page-3",
                panel_no=1,
                crop_rect_json={"x": 0, "y": 0, "w": 0.5, "h": 0.5},
                character_ids_json=["pig-1"],
                action="Pig one reaches the finale",
                state_snapshot_json={},
            ),
        ]
    )
    session.add_all(
        [
            FairyTaleNarrativeSegment(
                segment_id="segment-1",
                panel_id="panel-1",
                segment_no=1,
                source_segment_id="source-segment-1",
                intentional_repeat=False,
                subtitle_en="Pig one leaves home.",
                subtitle_zh="第一只小猪离开家。",
                tts_text_en="Pig one leaves home.",
                duration_ms=1800,
                subtitle_layout_json={"cues": [{"cue_id": "cue-1"}]},
            ),
            FairyTaleNarrativeSegment(
                segment_id="segment-2",
                panel_id="panel-2",
                segment_no=1,
                source_segment_id="source-segment-2",
                intentional_repeat=False,
                subtitle_en="Pig one builds quickly.",
                subtitle_zh="第一只小猪很快搭好了房子。",
                tts_text_en="Pig one builds quickly.",
                duration_ms=1900,
                subtitle_layout_json={"cues": [{"cue_id": "cue-2"}]},
            ),
            FairyTaleNarrativeSegment(
                segment_id="segment-3",
                panel_id="panel-3",
                segment_no=1,
                source_segment_id="source-segment-3",
                intentional_repeat=False,
                subtitle_en="The brick house stands firm.",
                subtitle_zh="砖房稳稳地立着。",
                tts_text_en="The brick house stands firm.",
                duration_ms=2000,
                subtitle_layout_json={"cues": [{"cue_id": "cue-3"}]},
            ),
        ]
    )
    session.flush()

    variant = create_delivery_variant(
        session,
        project_id="project-1",
        base_variant_id=None,
        language="en",
        config=normalize_delivery_config("en", {}),
    )
    session.flush()
    return variant.delivery_variant_id


def _create_variant(session: Session, *, language: str, base_variant_id: str | None = None) -> str:
    variant = create_delivery_variant(
        session,
        project_id="project-1",
        base_variant_id=base_variant_id,
        language=language,
        config=normalize_delivery_config(language, {}),
    )
    session.flush()
    return variant.delivery_variant_id


def test_bilingual_autonomous_graph_reuses_english_images_and_keeps_delivery_nodes_language_specific(
    session: Session,
) -> None:
    english_variant_id = _seed_story_fixture(session)
    chinese_variant_id = _create_variant(
        session,
        language="zh",
        base_variant_id=english_variant_id,
    )
    from taletoon.picturebook.delivery_variants import build_localized_segments

    build_localized_segments(
        session,
        chinese_variant_id,
        english_variant_id,
        lambda text: f"中文：{text}",
    )

    nodes = build_bilingual_autonomous_graph(
        session,
        project_id="project-1",
        english_variant_id=english_variant_id,
        chinese_variant_id=chinese_variant_id,
    )

    node_by_key = {node.node_key: node for node in nodes}
    assert len([node for node in nodes if node.node_type == "comic_page_image"]) == 3
    assert len([node for node in nodes if node.node_type == "quality_check"]) == 4
    assert {node.node_key.rsplit(":", 1)[-1] for node in nodes if node.node_type == "quality_check"} == {
        "en",
        "zh",
    }
    assert all("confirmation" not in node.node_type for node in nodes)

    chinese_compose = [node for node in nodes if node.node_type == "video_compose" and node.node_key.endswith(":zh")]
    assert chinese_compose
    assert all(
        node_by_key[dependency].node_type != "comic_page_image"
        or node_by_key[dependency].idempotency_key.split("|")[2] == english_variant_id
        for node in chinese_compose
        for dependency in node.depends_on
    )


def test_packaging_graph_reuses_existing_body_media_without_body_generation(session: Session) -> None:
    english_variant_id = _seed_story_fixture(session)
    chinese_variant_id = _create_variant(
        session,
        language="zh",
        base_variant_id=english_variant_id,
    )

    nodes = build_fairy_tale_packaging_graph(
        session,
        project_id="project-1",
        english_variant_id=english_variant_id,
        chinese_variant_id=chinese_variant_id,
    )

    by_key = {node.node_key: node for node in nodes}
    assert not {node.node_type for node in nodes} & {"comic_page_image", "tts_segment", "localization_script"}
    cover_nodes = [node for node in nodes if node.node_type == "cover_generation"]
    intro_nodes = [node for node in nodes if node.node_type == "channel_intro"]
    assert len(cover_nodes) == len(intro_nodes) == 2
    intro_keys = {node.node_key for node in intro_nodes}
    assert all(set(node.depends_on) & intro_keys for node in nodes if node.node_type == "subtitle_timeline")
    assert all(set(node.depends_on) & intro_keys for node in nodes if node.node_type == "video_compose")
    assert all(
        by_key[node.node_key].node_type == "quality_check" for node in nodes if node.node_type == "quality_check"
    )


def test_page_turn_recompose_graph_queues_only_subtitle_video_and_quality(session: Session) -> None:
    english_source_id = _seed_story_fixture(session)
    english_source = session.query(PicturebookDeliveryVariant).filter_by(delivery_variant_id=english_source_id).one()
    english_source.status = "succeeded"
    chinese_source_id = _create_variant(
        session,
        language="zh",
        base_variant_id=english_source_id,
    )
    chinese_source = session.query(PicturebookDeliveryVariant).filter_by(delivery_variant_id=chinese_source_id).one()
    chinese_source.status = "succeeded"
    _seed_localized_segments(session, variant_id=chinese_source_id)
    session.flush()

    english, chinese = create_page_turn_recompose_bilingual_delivery_variants(
        session,
        source_english_variant_id=english_source_id,
        page_turn={"preset": "brisk_book"},
    )
    nodes = build_fairy_tale_page_turn_recompose_graph(
        session,
        project_id="project-1",
        english_variant_id=english.delivery_variant_id,
        chinese_variant_id=chinese.delivery_variant_id,
    )

    assert {node.node_type for node in nodes} == {
        "subtitle_timeline",
        "video_compose",
        "quality_check",
    }
    assert english.base_variant_id == english_source_id
    assert chinese.base_variant_id == english.delivery_variant_id
    assert english.production_config_snapshot_json["page_turn"]["preset"] == "brisk_book"


def test_page_turn_recompose_accepts_historical_creative_settings_snapshot(session: Session) -> None:
    english_source_id = _seed_story_fixture(session)
    english_source = session.query(PicturebookDeliveryVariant).filter_by(delivery_variant_id=english_source_id).one()
    english_source.status = "succeeded"
    english_source.production_config_snapshot_json = {
        "pacing": "auto",
        "adaptation_strength": "source_faithful",
        "english_voice": {"voice": "alloy", "speed": 1.0},
        "chinese_voice": {"voice": "bingtang", "speed": 1.05},
    }
    chinese_source_id = _create_variant(
        session,
        language="zh",
        base_variant_id=english_source_id,
    )
    chinese_source = session.query(PicturebookDeliveryVariant).filter_by(delivery_variant_id=chinese_source_id).one()
    chinese_source.status = "succeeded"
    chinese_source.production_config_snapshot_json = dict(english_source.production_config_snapshot_json)
    _seed_localized_segments(session, variant_id=chinese_source_id)
    session.flush()

    english, _ = create_page_turn_recompose_bilingual_delivery_variants(
        session,
        source_english_variant_id=english_source_id,
        page_turn={"preset": "standard_book"},
    )

    assert english.production_config_snapshot_json["page_turn"]["preset"] == "standard_book"


def test_page_turn_recompose_uses_explicit_chinese_media_source_even_when_legacy_status_failed(
    session: Session,
) -> None:
    english_source_id = _seed_story_fixture(session)
    english_source = session.query(PicturebookDeliveryVariant).filter_by(delivery_variant_id=english_source_id).one()
    english_source.status = "succeeded"
    default_chinese_id = _create_variant(session, language="zh", base_variant_id=english_source_id)
    explicit_chinese_id = _create_variant(session, language="zh", base_variant_id=default_chinese_id)
    session.query(PicturebookDeliveryVariant).filter_by(delivery_variant_id=default_chinese_id).update(
        {"status": "succeeded"}
    )
    session.query(PicturebookDeliveryVariant).filter_by(delivery_variant_id=explicit_chinese_id).update(
        {"status": "failed"}
    )
    _seed_localized_segments(session, variant_id=explicit_chinese_id)
    session.flush()

    _, chinese = create_page_turn_recompose_bilingual_delivery_variants(
        session,
        source_english_variant_id=english_source_id,
        source_chinese_variant_id=explicit_chinese_id,
        page_turn={"preset": "gentle_book"},
    )

    copied = (
        session.query(PicturebookLocalizedSegment)
        .filter_by(delivery_variant_id=chinese.delivery_variant_id)
        .order_by(PicturebookLocalizedSegment.sequence_no)
        .all()
    )
    source = (
        session.query(PicturebookLocalizedSegment)
        .filter_by(delivery_variant_id=explicit_chinese_id)
        .order_by(PicturebookLocalizedSegment.sequence_no)
        .all()
    )
    assert chinese.asset_reuse_policy_json["source_variant_id"] == explicit_chinese_id
    assert [segment.text for segment in copied] == [segment.text for segment in source]


def _seed_localized_segments(session: Session, *, variant_id: str) -> None:
    session.add_all(
        [
            PicturebookLocalizedSegment(
                segment_id="zh-segment-1",
                delivery_variant_id=variant_id,
                page_id="page-1",
                source_segment_id="segment-1",
                language="zh",
                text="第一只小猪离开家。",
                subtitle_text="第一只小猪离开家。",
                sequence_no=1,
                status="ready",
            ),
            PicturebookLocalizedSegment(
                segment_id="zh-segment-2",
                delivery_variant_id=variant_id,
                page_id="page-2",
                source_segment_id="segment-2",
                language="zh",
                text="第一只小猪很快搭好了房子。",
                subtitle_text="第一只小猪很快搭好了房子。",
                sequence_no=1,
                status="ready",
            ),
        ]
    )
    session.flush()


def _node(
    node_key: str,
    *,
    node_type: str = "comic_page_image",
    depends_on: tuple[str, ...] = (),
    status: ProductionNodeStatus = ProductionNodeStatus.pending,
    attempt_no: int = 0,
    max_attempts: int = 2,
    progress_current: int | None = None,
    progress_total: int = 1,
) -> ProductionNode:
    if progress_current is None:
        progress_current = progress_total if status == ProductionNodeStatus.succeeded else 0
    return ProductionNode(
        node_key=node_key,
        node_type=node_type,
        depends_on=depends_on,
        status=status,
        attempt_no=attempt_no,
        max_attempts=max_attempts,
        idempotency_key=f"idem-{node_key}",
        progress_current=progress_current,
        progress_total=progress_total,
    )


def test_build_episode_graph_creates_parallel_ready_two_page_dag(session: Session) -> None:
    variant_id = _seed_story_fixture(session)

    nodes = build_episode_graph(session, "project-1", variant_id, 1)
    node_by_key = {node.node_key: node for node in nodes}

    assert node_by_key["story_plan:adaptation-1"].status == ProductionNodeStatus.succeeded
    assert node_by_key["character_design:visual-1"].status == ProductionNodeStatus.succeeded
    assert node_by_key["page_image:episode-1:page-1"].depends_on == (
        "story_plan:adaptation-1",
        "character_design:visual-1",
    )
    assert node_by_key["page_image:episode-1:page-2"].depends_on == (
        "story_plan:adaptation-1",
        "character_design:visual-1",
    )
    assert node_by_key["tts_segment:episode-1:segment-1"].depends_on == (
        "story_plan:adaptation-1",
        "page_image:episode-1:page-1",
        "page_image:episode-1:page-2",
    )
    assert node_by_key["tts_segment:episode-1:segment-2"].depends_on == (
        "story_plan:adaptation-1",
        "page_image:episode-1:page-1",
        "page_image:episode-1:page-2",
    )
    assert node_by_key["cover_generation:episode-1"].depends_on == (
        "story_plan:adaptation-1",
        "character_design:visual-1",
    )
    assert node_by_key["channel_intro:episode-1"].depends_on == ("cover_generation:episode-1",)
    assert node_by_key["subtitle_timeline:episode-1:en"].depends_on == (
        "channel_intro:episode-1",
        "tts_segment:episode-1:segment-1",
        "tts_segment:episode-1:segment-2",
    )
    assert node_by_key["video_compose:episode-1:en"].depends_on == (
        "cover_generation:episode-1",
        "channel_intro:episode-1",
        "page_image:episode-1:page-1",
        "page_image:episode-1:page-2",
        "tts_segment:episode-1:segment-1",
        "tts_segment:episode-1:segment-2",
        "subtitle_timeline:episode-1:en",
    )
    assert node_by_key["quality_check:episode-1:en"].depends_on == ("video_compose:episode-1:en",)

    runnable = runnable_nodes(nodes)

    assert [node.node_key for node in runnable] == [
        "cover_generation:episode-1",
        "page_image:episode-1:page-1",
        "page_image:episode-1:page-2",
    ]
    assert sum(node.node_type == "video_compose" for node in nodes) == 1


def test_build_full_story_graph_includes_all_confirmed_episodes_but_episode_scope_isolated(
    session: Session,
) -> None:
    variant_id = _seed_story_fixture(session)

    episode_nodes = build_episode_graph(session, "project-1", variant_id, 1)
    full_nodes = build_full_story_graph(session, "project-1", variant_id)

    assert all(":episode-2:" not in node.node_key for node in episode_nodes)
    assert any(node.node_key == "page_image:episode-2:page-3" for node in full_nodes)
    assert any(node.node_key == "tts_segment:episode-2:segment-3" for node in full_nodes)
    assert sum(node.node_type == "video_compose" for node in full_nodes) == 2
    assert sum(node.node_type == "quality_check" for node in full_nodes) == 2


def test_build_episode_graph_rejects_quality_blocked_confirmed_adaptation(session: Session) -> None:
    variant_id = _seed_story_fixture(session)
    adaptation = session.query(StoryAdaptationRecord).filter_by(adaptation_id="adaptation-1").one()
    adaptation.quality_result_json = {"blocked": True, "issues": ["story gate failed"]}
    session.flush()

    with pytest.raises(RuntimeError, match="故事质量门禁未通过"):
        build_episode_graph(session, "project-1", variant_id, 1)


def test_build_episode_graph_adds_localization_script_chain_for_zh_delivery(session: Session) -> None:
    en_variant_id = _seed_story_fixture(session)
    zh_variant_id = _create_variant(session, language="zh", base_variant_id=en_variant_id)
    _seed_localized_segments(session, variant_id=zh_variant_id)

    nodes = build_episode_graph(session, "project-1", zh_variant_id, 1)
    node_by_key = {node.node_key: node for node in nodes}

    assert "localization_script:episode-1:zh" in node_by_key
    assert node_by_key["localization_script:episode-1:zh"].node_type == "localization_script"
    assert node_by_key["localization_script:episode-1:zh"].status == ProductionNodeStatus.succeeded
    assert node_by_key["localization_script:episode-1:zh"].depends_on == ("story_plan:adaptation-1",)
    assert node_by_key["tts_segment:episode-1:zh-segment-1"].depends_on == (
        "localization_script:episode-1:zh",
        "page_image:episode-1:page-1",
        "page_image:episode-1:page-2",
    )
    assert node_by_key["tts_segment:episode-1:zh-segment-2"].depends_on == (
        "localization_script:episode-1:zh",
        "page_image:episode-1:page-1",
        "page_image:episode-1:page-2",
    )
    assert node_by_key["subtitle_timeline:episode-1:zh"].depends_on == (
        "localization_script:episode-1:zh",
        "channel_intro:episode-1",
        "tts_segment:episode-1:zh-segment-1",
        "tts_segment:episode-1:zh-segment-2",
    )


def test_build_episode_graph_models_pending_localization_script_for_fresh_zh_delivery(
    session: Session,
) -> None:
    en_variant_id = _seed_story_fixture(session)
    zh_variant_id = _create_variant(session, language="zh", base_variant_id=en_variant_id)

    nodes = build_episode_graph(session, "project-1", zh_variant_id, 1)
    node_by_key = {node.node_key: node for node in nodes}

    assert node_by_key["localization_script:episode-1:zh"].status == ProductionNodeStatus.pending
    assert node_by_key["localization_script:episode-1:zh"].depends_on == ("story_plan:adaptation-1",)
    assert node_by_key["tts_segment:episode-1:segment-1"].depends_on == (
        "localization_script:episode-1:zh",
        "page_image:episode-1:page-1",
        "page_image:episode-1:page-2",
    )
    assert node_by_key["tts_segment:episode-1:segment-2"].depends_on == (
        "localization_script:episode-1:zh",
        "page_image:episode-1:page-1",
        "page_image:episode-1:page-2",
    )
    assert node_by_key["subtitle_timeline:episode-1:zh"].depends_on == (
        "localization_script:episode-1:zh",
        "channel_intro:episode-1",
        "tts_segment:episode-1:segment-1",
        "tts_segment:episode-1:segment-2",
    )

    assert {node.node_key for node in runnable_nodes(nodes)} == {
        "cover_generation:episode-1",
        "page_image:episode-1:page-1",
        "page_image:episode-1:page-2",
        "localization_script:episode-1:zh",
    }


def test_build_episode_graph_keeps_english_chain_without_localization_script(session: Session) -> None:
    variant_id = _seed_story_fixture(session)

    nodes = build_episode_graph(session, "project-1", variant_id, 1)
    node_by_key = {node.node_key: node for node in nodes}

    assert "localization_script:episode-1:en" not in node_by_key
    assert node_by_key["tts_segment:episode-1:segment-1"].depends_on == (
        "story_plan:adaptation-1",
        "page_image:episode-1:page-1",
        "page_image:episode-1:page-2",
    )
    assert node_by_key["tts_segment:episode-1:segment-2"].depends_on == (
        "story_plan:adaptation-1",
        "page_image:episode-1:page-1",
        "page_image:episode-1:page-2",
    )
    assert node_by_key["subtitle_timeline:episode-1:en"].depends_on == (
        "channel_intro:episode-1",
        "tts_segment:episode-1:segment-1",
        "tts_segment:episode-1:segment-2",
    )


@pytest.mark.parametrize(
    ("nodes", "expected"),
    [
        ([_node("pending-1"), _node("pending-2")], ProductionJobStatus.queued),
        (
            [_node("running-1", status=ProductionNodeStatus.running), _node("pending-1")],
            ProductionJobStatus.running,
        ),
        (
            [
                _node("done-1", status=ProductionNodeStatus.succeeded),
                _node("done-2", status=ProductionNodeStatus.succeeded),
            ],
            ProductionJobStatus.succeeded,
        ),
        (
            [_node("retry-1", status=ProductionNodeStatus.retryable_failed, attempt_no=1)],
            ProductionJobStatus.paused,
        ),
        (
            [_node("blocked-1", status=ProductionNodeStatus.blocked, attempt_no=2, max_attempts=2)],
            ProductionJobStatus.paused,
        ),
        (
            [
                _node("cancelled-1", status=ProductionNodeStatus.cancelled),
                _node("cancelled-2", status=ProductionNodeStatus.cancelled),
            ],
            ProductionJobStatus.cancelled,
        ),
        (
            [
                _node("done-1", status=ProductionNodeStatus.succeeded),
                _node("cancelled-1", status=ProductionNodeStatus.cancelled),
            ],
            ProductionJobStatus.cancelled,
        ),
    ],
)
def test_aggregate_job_status_maps_node_states(
    nodes: list[ProductionNode],
    expected: ProductionJobStatus,
) -> None:
    assert aggregate_job_status(nodes) == expected


def test_retry_targets_returns_only_retryable_ready_leaf_nodes() -> None:
    nodes = [
        _node("story_plan:adaptation-1", node_type="story_plan", status=ProductionNodeStatus.succeeded),
        _node(
            "tts_segment:episode-1:segment-1",
            node_type="tts_segment",
            depends_on=("story_plan:adaptation-1",),
            status=ProductionNodeStatus.succeeded,
        ),
        _node(
            "page_image:episode-1:page-1",
            node_type="comic_page_image",
            depends_on=("story_plan:adaptation-1",),
            status=ProductionNodeStatus.retryable_failed,
            attempt_no=1,
        ),
        _node(
            "subtitle_timeline:episode-1:en",
            node_type="subtitle_timeline",
            depends_on=("tts_segment:episode-1:segment-1",),
            status=ProductionNodeStatus.blocked,
            attempt_no=1,
        ),
        _node(
            "video_compose:episode-1:en",
            node_type="video_compose",
            depends_on=("page_image:episode-1:page-1", "subtitle_timeline:episode-1:en"),
            status=ProductionNodeStatus.blocked,
            attempt_no=1,
        ),
        _node(
            "quality_check:episode-1:en",
            node_type="quality_check",
            depends_on=("story_plan:adaptation-1",),
            status=ProductionNodeStatus.blocked,
            attempt_no=1,
        ),
    ]

    assert retry_targets(nodes) == [
        "page_image:episode-1:page-1",
        "subtitle_timeline:episode-1:en",
    ]


def test_public_helpers_reject_dependency_cycles() -> None:
    nodes = [
        _node("node-a", depends_on=("node-b",)),
        _node("node-b", depends_on=("node-a",)),
    ]

    with pytest.raises(ValueError, match="dependency cycle detected"):
        runnable_nodes(nodes)
    with pytest.raises(ValueError, match="dependency cycle detected"):
        aggregate_job_status(nodes)
    with pytest.raises(ValueError, match="dependency cycle detected"):
        retry_targets(nodes)
