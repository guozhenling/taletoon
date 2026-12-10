from __future__ import annotations

from io import BytesIO
import json

from PIL import Image
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from taletoon.db.base import Base
import taletoon.db.models  # noqa: F401
from taletoon.db.models import (
    FairyTaleCharacterDesignSheet,
    FairyTaleComicPage,
    FairyTaleComicPanel,
    FairyTaleVisualVersion,
    PicturebookAsset,
    PicturebookProject,
    StoryAdaptationRecord,
    StorySeriesChapterRun,
)
from taletoon.picturebook.fairy_tale_cover_service import (
    CoverContractError,
    build_chapter_cover_request,
    generate_fairy_tale_covers,
    select_chapter_story_beat,
    select_landscape_intro_scene,
    validate_chapter_cover_references,
)
from taletoon.story_library.odyssey_catalog import get_odyssey_chapter


def test_odyssey_chapter_cover_request_uses_chapter_roles_and_negative_constraints() -> None:
    request = build_chapter_cover_request(
        chapter_key="odyssey-04",
        visual_version_id="vv_1",
        reference_assets=["odysseus-sailor-sheet", "cyclops-sheet"],
    )

    assert "cyclops" in request.prompt.lower()
    assert "洞穴" in request.prompt
    assert "generic castle" in request.negative_prompt.lower()
    assert request.reference_asset_ids == ["odysseus-sailor-sheet", "cyclops-sheet"]


def test_chapter_cover_references_are_owned_approved_and_role_matched_before_provider() -> None:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            PicturebookProject(
                project_id="series-project", title="奥德赛", target_word="", generation_mode="fairy_tale_comic_v2"
            )
        )
        session.add(
            FairyTaleVisualVersion(
                visual_version_id="visual-04",
                project_id="series-project",
                adaptation_id="adaptation-04",
                version_no=1,
                status="approved",
                design_spec_json={},
            )
        )
        session.add(
            StorySeriesChapterRun(
                run_id="run-04",
                series_id="series",
                chapter_key="odyssey-04",
                project_id="series-project",
                visual_version_id="visual-04",
            )
        )
        session.add_all(
            [
                FairyTaleCharacterDesignSheet(
                    sheet_id="cyclops-sheet-record",
                    visual_version_id="visual-04",
                    character_id="cyclops",
                    form_key="default",
                    asset_ids_json={"sheet": "cyclops-asset"},
                    status="approved",
                ),
                PicturebookAsset(
                    asset_id="cyclops-asset",
                    project_id="series-project",
                    page_id=None,
                    asset_type="image",
                    path="cyclops.png",
                    asset_metadata={
                        "asset_role": "character_reference",
                        "character_id": "cyclops",
                        "form_key": "default",
                        "visual_version_id": "visual-04",
                    },
                ),
            ]
        )
        session.flush()

        with pytest.raises(CoverContractError, match="cover_reference_invalid"):
            validate_chapter_cover_references(
                session,
                project_id="series-project",
                visual_version_id="visual-04",
                chapter_key="odyssey-04",
                reference_asset_ids=["cyclops-asset", "missing-asset"],
            )


def test_chapter_story_beat_selection_is_deterministic_and_contract_safe() -> None:
    beats = [
        {"chapter_key": "odyssey-12", "order": 2, "summary": "reunion"},
        {"chapter_key": "odyssey-04", "order": 3, "summary": "escape"},
        {"chapter_key": "odyssey-04", "order": 1, "summary": "cave"},
    ]

    assert select_chapter_story_beat("odyssey-04", beats)["summary"] == "cave"
    assert "独眼巨人" in select_chapter_story_beat("odyssey-04", [])["summary"]


def test_series_cover_generation_keeps_shared_project_variants_scoped(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    calls = []

    def provider(prompt, **kwargs):
        calls.append((prompt, kwargs))
        size = tuple(map(int, kwargs["size"].split("x")))
        return _image(size)

    with Session(engine) as session:
        session.add(
            PicturebookProject(
                project_id="shared-project",
                title="奥德赛",
                target_word="",
                generation_mode="fairy_tale_comic_v2",
                story_brief={"source_id": "odyssey-04"},
            )
        )
        for chapter_key, visual_id, adaptation_id, episode_id, run_id in (
            ("odyssey-04", "visual-04", "adaptation-04", "episode-04", "run-04"),
            ("odyssey-12", "visual-12", "adaptation-12", "episode-12", "run-12"),
        ):
            chapter = get_odyssey_chapter(chapter_key)
            session.add(
                FairyTaleVisualVersion(
                    visual_version_id=visual_id,
                    project_id="shared-project",
                    adaptation_id=adaptation_id,
                    version_no=1,
                    style_preset="ancient_greek_epic_comic_v1",
                    status="approved",
                    design_spec_json={},
                )
            )
            session.add(
                StoryAdaptationRecord(
                    adaptation_id=adaptation_id,
                    project_id="shared-project",
                    source_id=chapter_key,
                    version=1,
                    status="confirmed",
                    is_current=chapter_key == "odyssey-04",
                    narrative_beats_json=[
                        {"chapter_key": chapter_key, "order": 1, "summary": f"{chapter_key} confirmed beat"}
                    ],
                )
            )
            session.add(
                StorySeriesChapterRun(
                    run_id=run_id,
                    series_id="odyssey",
                    chapter_key=chapter_key,
                    project_id="shared-project",
                    episode_id=episode_id,
                    visual_version_id=visual_id,
                    status="production",
                )
            )
            session.add(
                FairyTaleComicPage(
                    comic_page_id=f"page-{chapter_key}",
                    episode_id=episode_id,
                    visual_version_id=visual_id,
                    page_no=1,
                    layout_template="landscape_single_v2",
                    status="confirmed",
                )
            )
            session.add(
                FairyTaleComicPanel(
                    panel_id=f"panel-{chapter_key}",
                    comic_page_id=f"page-{chapter_key}",
                    panel_no=1,
                    crop_rect_json={},
                    character_ids_json=[character_id for character_id, _ in chapter.required_forms],
                    action=f"{chapter_key} action",
                    state_snapshot_json={},
                )
            )
            for character_id, form_key in chapter.required_forms:
                asset_id = f"{chapter_key}-{character_id}-{form_key}"
                path = tmp_path / f"{asset_id}.png"
                path.write_bytes(_image((240, 240)))
                session.add(
                    PicturebookAsset(
                        asset_id=asset_id,
                        project_id="shared-project",
                        page_id=None,
                        asset_type="image",
                        path=str(path),
                        mime_type="image/png",
                        asset_metadata={
                            "asset_role": "character_reference",
                            "character_id": character_id,
                            "form_key": form_key,
                            "visual_version_id": visual_id,
                        },
                    )
                )
                session.add(
                    FairyTaleCharacterDesignSheet(
                        sheet_id=f"sheet-{asset_id}",
                        visual_version_id=visual_id,
                        character_id=character_id,
                        form_key=form_key,
                        is_recurring=True,
                        design_spec_json={},
                        asset_ids_json={"sheet": asset_id},
                        status="approved",
                    )
                )
        session.commit()

        generate_fairy_tale_covers(
            session,
            project_id="shared-project",
            visual_version_id="visual-04",
            episode_id="episode-04",
            chapter_key="odyssey-04",
            chapter_run_id="run-04",
            provider=provider,
        )
        generate_fairy_tale_covers(
            session,
            project_id="shared-project",
            visual_version_id="visual-12",
            episode_id="episode-12",
            chapter_key="odyssey-12",
            chapter_run_id="run-12",
            provider=provider,
        )

    assert len(calls) == 4
    chapter_requests = [json.loads(prompt)["base"] for prompt, _ in calls]
    chapter_prompts = [item for item in chapter_requests]
    assert {item["chapter_key"] for item in chapter_prompts} == {"odyssey-04", "odyssey-12"}
    for chapter_key, run_id, visual_id in (
        ("odyssey-04", "run-04", "visual-04"),
        ("odyssey-12", "run-12", "visual-12"),
    ):
        matching = [item for item in chapter_prompts if item["chapter_key"] == chapter_key]
        assert len(matching) == 2
        assert all(item["chapter_run_id"] == run_id for item in matching)
        assert all(item["visual_version_id"] == visual_id for item in matching)
        assert all(item["reference_asset_ids"] for item in matching)
        assert all(
            all(asset_id.startswith(chapter_key) for asset_id in item["reference_asset_ids"]) for item in matching
        )
        assert all(chapter_key in item["chapter_beat"]["summary"] for item in matching)


def _image(size: tuple[int, int]) -> bytes:
    output = BytesIO()
    Image.new("RGB", size, "#7899bb").save(output, format="PNG")
    return output.getvalue()


def _seed(session: Session, tmp_path, *, approved: bool = True) -> None:
    session.add(
        PicturebookProject(
            project_id="project",
            title="皇帝的新装",
            target_word="",
            generation_mode="fairy_tale_comic_v2",
            story_brief={"source_title_zh": "皇帝的新装"},
        )
    )
    session.add(
        FairyTaleVisualVersion(
            visual_version_id="visual",
            project_id="project",
            adaptation_id="adaptation",
            version_no=1,
            style_preset="european_fairy_tale_comic_v1",
            status="approved",
            design_spec_json={},
        )
    )
    page = FairyTaleComicPage(
        comic_page_id="page-7",
        episode_id="episode",
        visual_version_id="visual",
        page_no=7,
        layout_template="landscape_single_v2",
        canvas_aspect_ratio="16:9",
        status="confirmed",
    )
    session.add(page)
    session.add(
        FairyTaleComicPanel(
            panel_id="panel-7",
            comic_page_id="page-7",
            panel_no=1,
            crop_rect_json={},
            character_ids_json=["emperor", "child", "crowd"],
            action="child points at emperor",
            state_snapshot_json={
                "character_contract": {
                    "required_character_ids": ["emperor", "child", "crowd"],
                    "forbidden_character_ids": [],
                }
            },
        )
    )
    for character_id in ("emperor", "child", "crowd"):
        path = tmp_path / f"{character_id}.png"
        path.write_bytes(_image((240, 240)))
        session.add(
            PicturebookAsset(
                asset_id=f"{character_id}-sheet",
                project_id="project",
                page_id=None,
                asset_type="image",
                path=str(path),
                mime_type="image/png",
            )
        )
        session.add(
            FairyTaleCharacterDesignSheet(
                sheet_id=f"sheet-{character_id}",
                visual_version_id="visual",
                character_id=character_id,
                form_key="default",
                is_recurring=True,
                design_spec_json={"name": character_id},
                asset_ids_json={"sheet": f"{character_id}-sheet"},
                status="approved" if approved else "draft",
            )
        )
    session.commit()


def test_cover_generation_uses_approved_scene_sheets_and_writes_two_aspects(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    calls = []

    def provider(prompt, **kwargs):
        calls.append(kwargs)
        size = kwargs["size"]
        return _image(tuple(map(int, size.split("x"))))

    with Session(engine) as session:
        _seed(session, tmp_path)
        result = generate_fairy_tale_covers(
            session, project_id="project", visual_version_id="visual", episode_id="episode", provider=provider
        )
        assert result.reference_asset_ids == ["child-sheet", "crowd-sheet", "emperor-sheet"]
        assert len(calls) == 2
        landscape = session.query(PicturebookAsset).filter_by(asset_id=result.landscape_asset_id).one()
        portrait = session.query(PicturebookAsset).filter_by(asset_id=result.portrait_asset_id).one()
        assert landscape.asset_metadata["selected_storyboard_page_id"] == "page-7"
        assert portrait.asset_metadata["cover_kind"] == "portrait_platform"
        assert Image.open(portrait.path).size == (1080, 1920)


def test_cover_generation_blocks_nonapproved_reference_sheets(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        _seed(session, tmp_path, approved=False)
        with pytest.raises(CoverContractError, match="cover_reference_missing"):
            generate_fairy_tale_covers(
                session,
                project_id="project",
                visual_version_id="visual",
                episode_id="episode",
                provider=lambda *_args, **_kwargs: _image((1920, 1080)),
            )


def test_landscape_intro_scene_prefers_story_conflict_over_first_page() -> None:
    pages = [
        {"comic_page_id": "page-1", "page_no": 1},
        {"comic_page_id": "page-5", "page_no": 5},
    ]
    panels = {
        "page-1": [{"action": "the kingdom is peaceful"}],
        "page-5": [{"action": "the wolf reaches grandmother's house before the girl"}],
    }

    selected = select_landscape_intro_scene(pages, panels)

    assert selected["comic_page_id"] == "page-5"


def test_cover_generation_reuses_existing_successful_cover_assets(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        _seed(session, tmp_path)
        paths = {}
        for kind, size in (("landscape_opening", (1920, 1080)), ("portrait_platform", (1080, 1920))):
            path = tmp_path / f"existing-{kind}.jpg"
            Image.new("RGB", size, "#7899bb").save(path)
            paths[kind] = path
            session.add(
                PicturebookAsset(
                    asset_id=f"existing-{kind}",
                    project_id="project",
                    page_id=None,
                    asset_type="image",
                    path=str(path),
                    mime_type="image/jpeg",
                    asset_metadata={
                        "asset_role": "fairy_tale_cover",
                        "cover_kind": kind,
                        "visual_version_id": "visual",
                        "episode_id": "episode",
                    },
                )
            )
        session.commit()

        result = generate_fairy_tale_covers(
            session,
            project_id="project",
            visual_version_id="visual",
            episode_id="episode",
            provider=lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("provider must not be called")),
        )

    assert result.landscape_asset_id == "existing-landscape_opening"
    assert result.portrait_asset_id == "existing-portrait_platform"
