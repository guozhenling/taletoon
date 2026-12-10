from taletoon.api.pages.story_library_page import render_story_library_page


def test_story_library_page_has_tabs_review_and_delete_confirmation() -> None:
    html = render_story_library_page({})
    assert 'data-story-type="public_domain"' in html
    assert 'data-story-type="original"' in html
    assert "确认通过并入库" in html
    assert "永久删除" in html
    assert "data-story-version-timeline" in html
    assert "data-story-risk-filter" in html
    assert "FormData" in html
    assert "deletion-preview" in html
    assert "data-reject-story" in html
    assert 'data-cancel-story type="button"' in html
    assert "[data-cancel-story]" in html


def test_story_library_page_formats_validation_errors_and_checks_summary_before_save() -> None:
    html = render_story_library_page({})

    assert "function apiErrorMessage(detail)" in html
    assert "请填写简短剧情说明" in html
    assert "apiErrorMessage(data.detail)" in html


def test_story_library_page_shows_approval_feedback_and_hides_completed_action() -> None:
    html = render_story_library_page({})

    assert "已确认通过并入库，可在童话漫画短片中选择此故事。" in html
    assert "正在入库…" in html
    assert "approveButton.hidden=item.item.status !== 'review_ready'" in html


def test_story_library_page_hides_physical_delete_for_system_managed_stories() -> None:
    html = render_story_library_page({})

    assert "deleteButton.hidden=isSystemManaged" in html
    assert "内置故事只能下架" in html


def test_story_library_page_exposes_expandable_odyssey_tree() -> None:
    html = render_story_library_page({})

    assert "data-odyssey-tree" in html
    assert "data-odyssey-disclosure" in html
    assert 'aria-label="展开《奥德赛》章节"' in html
    assert 'data-series="odyssey"' in html
    assert "战后启程" in html
    assert "弓箭试炼与家人团聚" in html


def test_story_library_odyssey_links_use_mounted_workbench_route() -> None:
    html = render_story_library_page({})

    assert "/picturebooks/fairy-tale-comic/view?series=odyssey" in html
    assert 'href="/fairy-tale-comic/view?series=odyssey' not in html


def test_story_library_page_has_series_root_detail_sections() -> None:
    html = render_story_library_page({})

    assert "data-series-detail" in html
    assert "data-series-summary" in html
    assert "data-series-chapters" in html
    assert "data-series-source" in html
    assert "data-series-workbench" in html
    assert "series.chapters.map" in html
