"""The comic page prompt sent to the image model: content, hygiene and the anonymised fallback."""

from __future__ import annotations

import re

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from taletoon.db.base import Base
from taletoon.db.models import FairyTaleComicPage, FairyTaleComicPanel, FairyTaleVisualVersion, StoryboardFrameRecord
from taletoon.picturebook.comic_page_image_service import (
    _policy_safe_page_prompt,
    _prompt,
    _text_reference_fallback_prompt,
)
from taletoon.picturebook.comic_page_prompt import (
    CastMember,
    PageBrief,
    PanelBrief,
    cast_names,
    render_page_prompt,
)
from tests.test_comic_page_image_service import _seed_single_hero_page

PROMPT_CHAR_BUDGET = 4000


def _brief(**overrides) -> PageBrief:
    values = {
        "layout": "quad",
        "style": "European fairy-tale comic illustration",
        "cast": (
            CastMember("Odysseus", description="man in his 40s; short dark curly beard; wearing a red tunic"),
            CastMember("Athena"),
        ),
        "panels": (
            PanelBrief(1, "Odysseus looks at the sea.", ("Odysseus",), (), "Wide shot at dusk", "Black-rock shore"),
            PanelBrief(2, "A wave pushes him back.", ("Odysseus",), ("Athena",)),
            PanelBrief(3, "Empty shore at night.", (), ()),
            PanelBrief(4, "Athena enters the hall.", ("Athena",), (), mood="Watchful resolve"),
        ),
    }
    values.update(overrides)
    return PageBrief(**values)


def assert_prompt_hygiene(prompt: str) -> None:
    """Rules every page prompt must satisfy, whatever its content."""
    assert len(prompt) <= PROMPT_CHAR_BUDGET, len(prompt)
    assert not prompt.lstrip().startswith("{"), "prompt must be prose, not JSON"
    assert "/Users/" not in prompt and "\\\\" not in prompt and ".png" not in prompt, "no local file paths"
    assert not re.search(r"\b(sheet|pa|vv|comic|panel)_[0-9a-f]{8,}\b", prompt), "no internal ids"
    assert ": ." not in prompt and "None" not in prompt and "null" not in prompt, "no empty fields"
    assert not re.search(r"(?i)do not draw no\b|must not .* no ", prompt), "no double negatives"
    assert "_v1" not in prompt, "style presets must be expanded, not named"


def test_rendered_page_prompt_is_structured_prose() -> None:
    prompt = render_page_prompt(_brief())

    assert_prompt_hygiene(prompt)
    assert prompt.startswith("One 16:9 landscape comic page made of four equal 16:9 panels in a 2x2 grid")
    assert "- Odysseus: man in his 40s; short dark curly beard; wearing a red tunic." in prompt
    assert "- Athena: Original design as shown on the reference sheet." in prompt
    assert "Panel 1 (top-left): Shot: Wide shot at dusk. Setting: Black-rock shore." in prompt
    assert "Only Odysseus appears in this panel; Athena must not be visible." in prompt
    assert "Panel 3 (bottom-left): Empty shore at night. No named character appears" in prompt
    assert "Mood: Watchful resolve." in prompt


def test_long_storyboard_fields_are_clipped_to_keep_the_prompt_focused() -> None:
    long_action = "Odysseus walks along the shore " * 40
    prompt = render_page_prompt(_brief(panels=(PanelBrief(1, long_action, ("Odysseus",)),), layout="single"))

    assert_prompt_hygiene(prompt)
    assert "Scene:" in prompt
    assert "…" in prompt


def test_policy_safe_variant_replaces_every_cast_name() -> None:
    prompt = render_page_prompt(_brief())
    safe = _policy_safe_page_prompt(prompt)

    assert cast_names(prompt) == ["Odysseus", "Athena"]
    assert "Odysseus" not in safe and "Athena" not in safe
    assert "Only Figure A appears in this panel; Figure B must not be visible." in safe
    assert safe.startswith("Create a completely original fictional fairy-tale comic page.")


def test_text_reference_fallback_points_at_the_cast_descriptions() -> None:
    fallback = _text_reference_fallback_prompt(render_page_prompt(_brief()))

    assert "No reference image is attached" in fallback
    assert "character_reference_assets" not in fallback and "file path" not in fallback


def _page_prompt_with_frame(tmp_path, *, store_on_panel: bool) -> str:
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        _seed_single_hero_page(session, tmp_path)
        frame = StoryboardFrameRecord(
            frame_id="frame-1",
            episode_id="episode",
            frame_no=1,
            visual_action="主角出现",
            camera_direction="Low-angle medium shot",
            location="Moonlit castle gate",
            emotional_state="Quiet courage",
            props_json=["iron lantern"],
        )
        session.add(frame)
        panel = session.query(FairyTaleComicPanel).filter_by(panel_id="panel").one()
        if store_on_panel:
            panel.state_snapshot_json = {
                **panel.state_snapshot_json,
                "frame_visual": {"shot": "Stored close-up", "location": "Stored hall", "mood": "Stored calm"},
            }
        session.commit()
        page = session.query(FairyTaleComicPage).filter_by(comic_page_id="page").one()
        visual = session.query(FairyTaleVisualVersion).filter_by(visual_version_id="visual").one()
        prompt, references = _prompt(session, page, visual, project_id="project")
    assert references, "references are still returned for the provider request"
    return prompt


def test_page_prompt_uses_storyboard_shot_setting_and_mood(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    prompt = _page_prompt_with_frame(tmp_path, store_on_panel=True)

    assert_prompt_hygiene(prompt)
    assert "Shot: Stored close-up." in prompt and "Setting: Stored hall." in prompt and "Mood: Stored calm." in prompt
    assert "- Hero:" in prompt
    assert "Only Hero appears in this panel." in prompt


def test_older_panels_recover_frame_details_through_their_visual_action(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    prompt = _page_prompt_with_frame(tmp_path, store_on_panel=False)

    assert_prompt_hygiene(prompt)
    assert "Shot: Low-angle medium shot." in prompt
    assert "Setting: Moonlit castle gate." in prompt
    assert "Key props: iron lantern." in prompt
    assert "Mood: Quiet courage." in prompt
