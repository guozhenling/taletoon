"""App Shell layout: assembles nav + top context + body + task drawer.

``render_app_shell`` is the single entry point every page module uses. It
injects the shared CSS/JS, the bootstrap payload (``window.__WORKBENCH__``),
the side nav (with the active section highlighted), the top context bar, the
page-specific ``body_html``, and (optionally) the global task drawer.

Pages that render their own full observation layer (the task-center page)
pass ``task_drawer=False`` so the global drawer doesn't duplicate it.
"""

from json import dumps

from taletoon.api.ui.nav import render_side_nav, render_top_context
from taletoon.api.ui.scripts import WORKBENCH_JS
from taletoon.api.ui.styles import WORKBENCH_CSS
from taletoon.api.ui.task_drawer import render_task_drawer


def render_app_shell(
    *,
    active: str,
    title: str,
    body_html: str,
    subtitle: str | None = None,
    payload: dict | None = None,
    task_drawer: bool = True,
    extra_js: str = "",
) -> str:
    bootstrap = dumps(payload or {}, ensure_ascii=False, default=str)
    drawer = render_task_drawer(payload) if task_drawer else ""
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>{title}</title>
    <style>{WORKBENCH_CSS}</style>
  </head>
  <body>
    <div class="app-shell" data-shell="workbench">
      {render_side_nav(active)}
      <main class="main-column">
        {render_top_context(title, subtitle)}
        {body_html}
      </main>
      {drawer}
    </div>
    <script>window.__WORKBENCH__ = {bootstrap};</script>
    <script>{WORKBENCH_JS}</script>
    <script>{extra_js}</script>
  </body>
</html>"""
