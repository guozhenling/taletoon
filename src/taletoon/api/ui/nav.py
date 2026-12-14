"""Side nav + page header for the workbench App Shell.

The nav is the single source of truth for the app's primary destinations.
``active`` keys off the same strings the page modules pass to
``render_app_shell`` so the current section highlights correctly.
"""

from html import escape

APP_NAME = "TaleToon"

# (key, label, href); labels are in the source locale and translated in the browser.
# The order is the way a newcomer works: pick a story, make it, watch it, configure.
NAV_ITEMS: list[tuple[str, str, str]] = [
    ("story_library", "故事库", "/story-library/view"),
    ("fairy_tale_comic", "童话制作", "/picturebooks/fairy-tale-comic/view"),
    ("tasks", "任务中心", "/tasks/view"),
    ("model_settings", "设置", "/settings/models/view"),
]

# Helpers that are not part of making a video.
TOOL_ITEMS: list[tuple[str, str, str]] = [
    ("image_generation", "图片生成", "/images/generate/view"),
]


def _links(items: list[tuple[str, str, str]], active: str) -> str:
    out: list[str] = []
    for key, label, href in items:
        current = ' aria-current="page"' if key == active else ""
        out.append(f'<a class="nav-link" href="{href}"{current}>{escape(label)}</a>')
    return "".join(out)


def render_side_nav(active: str) -> str:
    return (
        '<aside class="side-nav" data-side-nav>'
        f'<a class="brand" href="{NAV_ITEMS[0][2]}"><span class="brand-mark" aria-hidden="true"></span>'
        f"<span data-i18n-skip>{APP_NAME}</span></a>"
        f'<nav class="nav-group" aria-label="主导航">{_links(NAV_ITEMS, active)}</nav>'
        '<div class="nav-group-label">工具</div>'
        f'<nav class="nav-group" aria-label="工具">{_links(TOOL_ITEMS, active)}</nav>'
        '<div class="nav-footer"><span class="nav-group-label">语言</span>'
        '<div class="lang-switch" role="group" aria-label="界面语言">'
        '<button type="button" data-lang-choice="en" aria-pressed="true">EN</button>'
        '<button type="button" data-lang-choice="zh" aria-pressed="false" data-i18n-skip>中文</button>'
        "</div></div>"
        "</aside>"
    )


def _crumb_label(active: str) -> str:
    for key, label, _href in NAV_ITEMS + TOOL_ITEMS:
        if key == active:
            return label
    return ""


def render_top_context(title: str, subtitle: str | None = None, *, active: str = "", task_button: bool = True) -> str:
    subtitle_html = f'<p class="subtitle">{escape(subtitle)}</p>' if subtitle else ""
    section = _crumb_label(active)
    crumbs = f'<p class="crumbs"><span data-i18n-skip>{APP_NAME}</span> / {escape(section)}</p>' if section else ""
    actions = (
        '<div class="top-actions"><button type="button" class="btn task-trigger" data-task-toggle '
        'aria-controls="task-drawer" aria-expanded="false">任务<span class="dot" aria-hidden="true"></span></button></div>'
        if task_button
        else ""
    )
    return f'<header class="top-context"><div>{crumbs}<h1>{escape(title)}</h1>{subtitle_html}</div>{actions}</header>'
