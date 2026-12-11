import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session

from taletoon.api.fairy_tale_routes import _serialize_comic_page
from taletoon.db.base import Base
import taletoon.db.models  # noqa: F401
from taletoon.db.models import (
    FairyTaleCharacterDesignSheet,
    FairyTaleComicPage,
    FairyTaleComicPanel,
    PicturebookAsset,
    StoryAdaptationRecord,
    StoryboardFrameRecord,
    StoryEpisodeRecord,
)
from taletoon.picturebook.comic_panel_service import (
    approve_visual_version,
    canonical_comic_pages,
    create_comic_pages,
    create_visual_version,
    fill_missing_chinese_subtitles,
    inherit_character_design_assets,
    normalize_comic_page_character_ids,
    resolve_page_character_contract,
    rewrite_chinese_subtitles,
    validate_comic_page,
)
from taletoon.picturebook.fairy_tale_models import ComicPageDraft, StoryMapNode
from taletoon.picturebook.fairy_tale_service import _expand_narrative_beats


def test_comic_panel_tables_are_registered() -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    tables = set(inspect(engine).get_table_names())
    assert {
        "fairy_tale_visual_versions",
        "fairy_tale_character_design_sheets",
        "fairy_tale_comic_pages",
        "fairy_tale_comic_panels",
        "fairy_tale_narrative_segments",
    } <= tables


def test_page_audit_contract_round_trips_without_new_required_columns() -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        page = FairyTaleComicPage(
            comic_page_id="page-audit",
            episode_id="episode",
            visual_version_id="visual",
            page_no=1,
        )
        page.visual_audit_json = {
            "canvas_contract": {
                "requested_size": "1920x1080",
                "render_size": [1920, 1080],
            },
            "image_audit": {"status": "pending", "code": ""},
            "reference_set_hash": "refs-v1",
        }
        session.add(page)
        session.commit()
        session.expire_all()

        reloaded = session.query(FairyTaleComicPage).filter_by(comic_page_id=page.comic_page_id).one()

        assert reloaded.visual_audit_json["image_audit"]["status"] == "pending"


def test_legacy_comic_page_without_audit_metadata_remains_readable() -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        page = FairyTaleComicPage(
            comic_page_id="legacy-page",
            episode_id="episode",
            visual_version_id="visual",
            page_no=1,
        )
        session.add(page)
        session.commit()

        assert _serialize_comic_page(session, page)["visual_audit"] == {}


def test_panel_character_contract_round_trips_in_existing_state_snapshot() -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        panel = FairyTaleComicPanel(
            panel_id="panel-contract",
            comic_page_id="page",
            panel_no=1,
            state_snapshot_json={
                "scene_state": "marriage_offer",
                "character_contract": {
                    "required_character_ids": ["char_old_man", "char_fairy_wife"],
                    "forbidden_character_ids": ["char_eldest_brother"],
                    "background_extras": "none",
                },
            },
        )
        session.add(panel)
        session.commit()
        session.expire_all()

        reloaded = session.query(FairyTaleComicPanel).filter_by(panel_id=panel.panel_id).one()

        assert reloaded.state_snapshot_json == {
            "scene_state": "marriage_offer",
            "character_contract": {
                "required_character_ids": ["char_old_man", "char_fairy_wife"],
                "forbidden_character_ids": ["char_eldest_brother"],
                "background_extras": "none",
            },
        }


def test_new_visual_version_inherits_existing_turnaround_assets_with_new_metadata(tmp_path) -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    image_path = tmp_path / "hero-turnaround.png"
    image_path.write_bytes(b"image")
    with Session(engine) as session:
        previous = create_visual_version(
            session,
            project_id="project",
            adaptation_id="old-adaptation",
            characters=[{"character_id": "hero", "name": "主角"}],
            style_preset="storybook_comic_v1",
        )
        old_sheet = (
            session.query(FairyTaleCharacterDesignSheet).filter_by(visual_version_id=previous.visual_version_id).one()
        )
        old_asset = PicturebookAsset(
            asset_id="old-asset",
            project_id="project",
            asset_type="image",
            path=str(image_path),
            mime_type="image/png",
            provider="test",
            asset_metadata={
                "renderer": "fairy_tale_character_design_v1",
                "adaptation_id": "old-adaptation",
                "visual_version_id": previous.visual_version_id,
                "character_id": "hero",
                "form_key": "default",
            },
        )
        session.add(old_asset)
        old_sheet.asset_ids_json = {"sheet": old_asset.asset_id}
        session.flush()
        current = create_visual_version(
            session,
            project_id="project",
            adaptation_id="new-adaptation",
            characters=[{"character_id": "hero", "name": "主角"}],
            style_preset="storybook_comic_v1",
        )

        copied = (
            session.query(FairyTaleCharacterDesignSheet).filter_by(visual_version_id=current.visual_version_id).one()
        )
        assert copied.asset_ids_json["sheet"] != old_asset.asset_id
        inherited = session.query(PicturebookAsset).filter_by(asset_id=copied.asset_ids_json["sheet"]).one()
        assert inherited.path == str(image_path)
        assert inherited.asset_metadata["adaptation_id"] == "new-adaptation"
        assert inherited.asset_metadata["visual_version_id"] == current.visual_version_id
        assert inherited.asset_metadata["inherited_from_asset_id"] == old_asset.asset_id


def test_new_visual_version_can_add_missing_character_form_without_losing_default() -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        version = create_visual_version(
            session,
            project_id="project",
            adaptation_id="adaptation",
            characters=[{"character_id": "odysseus", "name": "奥德修斯"}],
            style_preset="storybook_comic_v1",
            required_forms=[{"character_id": "odysseus", "form_key": "sailor"}],
        )

        forms = sorted(
            sheet.form_key
            for sheet in session.query(FairyTaleCharacterDesignSheet).filter_by(
                visual_version_id=version.visual_version_id
            )
        )

    assert forms == ["default", "sailor"]


def test_inherit_character_design_assets_repairs_existing_empty_child_version(tmp_path) -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    image_path = tmp_path / "hero-turnaround.png"
    image_path.write_bytes(b"image")
    with Session(engine) as session:
        previous = create_visual_version(
            session,
            project_id="project",
            adaptation_id="old-adaptation",
            characters=[{"character_id": "hero", "name": "主角"}],
            style_preset="storybook_comic_v1",
        )
        old_sheet = (
            session.query(FairyTaleCharacterDesignSheet).filter_by(visual_version_id=previous.visual_version_id).one()
        )
        old_asset = PicturebookAsset(
            asset_id="old-asset",
            project_id="project",
            asset_type="image",
            path=str(image_path),
            mime_type="image/png",
            provider="test",
            asset_metadata={
                "renderer": "fairy_tale_character_design_v1",
                "adaptation_id": "old-adaptation",
                "visual_version_id": previous.visual_version_id,
                "character_id": "hero",
                "form_key": "default",
            },
        )
        session.add(old_asset)
        old_sheet.asset_ids_json = {"sheet": old_asset.asset_id}
        session.flush()
        current = create_visual_version(
            session,
            project_id="project",
            adaptation_id="new-adaptation",
            characters=[{"character_id": "hero", "name": "主角"}],
            style_preset="storybook_comic_v1",
        )
        current_sheet = (
            session.query(FairyTaleCharacterDesignSheet).filter_by(visual_version_id=current.visual_version_id).one()
        )
        current_sheet.asset_ids_json = {}
        session.flush()

        result = inherit_character_design_assets(session, current.visual_version_id)

        assert result == 1
        assert current_sheet.asset_ids_json["sheet"]


def test_create_comic_pages_maps_generic_storyboard_ids_to_visual_character_ids() -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        version = create_visual_version(
            session,
            project_id="project",
            adaptation_id="adaptation",
            characters=[{"character_id": "char_firouz_schah", "name": "Prince Firouz Schah"}],
            style_preset="storybook_comic_v1",
        )
        sheet = session.query(FairyTaleCharacterDesignSheet).one()
        sheet.asset_ids_json = {"sheet": "asset-sheet"}
        approve_visual_version(session, version.visual_version_id)
        session.add(
            StoryEpisodeRecord(
                episode_id="episode",
                adaptation_id="adaptation",
                episode_no=1,
                title="",
                start_story_beat_id="a",
                end_story_beat_id="b",
                summary="",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=[],
                ending_type="final_resolution",
                is_final_episode=True,
                estimated_cost_json={},
                episode_hash="hash",
                status="draft",
            )
        )
        for number in (1, 2):
            session.add(
                StoryboardFrameRecord(
                    frame_id=f"frame-{number}",
                    episode_id="episode",
                    frame_no=number,
                    story_beat_id="a",
                    narrative_beat_id="",
                    source_beat_ids_json=[],
                    causal_link_json={},
                    emotional_transition_json={},
                    characters_on_screen_json=[{"character_id": "char_1", "name": "Prince Firouz Schah"}],
                    location="宫殿",
                    props_json=[],
                    visual_action="走路",
                    emotional_state="",
                    narration="He walks.",
                    dialogue_segments_json=[],
                    subtitle_text="",
                    camera_direction="wide",
                    image_prompt_json={},
                    tts_style_json={},
                    previous_state_json={},
                    next_state_json={},
                    quality_checks_json={"subtitle_zh": "他走路。"},
                    narration_word_count=0,
                    dialogue_word_count=0,
                    visual_constraints_json={},
                    quality_result_json={},
                    status="draft",
                )
            )
        session.flush()

        pages = create_comic_pages(session, adaptation_id="adaptation", visual_version_id=version.visual_version_id)

        panel = (
            session.query(FairyTaleComicPanel)
            .filter_by(comic_page_id=pages[0].comic_page_id)
            .order_by(FairyTaleComicPanel.panel_no)
            .first()
        )
        assert panel.character_ids_json == ["char_firouz_schah"]
        # The frame's shot travels with the panel so the page image prompt can use it.
        assert panel.state_snapshot_json["frame_visual"]["shot"] == "wide"


def test_comic_page_uses_reviewed_contract_instead_of_context_characters() -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            StoryAdaptationRecord(
                adaptation_id="adaptation",
                project_id="project",
                source_id="story",
                story_quality_contract_version="fairy_tale_v3",
                story_map_json=[],
                story_fact_ledger_json=[],
                narrative_bridges_json=[],
                scene_beats_json=[],
                character_lifecycle_ledger_json=[],
                independent_review_json={},
                character_bible_json=[],
                narrative_beats_json=[],
                source_beat_coverage_json={},
                quality_result_json={},
                model_config_snapshot_json={},
                story_contract_snapshot_json={},
                fidelity_result_json={},
                visual_bible_json={},
                generation_diagnostics_json={},
                planning_prompt_versions_json={},
                review_result_json={},
            )
        )
        version = create_visual_version(
            session,
            project_id="project",
            adaptation_id="adaptation",
            characters=[
                {"character_id": "hero", "name": "Hero"},
                {"character_id": "mother", "name": "Mother"},
            ],
            style_preset="storybook_comic_v1",
        )
        for sheet in session.query(FairyTaleCharacterDesignSheet).all():
            sheet.asset_ids_json = {"sheet": "asset-sheet"}
        approve_visual_version(session, version.visual_version_id)
        session.add(
            StoryEpisodeRecord(
                episode_id="episode",
                adaptation_id="adaptation",
                episode_no=1,
                title="",
                start_story_beat_id="a",
                end_story_beat_id="a",
                summary="",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=[],
                ending_type="final_resolution",
                is_final_episode=True,
                estimated_cost_json={},
                episode_hash="hash",
                status="draft",
            )
        )
        session.add(
            StoryboardFrameRecord(
                frame_id="frame",
                episode_id="episode",
                frame_no=1,
                story_beat_id="a",
                narrative_beat_id="",
                source_beat_ids_json=[],
                causal_link_json={},
                emotional_transition_json={},
                characters_on_screen_json=[
                    {"character_id": "hero", "name": "Hero"},
                    {"character_id": "mother", "name": "Mother"},
                ],
                location="home",
                props_json=[],
                visual_action="Hero leaves",
                emotional_state="",
                narration="Hero leaves.",
                dialogue_segments_json=[],
                subtitle_text="",
                camera_direction="wide",
                image_prompt_json={},
                tts_style_json={},
                previous_state_json={},
                next_state_json={},
                quality_checks_json={
                    "subtitle_zh": "主角离开。",
                    "character_contract": {
                        "required_character_ids": ["hero"],
                        "forbidden_character_ids": ["mother"],
                    },
                },
                narration_word_count=0,
                dialogue_word_count=0,
                visual_constraints_json={},
                quality_result_json={},
                status="draft",
            )
        )
        session.flush()

        page = create_comic_pages(session, adaptation_id="adaptation", visual_version_id=version.visual_version_id)[0]
        panel = session.query(FairyTaleComicPanel).filter_by(comic_page_id=page.comic_page_id).one()

        assert panel.character_ids_json == ["hero"]
        assert resolve_page_character_contract(session, page)["required_character_ids"] == ["hero"]


def test_v3_comic_pages_use_landscape_quad_with_four_16_by_9_panels() -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        adaptation = StoryAdaptationRecord(
            adaptation_id="adaptation-v3",
            project_id="project",
            source_id="story",
            story_quality_contract_version="fairy_tale_v3",
            story_map_json=[],
            story_fact_ledger_json=[],
            narrative_bridges_json=[],
            scene_beats_json=[],
            character_lifecycle_ledger_json=[],
            independent_review_json={},
            character_bible_json=[],
            narrative_beats_json=[],
            source_beat_coverage_json={},
            quality_result_json={},
            model_config_snapshot_json={},
            story_contract_snapshot_json={},
            fidelity_result_json={},
            visual_bible_json={},
            generation_diagnostics_json={},
            planning_prompt_versions_json={},
            review_result_json={},
        )
        session.add(adaptation)
        version = create_visual_version(
            session,
            project_id="project",
            adaptation_id="adaptation-v3",
            characters=[{"character_id": "hero", "name": "Hero"}],
            style_preset="storybook_comic_v1",
        )
        sheet = session.query(FairyTaleCharacterDesignSheet).one()
        sheet.asset_ids_json = {"sheet": "asset-sheet"}
        approve_visual_version(session, version.visual_version_id)
        session.add(
            StoryEpisodeRecord(
                episode_id="episode-v3",
                adaptation_id="adaptation-v3",
                episode_no=1,
                title="",
                start_story_beat_id="a",
                end_story_beat_id="h",
                summary="",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=[],
                ending_type="final_resolution",
                is_final_episode=True,
                estimated_cost_json={},
                episode_hash="hash",
                status="draft",
            )
        )
        for number in range(1, 9):
            session.add(
                StoryboardFrameRecord(
                    frame_id=f"frame-v3-{number}",
                    episode_id="episode-v3",
                    frame_no=number,
                    story_beat_id=chr(96 + number),
                    narrative_beat_id="",
                    source_beat_ids_json=[chr(96 + number)],
                    source_fact_ids_json=[chr(96 + number)],
                    causal_link_json={"cause": "before", "effect": "after"},
                    emotional_transition_json={},
                    characters_on_screen_json=[{"character_id": "hero", "name": "Hero"}],
                    location="forest",
                    props_json=[],
                    visual_action=f"Action {number}",
                    emotional_state="",
                    narration=f"He acts {number}.",
                    dialogue_segments_json=[],
                    subtitle_text="",
                    camera_direction="wide",
                    image_prompt_json={},
                    tts_style_json={},
                    previous_state_json={},
                    next_state_json={},
                    quality_checks_json={"subtitle_zh": f"动作 {number}。"},
                    narration_word_count=0,
                    visual_constraints_json={},
                    quality_result_json={},
                    status="draft",
                )
            )
        session.flush()

        pages = create_comic_pages(session, adaptation_id="adaptation-v3", visual_version_id=version.visual_version_id)

        assert len(pages) == 2
        assert [page.page_no for page in pages] == [1, 2]
        assert all(page.layout_template == "landscape_quad_v2" for page in pages)
        panels = (
            session.query(FairyTaleComicPanel)
            .order_by(FairyTaleComicPanel.panel_id, FairyTaleComicPanel.panel_no)
            .all()
        )
        assert all(panel.crop_rect_json["width"] == 0.5 and panel.crop_rect_json["height"] == 0.5 for panel in panels)


@pytest.mark.parametrize("frame_count", [5, 6, 7])
def test_v3_trailing_frames_become_full_canvas_landscape_single_pages(frame_count: int) -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            StoryAdaptationRecord(
                adaptation_id="adaptation-v3-tail",
                project_id="project",
                source_id="story",
                story_quality_contract_version="fairy_tale_v3",
                story_map_json=[],
                story_fact_ledger_json=[],
                narrative_bridges_json=[],
                scene_beats_json=[],
                character_lifecycle_ledger_json=[],
                independent_review_json={},
                character_bible_json=[],
                narrative_beats_json=[],
                source_beat_coverage_json={},
                quality_result_json={},
                model_config_snapshot_json={},
                story_contract_snapshot_json={},
                fidelity_result_json={},
                visual_bible_json={},
                generation_diagnostics_json={},
                planning_prompt_versions_json={},
                review_result_json={},
            )
        )
        version = create_visual_version(
            session,
            project_id="project",
            adaptation_id="adaptation-v3-tail",
            characters=[
                {"character_id": "hero", "name": "Hero"},
                {"character_id": "tail_hero", "name": "Tail Hero"},
            ],
            style_preset="storybook_comic_v1",
        )
        for sheet in session.query(FairyTaleCharacterDesignSheet).all():
            sheet.asset_ids_json = {"sheet": "asset-sheet"}
        approve_visual_version(session, version.visual_version_id)
        session.add(
            StoryEpisodeRecord(
                episode_id="episode-v3-tail",
                adaptation_id="adaptation-v3-tail",
                episode_no=1,
                title="",
                start_story_beat_id="a",
                end_story_beat_id="z",
                summary="",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=[],
                ending_type="final_resolution",
                is_final_episode=True,
                estimated_cost_json={},
                episode_hash="hash",
                status="draft",
            )
        )
        for number in range(1, frame_count + 1):
            session.add(
                StoryboardFrameRecord(
                    frame_id=f"frame-v3-tail-{number}",
                    episode_id="episode-v3-tail",
                    frame_no=number,
                    story_beat_id=str(number),
                    narrative_beat_id="",
                    source_beat_ids_json=[str(number)],
                    source_fact_ids_json=[str(number)],
                    causal_link_json={"cause": "before", "effect": "after"},
                    emotional_transition_json={},
                    characters_on_screen_json=[
                        {
                            "character_id": "tail_hero" if number == 5 else "hero",
                            "name": "Tail Hero" if number == 5 else "Hero",
                        }
                    ],
                    location="forest",
                    props_json=[],
                    visual_action=f"Action {number}",
                    emotional_state="",
                    narration=f"He acts {number}.",
                    dialogue_segments_json=[],
                    subtitle_text="",
                    camera_direction="wide",
                    image_prompt_json={},
                    tts_style_json={},
                    previous_state_json={},
                    next_state_json={},
                    quality_checks_json={"subtitle_zh": f"动作 {number}。"},
                    narration_word_count=0,
                    dialogue_word_count=0,
                    visual_constraints_json={},
                    quality_result_json={},
                    status="draft",
                )
            )
        session.flush()

        pages = create_comic_pages(
            session, adaptation_id="adaptation-v3-tail", visual_version_id=version.visual_version_id
        )

        tail_count = frame_count - 4
        assert [page.layout_template for page in pages] == ["landscape_quad_v2"] + ["landscape_single_v2"] * tail_count
        assert all((page.canvas_aspect_ratio, page.panel_aspect_ratio) == ("16:9", "16:9") for page in pages)
        for page in pages[1:]:
            panels = session.query(FairyTaleComicPanel).filter_by(comic_page_id=page.comic_page_id).all()
            assert len(panels) == 1
            assert panels[0].crop_rect_json == {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0}
        tail_panel = session.query(FairyTaleComicPanel).filter_by(comic_page_id=pages[1].comic_page_id).one()
        tail_panel.character_ids_json = ["hero"]
        assert normalize_comic_page_character_ids(session, pages[1]) == 1
        assert tail_panel.character_ids_json == ["tail_hero"]


def test_landscape_single_page_requires_exactly_one_panel() -> None:
    panel = {
        "panel_no": 1,
        "crop_rect": {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0},
        "character_ids": ["hero"],
        "action": "Hero acts.",
        "segments": [{"subtitle_en": "Hero acts.", "subtitle_zh": "主角行动。", "tts_text_en": "Hero acts."}],
    }

    assert ComicPageDraft(page_no=2, layout_template="landscape_single_v2", panels=[panel])
    with pytest.raises(ValueError, match="landscape_single_v2"):
        ComicPageDraft(page_no=2, layout_template="landscape_single_v2", panels=[panel, panel])


def test_create_comic_pages_reuses_existing_plan_on_repeat_submission() -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        version = create_visual_version(
            session,
            project_id="project",
            adaptation_id="adaptation",
            characters=[{"character_id": "hero", "name": "Hero"}],
            style_preset="storybook_comic_v1",
        )
        sheet = session.query(FairyTaleCharacterDesignSheet).one()
        sheet.asset_ids_json = {"sheet": "asset-sheet"}
        approve_visual_version(session, version.visual_version_id)
        session.add(
            StoryEpisodeRecord(
                episode_id="episode",
                adaptation_id="adaptation",
                episode_no=1,
                title="",
                start_story_beat_id="a",
                end_story_beat_id="b",
                summary="",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=[],
                ending_type="final_resolution",
                is_final_episode=True,
                estimated_cost_json={},
                episode_hash="hash",
                status="draft",
            )
        )
        for number in (1, 2):
            session.add(
                StoryboardFrameRecord(
                    frame_id=f"frame-{number}",
                    episode_id="episode",
                    frame_no=number,
                    story_beat_id="a",
                    narrative_beat_id="",
                    source_beat_ids_json=[],
                    causal_link_json={},
                    emotional_transition_json={},
                    characters_on_screen_json=[{"character_id": "hero", "name": "Hero"}],
                    location="forest",
                    props_json=[],
                    visual_action=f"Action {number}",
                    emotional_state="",
                    narration=f"He acts {number}.",
                    dialogue_segments_json=[],
                    subtitle_text="",
                    camera_direction="wide",
                    image_prompt_json={},
                    tts_style_json={},
                    previous_state_json={},
                    next_state_json={},
                    quality_checks_json={"subtitle_zh": f"动作 {number}。"},
                    narration_word_count=0,
                    dialogue_word_count=0,
                    visual_constraints_json={},
                    quality_result_json={},
                    status="draft",
                )
            )
        session.flush()

        first = create_comic_pages(session, adaptation_id="adaptation", visual_version_id=version.visual_version_id)
        second = create_comic_pages(session, adaptation_id="adaptation", visual_version_id=version.visual_version_id)

        assert [page.comic_page_id for page in second] == [page.comic_page_id for page in first]
        assert session.query(FairyTaleComicPage).count() == 1


def test_canonical_comic_pages_preserves_asset_backed_page_without_deleting_duplicates() -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        pages = [
            FairyTaleComicPage(
                comic_page_id="old-page",
                episode_id="episode",
                visual_version_id="visual",
                page_no=1,
                status="confirmed",
            ),
            FairyTaleComicPage(
                comic_page_id="asset-page",
                episode_id="episode",
                visual_version_id="visual",
                page_no=1,
                status="confirmed",
                image_asset_id="asset",
            ),
        ]
        session.add_all(pages)
        session.flush()

        selected = canonical_comic_pages(pages)

        assert [page.comic_page_id for page in selected] == ["asset-page"]
        assert session.query(FairyTaleComicPage).count() == 2


def test_normalize_existing_comic_page_repairs_generic_storyboard_ids() -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        version = create_visual_version(
            session,
            project_id="project",
            adaptation_id="adaptation",
            characters=[{"character_id": "hero", "name": "Prince Firouz Schah"}],
            style_preset="storybook_comic_v1",
        )
        sheet = session.query(FairyTaleCharacterDesignSheet).one()
        sheet.asset_ids_json = {"sheet": "asset-sheet"}
        approve_visual_version(session, version.visual_version_id)
        session.add(
            StoryEpisodeRecord(
                episode_id="episode",
                adaptation_id="adaptation",
                episode_no=1,
                title="",
                start_story_beat_id="a",
                end_story_beat_id="b",
                summary="",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=[],
                ending_type="final_resolution",
                is_final_episode=True,
                estimated_cost_json={},
                episode_hash="hash",
                status="draft",
            )
        )
        for number in (1, 2):
            session.add(
                StoryboardFrameRecord(
                    frame_id=f"frame-{number}",
                    episode_id="episode",
                    frame_no=number,
                    story_beat_id="a",
                    narrative_beat_id="",
                    source_beat_ids_json=[],
                    causal_link_json={},
                    emotional_transition_json={},
                    characters_on_screen_json=[{"character_id": "char_1", "name": "Prince Firouz Schah"}],
                    location="宫殿",
                    props_json=[],
                    visual_action="走路",
                    emotional_state="",
                    narration="He walks.",
                    dialogue_segments_json=[],
                    subtitle_text="",
                    camera_direction="wide",
                    image_prompt_json={},
                    tts_style_json={},
                    previous_state_json={},
                    next_state_json={},
                    quality_checks_json={"subtitle_zh": "他走路。"},
                    narration_word_count=0,
                    dialogue_word_count=0,
                    visual_constraints_json={},
                    quality_result_json={},
                    status="draft",
                )
            )
        session.flush()
        pages = create_comic_pages(session, adaptation_id="adaptation", visual_version_id=version.visual_version_id)
        panel = (
            session.query(FairyTaleComicPanel)
            .filter_by(comic_page_id=pages[0].comic_page_id)
            .order_by(FairyTaleComicPanel.panel_no)
            .first()
        )
        panel.character_ids_json = ["char_1"]

        assert normalize_comic_page_character_ids(session, pages[0]) == 1
        assert panel.character_ids_json == ["hero"]


def test_confirmed_visual_version_creates_bilingual_two_panel_page() -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        version = create_visual_version(
            session,
            project_id="project",
            adaptation_id="adaptation",
            characters=[
                {"character_id": "frog_prince", "name": "青蛙王子", "role": "主角", "goal": "解除魔咒"},
                {"character_id": "princess", "name": "公主", "role": "主角", "goal": "找回金球"},
            ],
            style_preset="european_fairy_tale_comic_v1",
        )
        with pytest.raises(ValueError, match="三视图资产"):
            approve_visual_version(session, version.visual_version_id)
        for sheet in (
            session.query(FairyTaleCharacterDesignSheet).filter_by(visual_version_id=version.visual_version_id).all()
        ):
            sheet.asset_ids_json = {"sheet": "asset-sheet"}
        approve_visual_version(session, version.visual_version_id)
        session.add(
            StoryEpisodeRecord(
                episode_id="episode",
                adaptation_id="adaptation",
                episode_no=1,
                title="金球落井",
                start_story_beat_id="a",
                end_story_beat_id="b",
                summary="",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=[],
                ending_type="phase_resolution",
                is_final_episode=False,
                estimated_cost_json={},
                episode_hash="hash",
                status="draft",
            )
        )
        for number in (1, 2):
            session.add(
                StoryboardFrameRecord(
                    frame_id=f"frame-{number}",
                    episode_id="episode",
                    frame_no=number,
                    story_beat_id="a",
                    narrative_beat_id="",
                    source_beat_ids_json=[],
                    causal_link_json={},
                    emotional_transition_json={},
                    characters_on_screen_json=[{"character_id": "princess"}],
                    location="花园",
                    props_json=[],
                    visual_action="公主寻找金球",
                    emotional_state="担心",
                    narration="The princess looks for her golden ball.",
                    dialogue_segments_json=[],
                    subtitle_text="",
                    camera_direction="medium shot",
                    image_prompt_json={},
                    tts_style_json={},
                    previous_state_json={},
                    next_state_json={},
                    quality_checks_json={
                        "subtitle_zh": "公主正在寻找她的金球。",
                        "character_contract": {
                            "required_character_ids": ["princess"],
                            "forbidden_character_ids": ["frog_prince"],
                            "background_extras": "none",
                            "scene_role": "search",
                        },
                    },
                    narration_word_count=0,
                    dialogue_word_count=0,
                    visual_constraints_json={},
                    quality_result_json={},
                    status="draft",
                )
            )
        session.flush()
        pages = create_comic_pages(session, adaptation_id="adaptation", visual_version_id=version.visual_version_id)
        draft = validate_comic_page(session, pages[0].comic_page_id)
        assert len(draft.panels) == 2
        assert draft.panels[0].segments[0].subtitle_zh == "公主正在寻找她的金球。"
        assert draft.panels[0].state_snapshot["character_contract"]["required_character_ids"] == ["princess"]
        sheets = (
            session.query(FairyTaleCharacterDesignSheet).filter_by(visual_version_id=version.visual_version_id).all()
        )
        assert {sheet.form_key for sheet in sheets if sheet.character_id == "frog_prince"} == {"frog", "prince"}


def test_comic_page_rejects_missing_chinese_subtitle() -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        version = create_visual_version(
            session,
            project_id="project",
            adaptation_id="adaptation",
            characters=[{"character_id": "hero", "name": "主角"}],
            style_preset="storybook_comic_v1",
        )
        for sheet in (
            session.query(FairyTaleCharacterDesignSheet).filter_by(visual_version_id=version.visual_version_id).all()
        ):
            sheet.asset_ids_json = {"sheet": "asset-sheet"}
        approve_visual_version(session, version.visual_version_id)
        session.add(
            StoryEpisodeRecord(
                episode_id="episode",
                adaptation_id="adaptation",
                episode_no=1,
                title="",
                start_story_beat_id="a",
                end_story_beat_id="b",
                summary="",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=[],
                ending_type="phase_resolution",
                is_final_episode=False,
                estimated_cost_json={},
                episode_hash="hash",
                status="draft",
            )
        )
        for number in (1, 2):
            session.add(
                StoryboardFrameRecord(
                    frame_id=f"frame-{number}",
                    episode_id="episode",
                    frame_no=number,
                    story_beat_id="a",
                    narrative_beat_id="",
                    source_beat_ids_json=[],
                    causal_link_json={},
                    emotional_transition_json={},
                    characters_on_screen_json=[],
                    location="",
                    props_json=[],
                    visual_action="走路",
                    emotional_state="",
                    narration="Walk home.",
                    dialogue_segments_json=[],
                    subtitle_text="",
                    camera_direction="wide",
                    image_prompt_json={},
                    tts_style_json={},
                    previous_state_json={},
                    next_state_json={},
                    quality_checks_json={},
                    narration_word_count=0,
                    dialogue_word_count=0,
                    visual_constraints_json={},
                    quality_result_json={},
                    status="draft",
                )
            )
        session.flush()
        with pytest.raises(ValueError, match="缺少中文释义"):
            create_comic_pages(session, adaptation_id="adaptation", visual_version_id=version.visual_version_id)


def test_missing_chinese_is_filled_by_translation_contract() -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            StoryEpisodeRecord(
                episode_id="episode",
                adaptation_id="adaptation",
                episode_no=1,
                title="",
                start_story_beat_id="a",
                end_story_beat_id="b",
                summary="",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=[],
                ending_type="phase_resolution",
                is_final_episode=False,
                estimated_cost_json={},
                episode_hash="hash",
                status="draft",
            )
        )
        session.add(
            StoryboardFrameRecord(
                frame_id="frame",
                episode_id="episode",
                frame_no=1,
                story_beat_id="a",
                narrative_beat_id="",
                source_beat_ids_json=[],
                causal_link_json={},
                emotional_transition_json={},
                characters_on_screen_json=[],
                location="",
                props_json=[],
                visual_action="走路",
                emotional_state="",
                narration="The frog jumps.",
                dialogue_segments_json=[],
                subtitle_text="",
                camera_direction="wide",
                image_prompt_json={},
                tts_style_json={},
                previous_state_json={},
                next_state_json={},
                quality_checks_json={},
                narration_word_count=0,
                dialogue_word_count=0,
                visual_constraints_json={},
                quality_result_json={},
                status="draft",
            )
        )
        session.flush()
        fill_missing_chinese_subtitles(
            session,
            adaptation_id="adaptation",
            translate=lambda frames: {"items": [{"frame_id": frames[0]["frame_id"], "subtitle_zh": "青蛙跳起来。"}]},
        )
        assert session.query(StoryboardFrameRecord).one().quality_checks_json["subtitle_zh"] == "青蛙跳起来。"


def test_chinese_rewrite_replaces_existing_literal_translation() -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            StoryEpisodeRecord(
                episode_id="episode",
                adaptation_id="adaptation",
                episode_no=1,
                title="",
                start_story_beat_id="a",
                end_story_beat_id="b",
                summary="",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=[],
                ending_type="phase_resolution",
                is_final_episode=False,
                estimated_cost_json={},
                episode_hash="hash",
                status="draft",
            )
        )
        session.add(
            StoryboardFrameRecord(
                frame_id="frame",
                episode_id="episode",
                frame_no=1,
                story_beat_id="a",
                narrative_beat_id="",
                source_beat_ids_json=["mother_instruction"],
                causal_link_json={},
                emotional_transition_json={},
                characters_on_screen_json=[],
                location="",
                props_json=[],
                visual_action="出发",
                emotional_state="",
                narration="Red Cap starts walking.",
                dialogue_segments_json=[],
                subtitle_text="",
                camera_direction="wide",
                image_prompt_json={},
                tts_style_json={},
                previous_state_json={},
                next_state_json={},
                quality_checks_json={"subtitle_zh": "小红帽开始走路。"},
                narration_word_count=0,
                dialogue_word_count=0,
                visual_constraints_json={},
                quality_result_json={},
                status="draft",
            )
        )
        session.flush()
        rewrite_chinese_subtitles(
            session,
            adaptation_id="adaptation",
            rewrite=lambda frames: {
                "items": [{"frame_id": frames[0]["frame_id"], "subtitle_zh": "小红帽提着篮子，朝外婆家出发了。"}]
            },
        )
        assert (
            session.query(StoryboardFrameRecord).one().quality_checks_json["subtitle_zh"]
            == "小红帽提着篮子，朝外婆家出发了。"
        )


def test_expanded_narrative_beats_reserve_visible_final_resolution_without_stage_labels() -> None:
    beats = _expand_narrative_beats(
        [
            StoryMapNode(beat_id="gold_ball", summary="The princess loses her golden ball in the deep well.", order=1),
            StoryMapNode(beat_id="home", summary="The princess returns home with the ball.", order=2),
        ]
    )

    assert [beat.narrative_beat_id for beat in beats] == [
        "nb_01_setup",
        "nb_01_action",
        "nb_01_reaction",
        "nb_02_setup",
        "nb_02_action",
        "nb_02_reaction",
        "nb_02_resolution",
        "nb_02_epilogue",
    ]
    assert all("角色面对" not in beat.action for beat in beats)
    assert all("角色回应" not in beat.action for beat in beats)
    assert all(beat.action == "The princess loses her golden ball in the deep well." for beat in beats[:3])
    assert all(beat.action == "The princess returns home with the ball." for beat in beats[3:])


def test_comic_page_rejects_chinese_in_english_or_tts_tracks() -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        version = create_visual_version(
            session,
            project_id="project",
            adaptation_id="adaptation",
            characters=[{"character_id": "hero", "name": "主角"}],
            style_preset="storybook_comic_v1",
        )
        for sheet in (
            session.query(FairyTaleCharacterDesignSheet).filter_by(visual_version_id=version.visual_version_id).all()
        ):
            sheet.asset_ids_json = {"sheet": "asset-sheet"}
        approve_visual_version(session, version.visual_version_id)
        session.add(
            StoryEpisodeRecord(
                episode_id="episode",
                adaptation_id="adaptation",
                episode_no=1,
                title="",
                start_story_beat_id="a",
                end_story_beat_id="b",
                summary="",
                opening_state_json={},
                closing_state_json={},
                narrative_beat_ids_json=[],
                ending_type="phase_resolution",
                is_final_episode=False,
                estimated_cost_json={},
                episode_hash="hash",
                status="draft",
            )
        )
        for number in (1, 2):
            session.add(
                StoryboardFrameRecord(
                    frame_id=f"frame-{number}",
                    episode_id="episode",
                    frame_no=number,
                    story_beat_id="a",
                    narrative_beat_id="",
                    source_beat_ids_json=[],
                    causal_link_json={},
                    emotional_transition_json={},
                    characters_on_screen_json=[],
                    location="",
                    props_json=[],
                    visual_action="走路",
                    emotional_state="",
                    narration="角色面对：The frog waits.",
                    dialogue_segments_json=[],
                    subtitle_text="",
                    camera_direction="wide",
                    image_prompt_json={},
                    tts_style_json={},
                    previous_state_json={},
                    next_state_json={},
                    quality_checks_json={"subtitle_zh": "青蛙等待。"},
                    narration_word_count=0,
                    dialogue_word_count=0,
                    visual_constraints_json={},
                    quality_result_json={},
                    status="draft",
                )
            )
        session.flush()

        with pytest.raises(ValueError, match="英文字幕或配音文本包含中文"):
            create_comic_pages(session, adaptation_id="adaptation", visual_version_id=version.visual_version_id)
