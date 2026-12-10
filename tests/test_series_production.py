import pytest

from taletoon.db.models import (
    FairyTaleCharacterDesignSheet,
    FairyTaleComicPage,
    FairyTaleComicPanel,
    FairyTaleNarrativeSegment,
    FairyTaleVisualVersion,
    PicturebookProject,
    StoryAdaptationRecord,
    StoryEpisodeRecord,
    StoryLibrarySeries,
)
from taletoon.picturebook.production_graph import build_series_chapter_graph
from taletoon.picturebook.production_models import normalize_delivery_config
from taletoon.picturebook.production_repositories import create_delivery_variant
from taletoon.picturebook.series_production import (
    get_chapter_continue_target,
    missing_chapter_character_forms,
    require_chapter_character_forms,
)
from taletoon.story_library.seed_service import seed_public_domain_catalog
from taletoon.story_library.series_repositories import ensure_chapter_run, lock_chapter_visual_version


def test_chapter_requires_every_approved_character_form(db_session) -> None:
    seed_public_domain_catalog(db_session)
    db_session.add(
        FairyTaleCharacterDesignSheet(
            sheet_id="odysseus-sailor",
            visual_version_id="vv_odyssey",
            character_id="odysseus",
            form_key="sailor",
            is_recurring=True,
            design_spec_json={},
            asset_ids_json={"sheet": "asset"},
            status="approved",
        )
    )
    db_session.flush()

    missing = missing_chapter_character_forms(
        db_session,
        visual_version_id="vv_odyssey",
        chapter_key="odyssey-04",
    )

    assert [(item.character_id, item.form_key) for item in missing] == [("cyclops", "default")]
    with pytest.raises(ValueError, match="cyclops/default"):
        require_chapter_character_forms(db_session, visual_version_id="vv_odyssey", chapter_key="odyssey-04")


def _seed_series_chapter_fixture(
    db_session,
    *,
    chapter_key: str = "odyssey-04",
    episode_id: str = "episode-04",
    adaptation_id: str = "adaptation-04",
    visual_version_id: str = "visual-04",
    include_required_forms: bool,
) -> tuple[str, str]:
    seed_public_domain_catalog(db_session)
    series = db_session.query(StoryLibrarySeries).filter_by(series_key="odyssey").one()
    series.project_id = "project-odyssey"
    series.active_visual_version_id = visual_version_id
    project = db_session.query(PicturebookProject).filter_by(project_id="project-odyssey").one_or_none()
    if project is None:
        db_session.add(
            PicturebookProject(
                project_id="project-odyssey",
                title="童话漫画-奥德赛",
                target_word="",
                generation_mode="fairy_tale_comic_v2",
                project_kind="fairy_tale_comic_v2",
                story_brief={"source_id": chapter_key},
            )
        )
    db_session.add(
        StoryAdaptationRecord(
            adaptation_id=adaptation_id,
            project_id="project-odyssey",
            source_id=chapter_key,
            version=1,
            status="confirmed",
            plan_hash=f"plan-{chapter_key}",
            is_current=True,
            quality_result_json={"blocked": False, "issues": []},
        )
    )
    db_session.add(
        StoryEpisodeRecord(
            episode_id=episode_id,
            adaptation_id=adaptation_id,
            episode_no=1,
            title=f"{chapter_key} 第一集",
            start_story_beat_id=f"{chapter_key}-beat-1",
            end_story_beat_id=f"{chapter_key}-beat-1",
            summary=f"{chapter_key} summary",
            opening_state_json={},
            closing_state_json={},
            narrative_beat_ids_json=[f"{chapter_key}-nb-1"],
            ending_type="phase_resolution",
            is_final_episode=True,
            estimated_cost_json={},
            episode_hash=f"episode-hash-{chapter_key}",
            status="confirmed",
        )
    )
    db_session.add(
        FairyTaleVisualVersion(
            visual_version_id=visual_version_id,
            project_id="project-odyssey",
            adaptation_id=adaptation_id,
            version_no=1,
            style_preset="ancient_greek_epic_comic_v1",
            status="approved",
            design_spec_json={},
        )
    )
    db_session.add(
        FairyTaleCharacterDesignSheet(
            sheet_id=f"{chapter_key}-odysseus-sailor",
            visual_version_id=visual_version_id,
            character_id="odysseus",
            form_key="sailor",
            is_recurring=True,
            design_spec_json={},
            asset_ids_json={"sheet": f"{chapter_key}-odysseus-sheet"},
            status="approved",
        )
    )
    if include_required_forms:
        db_session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id=f"{chapter_key}-cyclops-default",
                visual_version_id=visual_version_id,
                character_id="cyclops",
                form_key="default",
                is_recurring=True,
                design_spec_json={},
                asset_ids_json={"sheet": f"{chapter_key}-cyclops-sheet"},
                status="approved",
            )
        )
        db_session.add(
            FairyTaleComicPage(
                comic_page_id=f"page-{chapter_key}",
                episode_id=episode_id,
                visual_version_id=visual_version_id,
                page_no=1,
                layout_template="landscape_quad_v2",
                status="confirmed",
                reference_asset_ids_json=[f"{chapter_key}-odysseus-sheet"],
            )
        )
        db_session.add(
            FairyTaleComicPanel(
                panel_id=f"panel-{chapter_key}",
                comic_page_id=f"page-{chapter_key}",
                panel_no=1,
                crop_rect_json={"x": 0, "y": 0, "w": 1, "h": 1},
                character_ids_json=["odysseus"],
                action=f"{chapter_key} action",
                state_snapshot_json={},
            )
        )
        db_session.add(
            FairyTaleNarrativeSegment(
                segment_id=f"segment-{chapter_key}",
                panel_id=f"panel-{chapter_key}",
                segment_no=1,
                source_segment_id=f"source-{chapter_key}",
                intentional_repeat=False,
                subtitle_en=f"{chapter_key} subtitle",
                subtitle_zh=f"{chapter_key} 字幕",
                tts_text_en=f"{chapter_key} subtitle",
                duration_ms=1800,
                subtitle_layout_json={"cues": [{"cue_id": f"cue-{chapter_key}"}]},
            )
        )
    db_session.flush()
    run = ensure_chapter_run(
        db_session,
        series_id=series.series_id,
        chapter_key=chapter_key,
        project_id="project-odyssey",
    )
    return series.series_id, run.run_id


def test_get_chapter_continue_target_returns_structured_gate_payload(db_session) -> None:
    series_id, run_id = _seed_series_chapter_fixture(
        db_session,
        include_required_forms=False,
    )

    target = get_chapter_continue_target(db_session, series_id=series_id, chapter_key="odyssey-04")

    assert target.run_id == run_id
    assert target.project_id == "project-odyssey"
    assert target.chapter_key == "odyssey-04"
    assert target.episode_id == "episode-04"
    assert target.visual_version_id == "visual-04"
    assert target.stage == "character_preparation"
    assert [(item.character_id, item.form_key) for item in target.missing_forms] == [("cyclops", "default")]


def test_fresh_seeded_series_continue_target_provisions_shared_project_setup(db_session) -> None:
    seed_public_domain_catalog(db_session)
    series = db_session.query(StoryLibrarySeries).filter_by(series_key="odyssey").one()

    target = get_chapter_continue_target(
        db_session,
        series_id=series.series_id,
        chapter_key="odyssey-04",
    )

    assert target.stage == "project_setup"
    assert target.project_id
    assert target.series_id == series.series_id
    assert target.chapter_key == "odyssey-04"
    assert target.next_action
    assert (
        db_session.query(PicturebookProject)
        .filter_by(
            project_id=target.project_id,
            generation_mode="fairy_tale_comic_v2",
            project_kind="fairy_tale_comic_v2",
        )
        .one()
    )
    assert series.project_id == target.project_id
    assert target.adaptation_id is None
    assert target.episode_id is None
    assert target.visual_version_id is None


def test_repeated_setup_target_reuses_one_project_and_chapter_run(db_session) -> None:
    seed_public_domain_catalog(db_session)
    series = db_session.query(StoryLibrarySeries).filter_by(series_key="odyssey").one()

    first = get_chapter_continue_target(
        db_session,
        series_id=series.series_id,
        chapter_key="odyssey-04",
    )
    second = get_chapter_continue_target(
        db_session,
        series_id=series.series_id,
        chapter_key="odyssey-04",
    )

    assert second.project_id == first.project_id
    assert second.run_id == first.run_id
    assert db_session.query(PicturebookProject).filter_by(project_id=first.project_id).count() == 1


def test_two_chapters_share_fresh_series_project_but_have_distinct_runs(db_session) -> None:
    seed_public_domain_catalog(db_session)
    series = db_session.query(StoryLibrarySeries).filter_by(series_key="odyssey").one()

    first = get_chapter_continue_target(
        db_session,
        series_id=series.series_id,
        chapter_key="odyssey-04",
    )
    second = get_chapter_continue_target(
        db_session,
        series_id=series.series_id,
        chapter_key="odyssey-12",
    )

    assert first.project_id == second.project_id
    assert first.run_id != second.run_id
    assert db_session.query(PicturebookProject).filter_by(project_id=first.project_id).count() == 1


def test_get_chapter_continue_target_reuses_locked_visual_version_when_newer_approved_visual_exists(
    db_session,
) -> None:
    series_id, run_id = _seed_series_chapter_fixture(
        db_session,
        include_required_forms=False,
    )
    lock_chapter_visual_version(db_session, run_id=run_id, visual_version_id="visual-04")
    db_session.add(
        FairyTaleVisualVersion(
            visual_version_id="visual-04-new",
            project_id="project-odyssey",
            adaptation_id="adaptation-04",
            version_no=2,
            style_preset="ancient_greek_epic_comic_v1",
            status="approved",
            design_spec_json={},
        )
    )
    db_session.query(StoryLibrarySeries).filter_by(series_id=series_id).one().active_visual_version_id = "visual-04-new"
    db_session.add_all(
        [
            FairyTaleCharacterDesignSheet(
                sheet_id="odyssey-04-odysseus-sailor-new",
                visual_version_id="visual-04-new",
                character_id="odysseus",
                form_key="sailor",
                is_recurring=True,
                design_spec_json={},
                asset_ids_json={"sheet": "odyssey-04-odysseus-sheet-new"},
                status="approved",
            ),
            FairyTaleCharacterDesignSheet(
                sheet_id="odyssey-04-cyclops-default-new",
                visual_version_id="visual-04-new",
                character_id="cyclops",
                form_key="default",
                is_recurring=True,
                design_spec_json={},
                asset_ids_json={"sheet": "odyssey-04-cyclops-sheet-new"},
                status="approved",
            ),
        ]
    )
    db_session.flush()

    target = get_chapter_continue_target(db_session, series_id=series_id, chapter_key="odyssey-04")
    run = ensure_chapter_run(
        db_session,
        series_id=series_id,
        chapter_key="odyssey-04",
        project_id="project-odyssey",
    )

    assert target.run_id == run_id
    assert target.visual_version_id == "visual-04"
    assert target.stage == "character_preparation"
    assert [(item.character_id, item.form_key) for item in target.missing_forms] == [("cyclops", "default")]
    assert run.visual_version_id == "visual-04"


def test_get_chapter_continue_target_returns_storyboard_gate_before_production(db_session) -> None:
    series_id, run_id = _seed_series_chapter_fixture(
        db_session,
        include_required_forms=True,
    )
    run = ensure_chapter_run(
        db_session,
        series_id=series_id,
        chapter_key="odyssey-04",
        project_id="project-odyssey",
    )
    run.status = "waiting_storyboard_confirmation"
    db_session.flush()

    target = get_chapter_continue_target(
        db_session,
        series_id=series_id,
        chapter_key="odyssey-04",
    )

    assert target.run_id == run_id
    assert target.stage == "storyboard"


def test_get_chapter_continue_target_returns_visual_setup_before_character_gate(db_session) -> None:
    series_id, run_id = _seed_series_chapter_fixture(
        db_session,
        include_required_forms=False,
    )
    db_session.query(FairyTaleVisualVersion).delete()
    db_session.query(StoryLibrarySeries).filter_by(series_id=series_id).one().active_visual_version_id = None
    db_session.flush()

    target = get_chapter_continue_target(
        db_session,
        series_id=series_id,
        chapter_key="odyssey-04",
    )

    assert target.run_id == run_id
    assert target.adaptation_id == "adaptation-04"
    assert target.visual_version_id is None
    assert target.stage == "visual_setup"


def test_build_series_chapter_graph_scopes_nodes_to_target_chapter_run(db_session) -> None:
    series_id, run_id = _seed_series_chapter_fixture(
        db_session,
        include_required_forms=True,
    )
    _seed_series_chapter_fixture(
        db_session,
        chapter_key="odyssey-12",
        episode_id="episode-12",
        adaptation_id="adaptation-12",
        visual_version_id="visual-12",
        include_required_forms=True,
    )
    variant = create_delivery_variant(
        db_session,
        project_id="project-odyssey",
        base_variant_id=None,
        language="en",
        config=normalize_delivery_config("en", {"image_concurrency": 1, "tts_concurrency": 1}),
    )
    db_session.flush()

    nodes = build_series_chapter_graph(
        db_session,
        series_id=series_id,
        chapter_key="odyssey-04",
        variant_id=variant.delivery_variant_id,
    )

    assert nodes
    assert all(run_id in node.node_key for node in nodes)
    assert all(run_id in node.idempotency_key for node in nodes)
    assert all("visual-04" in node.idempotency_key for node in nodes)
    assert any("episode-04" in node.node_key for node in nodes if node.node_type != "story_plan")
    assert not any("episode-12" in node.node_key for node in nodes)
