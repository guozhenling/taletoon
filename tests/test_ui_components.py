from taletoon.api.ui.components import (
    render_empty_state,
)


def test_empty_state_has_guided_actions() -> None:
    html = render_empty_state("还没有视频资产包", "先去本地视频拆解生成。", [("去拆解", "/local-video/view")])
    assert "还没有视频资产包" in html
    assert "先去本地视频拆解生成。" in html
    assert 'href="/local-video/view"' in html
