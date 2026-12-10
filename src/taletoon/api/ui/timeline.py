"""Storyboard timeline renderer for video asset packages.

Each shot becomes a card with shot number/time-range, visual prompt, camera
prompt, and action prompt. The renderer is purely presentational; the page
module supplies the shot list (demo data on the placeholder page, persisted
multimodal analysis data on a content-item detail page later).
"""

from html import escape


def render_storyboard_timeline(shots: list[dict]) -> str:
    if not shots:
        return (
            "<section data-storyboard><h2>分镜时间轴</h2>"
            '<p class="muted">尚无分镜数据。运行多模态分析后会在这里显示。</p></section>'
        )
    rows: list[str] = []
    for shot in shots:
        rows.append(
            '<article class="storyboard-shot">'
            "<h3>镜头 "
            + escape(str(shot.get("shot_no", "")))
            + " · "
            + escape(str(shot.get("time_range", "")))
            + "</h3>"
            + "<p>"
            + escape(str(shot.get("visual_prompt", "")))
            + "</p>"
            + '<p class="muted">镜头：'
            + escape(str(shot.get("camera_prompt", "")))
            + "</p>"
            + '<p class="muted">动作：'
            + escape(str(shot.get("action_prompt", "")))
            + "</p>"
            + "</article>"
        )
    return "<section data-storyboard><h2>分镜时间轴</h2>" + "".join(rows) + "</section>"
