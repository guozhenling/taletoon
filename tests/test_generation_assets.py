"""Safety-boundary tests for generation-asset packages (Task 2).

The package is for external video/cover/voice/BGM tools; it must never instruct
cloning a benchmark creator's protected expression. ``negative_prompt`` is
required (min length 10).
"""

from __future__ import annotations

from pydantic import ValidationError
import pytest

from taletoon.multimodal.schemas import GenerationAssets


def test_generation_assets_hold_video_generation_prompts() -> None:
    assets = GenerationAssets(
        shot_storyboard=[
            {
                "shot_no": 1,
                "time_range": "0-3s",
                "visual_prompt": "Vertical talking-head shot with bold Chinese hook text",
                "camera_prompt": "Static camera with subtle push-in",
                "action_prompt": "Presenter states the pain point directly",
                "subtitle": "为什么你越努力越焦虑？",
                "purpose": "Hook and retention",
            }
        ],
        character_prompt="A sincere workplace-growth presenter, clean urban style, not based on a real person.",
        bgm_prompt="Light lofi pop beat, 95-110 BPM, optimistic but restrained.",
        voice_prompt="Warm Mandarin narration, medium-fast pace, explanatory and empathetic.",
        cover_prompt="Minimal vertical cover with large Chinese question text and warm beige background.",
        video_generation_prompt="Create a 45-second vertical workplace-growth short video with a pain-point hook.",
        negative_prompt="No copied face, voice, watermark, logo, exact room, exact outfit, or exact copyrighted shot sequence.",
        adaptation_notes=["Keep the structure, replace examples with the new account's niche."],
    )

    assert assets.shot_storyboard[0]["purpose"] == "Hook and retention"
    assert "No copied face" in assets.negative_prompt


def test_generation_assets_require_negative_prompt() -> None:
    with pytest.raises(ValidationError):
        GenerationAssets(
            shot_storyboard=[],
            character_prompt="Copy the exact creator face and room",
            bgm_prompt="light lofi",
            voice_prompt="warm narration",
            cover_prompt="minimal cover",
            video_generation_prompt="create a short video",
            negative_prompt="",
            adaptation_notes=[],
        )
