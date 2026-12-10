from __future__ import annotations

import pytest

from taletoon.api.workbench_routes import ComicEpisodePipelineRequest


def test_comic_episode_request_has_compatible_subtitle_defaults() -> None:
    request = ComicEpisodePipelineRequest(
        project_id="project", adaptation_id="adaptation", visual_version_id="visual", episode_no=1
    )

    assert request.subtitle_mode == "bilingual"
    assert request.subtitle_style == "movie_bottom"
    assert request.subtitle_position == "bottom_safe"
    assert request.subtitle_font_size == "medium"


def test_comic_episode_request_accepts_subtitle_overrides() -> None:
    request = ComicEpisodePipelineRequest(
        project_id="project",
        adaptation_id="adaptation",
        visual_version_id="visual",
        episode_no=1,
        subtitle_mode="zh_only",
        subtitle_style="storybook_safe",
        subtitle_position="top_safe",
        subtitle_font_size="custom",
        subtitle_custom_font_size=54,
    )

    assert request.subtitle_mode == "zh_only"
    assert request.subtitle_custom_font_size == 54


@pytest.mark.parametrize(
    "field,value",
    [
        ("subtitle_mode", "both"),
        ("subtitle_style", "neon"),
        ("subtitle_position", "absolute"),
        ("subtitle_font_size", "huge"),
    ],
)
def test_comic_episode_request_rejects_invalid_subtitle_enum(field: str, value: str) -> None:
    with pytest.raises(ValueError):
        ComicEpisodePipelineRequest(
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_no=1,
            **{field: value},
        )


def test_comic_episode_request_rejects_custom_size_outside_range() -> None:
    with pytest.raises(ValueError):
        ComicEpisodePipelineRequest(
            project_id="project",
            adaptation_id="adaptation",
            visual_version_id="visual",
            episode_no=1,
            subtitle_font_size="custom",
            subtitle_custom_font_size=200,
        )
