"""Schema validation tests for multimodal analysis (Task 2)."""

from __future__ import annotations

from pydantic import ValidationError
import pytest

from taletoon.multimodal.schemas import GenerationAssets, MultimodalAnalysisResult


def test_multimodal_analysis_result_accepts_normalized_sections() -> None:
    result = MultimodalAnalysisResult(
        cover_style={
            "composition": "人物居中 + 大字标题",
            "dominant_colors": ["warm beige", "black"],
            "text_density": "high",
            "visual_hook": "强情绪问题句",
            "style_tags": ["知识感", "冲突感"],
        },
        video_structure={
            "opening_3s": "直接提出痛点",
            "segments": [{"time": "0-3s", "role": "hook"}],
            "pace": "medium-fast",
            "retention_devices": ["反问", "清单"],
        },
        audio_style={
            "bgm_mood": "light upbeat",
            "speech_ratio": 0.82,
            "voice_style": "口播解释型",
            "tempo": "fast",
        },
        shot_storyboard={"frames": [{"index": 1, "summary": "开场人物口播"}]},
        creative_patterns={
            "replicable_template": "痛点提问 -> 案例解释 -> 三步方法",
            "new_account_advice": ["开头 3 秒先给结果"],
        },
        generation_assets=GenerationAssets(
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
            video_generation_prompt="Create a 45-second vertical workplace-growth short video with a pain-point hook, example, three-step framework, and soft follow call-to-action.",
            negative_prompt="No copied face, voice, watermark, logo, exact room, exact outfit, or exact copyrighted shot sequence.",
            adaptation_notes=["Keep the structure, replace examples with the new account's niche."],
        ),
        raw_model_response={"ok": True},
    )

    assert result.cover_style["text_density"] == "high"
    assert result.video_structure["segments"][0]["role"] == "hook"
    assert result.generation_assets.character_prompt.startswith("A sincere")


def test_multimodal_analysis_result_requires_dict_sections() -> None:
    with pytest.raises(ValidationError):
        MultimodalAnalysisResult(cover_style="not-a-dict")  # type: ignore[arg-type]
