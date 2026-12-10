"""Side nav + top context bar for the workbench App Shell.

The nav is the single source of truth for the app's primary destinations.
``active`` keys off the same strings the page modules pass to
``render_app_shell`` so the current section highlights correctly.
"""

from html import escape

NAV_ITEMS: list[tuple[str, str, str]] = [
    ("fairy_tale_comic", "童话漫画短片", "/picturebooks/fairy-tale-comic/view"),
    ("story_library", "故事库", "/story-library/view"),
    ("picturebooks", "绘本短视频", "/picturebooks/view"),
    ("image_generation", "图片生成", "/images/generate/view"),
    ("model_settings", "模型设置", "/settings/models/view"),
    ("tasks", "任务中心", "/tasks/view"),
]


def render_side_nav(active: str) -> str:
    links: list[str] = []
    for key, label, href in NAV_ITEMS:
        current = ' aria-current="page"' if key == active else ""
        links.append(f'<a class="nav-link" href="{href}"{current}>{escape(label)}</a>')
    return (
        '<aside class="side-nav" data-side-nav>'
        '<div class="brand">内容情报工作台</div>'
        f'<nav class="nav-group">{"".join(links)}</nav>'
        "</aside>"
    )


def render_top_context(title: str, subtitle: str | None = None) -> str:
    subtitle_html = f"<p>{escape(subtitle)}</p>" if subtitle else ""
    return f'<header class="top-context"><h1>{escape(title)}</h1>{subtitle_html}</header>'
