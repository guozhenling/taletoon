"""Regressions found running production on a fresh install."""

import pytest


def test_image_canvas_size_from_env_unblocks_landscape_pages(tmp_path, monkeypatch) -> None:
    from types import SimpleNamespace

    from taletoon.picturebook.image_pipeline import ComicImageContractError, resolve_comic_canvas_contract

    monkeypatch.chdir(tmp_path)
    page = SimpleNamespace(layout_template="landscape_quad_v2")
    with pytest.raises(ComicImageContractError, match="image_canvas_profile_missing"):
        resolve_comic_canvas_contract(page, None)

    monkeypatch.setenv("IMAGE_CANVAS_SIZE", "1920x1080")
    assert resolve_comic_canvas_contract(page, None).requested_size == "1920x1080"
    # A database row without a stored profile falls back to the same setting.
    row = SimpleNamespace(strategy_json={})
    assert resolve_comic_canvas_contract(page, row).requested_size == "1920x1080"

    monkeypatch.setenv("IMAGE_CANVAS_SIZE", "1536x1024")  # not 16:9
    with pytest.raises(ComicImageContractError):
        resolve_comic_canvas_contract(page, None)


def test_channel_intro_for_a_standalone_story_ignores_its_story_id() -> None:
    from taletoon.picturebook.fairy_tale_intro_package import build_channel_intro_text

    text = build_channel_intro_text(
        "阿里·科吉亚", story_summary="商人把金币藏在橄榄罐里。", language="zh", chapter_key="ali_cogia"
    )
    assert "阿里·科吉亚" in text and "章" not in text.split("阿里·科吉亚")[0]

    odyssey = build_channel_intro_text("奥德赛", language="zh", chapter_key="odyssey-01")
    assert "第01章" in odyssey
