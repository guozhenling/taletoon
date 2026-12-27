"""App Shell layout: assembles nav + page header + body + task drawer.

``render_app_shell`` is the single entry point every page module uses. It
injects the shared CSS/JS, the bootstrap payload (``window.__WORKBENCH__``),
the shared labels and i18n dictionary, the side nav (with the active section
highlighted), the page header, the page-specific ``body_html`` and,
optionally, the global task drawer.

Pages that render their own full observation layer (the task-center page)
pass ``task_drawer=False`` so the global drawer doesn't duplicate it.
"""

from html import escape
from json import dumps

from taletoon.api.ui.i18n import I18N_HEAD_JS, I18N_JS, i18n_bootstrap_json
from taletoon.api.ui.labels import STAGE_LABELS, TASK_STATUS_LABELS, TASK_TYPE_LABELS
from taletoon.api.ui.nav import APP_NAME, render_side_nav, render_top_context
from taletoon.api.ui.production_ui import PRODUCTION_CSS, PRODUCTION_UI_JS
from taletoon.api.ui.scripts import WORKBENCH_JS
from taletoon.api.ui.styles import FONT_LINKS, WORKBENCH_CSS
from taletoon.api.ui.task_drawer import render_task_drawer
from taletoon.downloads import folder_for


def _json_for_script(value: object) -> str:
    return dumps(value, ensure_ascii=False, default=str).replace("</", "<\\/")


def render_app_shell(
    *,
    active: str,
    title: str,
    body_html: str,
    subtitle: str | None = None,
    payload: dict | None = None,
    task_drawer: bool = True,
    extra_js: str = "",
    show_header: bool = True,
) -> str:
    bootstrap = _json_for_script(payload or {})
    labels = _json_for_script({"status": TASK_STATUS_LABELS, "type": TASK_TYPE_LABELS, "stage": STAGE_LABELS})
    downloads = _json_for_script({kind: folder_for(kind) is not None for kind in ("image", "video")})
    drawer = render_task_drawer(payload) if task_drawer else ""
    return f"""<!DOCTYPE html>
<html lang="en" data-lang="en">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>{escape(title)} · {APP_NAME}</title>
    <script>{I18N_HEAD_JS}</script>
    <script>{PRODUCTION_UI_JS}</script>
    {FONT_LINKS}
    <style>{WORKBENCH_CSS}{PRODUCTION_CSS}</style>
  </head>
  <body>
    <div class="app-shell" data-shell="workbench">
      {render_side_nav(active)}
      <main class="main-column">
        {render_top_context(title, subtitle, active=active, task_button=task_drawer) if show_header else ""}
        {body_html}
      </main>
      {drawer}
      <div data-toast role="status" hidden></div>
    </div>
    <script>window.__WORKBENCH__ = {bootstrap}; window.__LABELS__ = {labels}; window.__DOWNLOADS__ = {downloads};</script>
    <script>window.__I18N__ = {i18n_bootstrap_json()};</script>
    <script>{I18N_JS}</script>
    <script>{WORKBENCH_JS}</script>
    <script>{extra_js}</script>
  </body>
</html>"""
