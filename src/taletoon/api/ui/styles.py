"""Design tokens and shared CSS for the workbench App Shell.

A single ``WORKBENCH_CSS`` string injected into every page by
``render_app_shell``. The palette echoes the legacy homepage (warm cream +
amber accent + deep navy) so the redesigned shell feels like the same app.
"""

WORKBENCH_CSS = """
:root {
  --bg: #f5efe4;
  --surface: rgba(255, 252, 246, 0.88);
  --surface-strong: #fffaf2;
  --ink: #162033;
  --ink-soft: rgba(22, 32, 51, 0.68);
  --nav: #101828;
  --nav-soft: rgba(16, 24, 40, 0.82);
  --accent: #c45a1a;
  --accent-2: #e6a15c;
  --accent-soft: rgba(196, 90, 26, 0.14);
  --line: rgba(22, 32, 51, 0.12);
  --ok: #1f7a4d;
  --warn: #9a6a10;
  --err: #b42318;
  --radius-xl: 26px;
  --radius-lg: 18px;
  --radius-md: 12px;
  --shadow: 0 22px 70px rgba(22, 32, 51, 0.14);
}
* { box-sizing: border-box; }
body {
  margin: 0;
  min-height: 100vh;
  font-family: "Avenir Next", "Segoe UI", "PingFang SC", sans-serif;
  color: var(--ink);
  background:
    radial-gradient(circle at 8% 6%, rgba(196, 90, 26, 0.18), transparent 28%),
    radial-gradient(circle at 95% 12%, rgba(16, 24, 40, 0.12), transparent 24%),
    linear-gradient(145deg, #fbf6ee 0%, var(--bg) 100%);
}
a { color: inherit; }
.app-shell {
  min-height: 100vh;
  display: grid;
  grid-template-columns: 248px minmax(0, 1fr) 320px;
  gap: 18px;
  padding: 18px;
}
.side-nav {
  position: sticky;
  top: 18px;
  height: calc(100vh - 36px);
  padding: 18px;
  border-radius: var(--radius-xl);
  color: #fff7ed;
  background: linear-gradient(180deg, var(--nav), #1f2937);
  box-shadow: var(--shadow);
}
.brand { font-weight: 800; letter-spacing: -0.03em; font-size: 20px; margin-bottom: 18px; }
.nav-group { display: grid; gap: 6px; }
.nav-link {
  display: flex;
  align-items: center;
  justify-content: space-between;
  text-decoration: none;
  padding: 11px 12px;
  border-radius: 14px;
  color: rgba(255, 247, 237, 0.78);
  font-size: 14px;
  font-weight: 700;
}
.nav-link:hover { color: #fff; background: rgba(255, 255, 255, 0.06); }
.nav-link[aria-current="page"] {
  color: #fff;
  background: rgba(255, 255, 255, 0.12);
}
.main-column { min-width: 0; display: grid; gap: 18px; align-content: start; }
.top-context, .panel, .task-drawer {
  border: 1px solid var(--line);
  background: var(--surface);
  box-shadow: var(--shadow);
  border-radius: var(--radius-xl);
}
.top-context { padding: 20px 24px; }
.top-context h1 { margin: 0; font-size: clamp(24px, 3.6vw, 38px); letter-spacing: -0.04em; }
.top-context p { margin: 8px 0 0; color: var(--ink-soft); line-height: 1.55; }
.panel { padding: 20px; }
.panel h2 { margin: 0 0 14px; font-size: 17px; }
.panel h3 { margin: 0 0 8px; font-size: 14px; }
.task-drawer {
  position: sticky;
  top: 18px;
  height: calc(100vh - 36px);
  padding: 18px;
  overflow: auto;
}
.task-drawer h2 { margin: 0 0 8px; font-size: 16px; }
.status-chip {
  display: inline-flex;
  align-items: center;
  border-radius: 999px;
  padding: 4px 10px;
  font-size: 12px;
  font-weight: 800;
  background: rgba(22, 32, 51, 0.08);
}
.status-chip.running { background: var(--accent-soft); color: var(--accent); }
.status-chip.succeeded { background: rgba(31, 122, 77, 0.14); color: var(--ok); }
.status-chip.failed { background: rgba(180, 35, 24, 0.12); color: var(--err); }
.status-chip.stale { background: rgba(154, 106, 16, 0.16); color: var(--warn); }
.status-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(120px, 1fr)); gap: 10px; }
.status-item { display: grid; gap: 3px; }
.status-item .k { font-size: 11px; text-transform: uppercase; letter-spacing: 0.1em; color: var(--ink-soft); }
.status-item .v { font-size: 14px; font-weight: 600; word-break: break-word; }
.event-log {
  max-height: 260px; overflow-y: auto; border-radius: 14px;
  background: rgba(16, 24, 40, 0.95); color: #f9f4ec; font-family: "SF Mono", "Menlo", monospace; font-size: 12.5px;
}
.event-row { display: grid; grid-template-columns: 84px 100px 64px 1fr; gap: 10px; padding: 7px 12px; border-top: 1px solid rgba(255,255,255,0.07); align-items: baseline; }
.event-row:first-child { border-top: 0; }
.event-row .lvl { font-size: 10px; text-transform: uppercase; letter-spacing: 0.08em; }
.lvl-info { color: #cfe3ff; } .lvl-success { color: #8ff0b6; } .lvl-warning { color: #ffd28a; } .lvl-error { color: #ff9c8f; }
.event-log .empty { padding: 18px; color: rgba(255,255,255,0.5); }
.result-box { border-radius: 14px; padding: 14px 16px; background: rgba(255,255,255,0.7); border: 1px solid var(--line); }
.result-box .artifact-path { word-break: break-all; font-family: "SF Mono", "Menlo", monospace; font-size: 13px; }
.result-box .hint { color: var(--ink-soft); font-size: 13px; }
details.diag { margin-top: 10px; }
details.diag summary { cursor: pointer; font-size: 12px; color: var(--ink-soft); }
details.diag pre { margin: 8px 0 0; padding: 12px; border-radius: 10px; background: rgba(16, 24, 40, 0.92); color: #f9f4ec; font-size: 11.5px; white-space: pre-wrap; word-break: break-word; }
.grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 16px; }
.grid-3 { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; }
.muted { color: var(--ink-soft); font-size: 13px; line-height: 1.55; }
.empty-state { padding: 28px; border: 1px dashed var(--line); border-radius: var(--radius-lg); background: rgba(255, 255, 255, 0.42); }
.empty-state h2 { margin: 0 0 6px; font-size: 16px; }
.empty-state h3 { margin: 0 0 6px; font-size: 16px; }
.tabs { display: flex; gap: 8px; margin-bottom: 14px; flex-wrap: wrap; }
.tab {
  appearance: none; border: 1px solid var(--line); background: rgba(255,255,255,0.7);
  color: var(--ink); padding: 9px 14px; border-radius: 999px; font-weight: 600; cursor: pointer; font-size: 13px;
}
.tab[aria-selected="true"] { background: linear-gradient(135deg, var(--accent), #e07a2f); color: #fff; border-color: transparent; }
form.task-form, form.inline { display: grid; gap: 11px; }
label { display: grid; gap: 5px; font-size: 13px; font-weight: 600; }
.field-stack { display: flex; flex-direction: column; gap: 8px; }
.picker { position: relative; display: grid; gap: 8px; }
.picker-trigger { text-align: left; width: 100%; border: 1px solid rgba(22, 32, 51, 0.16); background: rgba(255,255,255,0.95); border-radius: 12px; padding: 11px 13px; cursor: pointer; color: var(--ink); }
.picker-panel { border: 1px solid var(--line); border-radius: 14px; padding: 10px; background: var(--surface-strong); box-shadow: var(--shadow); z-index: 5; }
.picker-search { width: 100%; margin-bottom: 8px; }
.picker-option { display: grid; gap: 4px; width: 100%; padding: 10px; text-align: left; border: 1px solid transparent; background: transparent; border-radius: 10px; cursor: pointer; }
.picker-option:hover { border-color: var(--accent); background: var(--surface); }
.picker-option span { color: var(--ink-soft); font-size: 12px; }
.picker-selected { display: flex; flex-wrap: wrap; gap: 6px; }
.chip { display: inline-flex; align-items: center; gap: 4px; border-radius: 999px; padding: 5px 9px; background: var(--accent-soft); color: var(--accent); font-size: 12px; font-weight: 800; }
.chip button { margin-left: 4px; border: 0; background: transparent; cursor: pointer; color: inherit; }
.advanced-field { color: var(--ink-soft); font-size: 12px; }
.choice-row { display: flex; flex-wrap: wrap; gap: 8px; }
.choice-chip { display: inline-flex; align-items: center; gap: 6px; padding: 8px 10px; border: 1px solid var(--line); border-radius: 999px; background: rgba(255,255,255,0.62); cursor: pointer; }
.checkbox-row { display: flex; gap: 8px; align-items: flex-start; }
.checkbox-row input[type="checkbox"] { min-width: 20px; width: 20px; height: 20px; cursor: pointer; padding: 0; }
.checkbox-row span { font-size: 13px; font-weight: 500; color: var(--ink); }
input, select, textarea { width: 100%; padding: 11px 13px; border-radius: 12px; border: 1px solid rgba(22, 32, 51, 0.16); background: rgba(255,255,255,0.95); color: var(--ink); }
input:disabled, select:disabled { background: rgba(22,32,51,0.06); color: var(--ink-soft); }
input[type="file"] { padding: 8px; }
input[type="checkbox"] { width: auto; }
.hint { color: var(--ink-soft); font-size: 12px; line-height: 1.5; }
.field-error { color: var(--err); font-size: 12px; font-weight: 500; min-height: 1px; }
.submit-row { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.btn {
  appearance: none; border: 0; border-radius: 999px; padding: 11px 18px;
  font-weight: 800; cursor: pointer; text-decoration: none; display: inline-flex;
  align-items: center; justify-content: center; gap: 8px; font-size: 13px;
}
.btn.primary { background: linear-gradient(135deg, var(--accent), #e07a2f); color: white; }
.btn.ghost { background: rgba(255, 255, 255, 0.72); border: 1px solid var(--line); color: var(--ink); }
button:disabled, .btn[aria-disabled="true"] { opacity: 0.55; cursor: not-allowed; }
.status-badge { font-size: 12px; font-weight: 600; padding: 5px 10px; border-radius: 999px; background: rgba(22,32,51,0.08); }
.status-badge.is-running { background: var(--accent-soft); color: var(--accent); }
.status-badge.is-succeeded { background: rgba(31, 122, 77, 0.14); color: var(--ok); }
.status-badge.is-failed { background: rgba(180, 35, 24, 0.14); color: var(--err); }
.status-badge.is-stale { background: rgba(154, 106, 16, 0.16); color: var(--warn); }
table.data-table { width: 100%; border-collapse: collapse; font-size: 13px; }
table.data-table th, table.data-table td { text-align: left; padding: 8px 10px; border-top: 1px solid var(--line); vertical-align: top; }
table.data-table th { font-size: 11px; text-transform: uppercase; letter-spacing: 0.08em; color: var(--ink-soft); border-top: 0; }
table.data-table tr:first-child td { border-top: 0; }
.row-link { text-decoration: none; color: var(--ink); font-weight: 600; }
.row-link:hover { color: var(--accent); }
.prompt-block pre {
  margin: 8px 0 0; padding: 12px; border-radius: 12px; background: rgba(16, 24, 40, 0.06);
  font-size: 12.5px; white-space: pre-wrap; word-break: break-word; line-height: 1.55;
}
.storyboard-shot { padding: 14px 16px; border: 1px solid var(--line); border-radius: var(--radius-lg); background: rgba(255,255,255,0.6); margin: 8px 0; }
.storyboard-shot h3 { margin: 0 0 6px; font-size: 14px; }
.copy-btn { appearance: none; border: 1px solid var(--line); background: rgba(255,255,255,0.7); border-radius: 8px; padding: 3px 10px; font-size: 11px; cursor: pointer; color: var(--ink); }
.footer-note { margin-top: 18px; font-size: 13px; color: var(--ink-soft); }
code { background: rgba(22,32,51,0.08); padding: 1px 6px; border-radius: 6px; }
[data-toast] {
  position: fixed; bottom: 24px; left: 50%; transform: translateX(-50%);
  padding: 12px 18px; border-radius: 999px; font-weight: 700; font-size: 13px;
  background: var(--ink); color: #fff; box-shadow: var(--shadow); z-index: 60;
}
[data-toast][data-kind="error"] { background: var(--err); }
[data-toast][data-kind="success"] { background: var(--ok); }
@media (max-width: 1100px) {
  .app-shell { grid-template-columns: 220px minmax(0, 1fr); }
  .task-drawer { position: static; height: auto; grid-column: 1 / -1; }
}
@media (max-width: 760px) {
  .app-shell { display: block; padding: 12px; }
  .side-nav { position: static; height: auto; margin-bottom: 12px; }
  .main-column { display: grid; gap: 12px; }
  .task-drawer { margin-top: 12px; }
  .grid-2, .grid-3 { grid-template-columns: 1fr; }
}
"""
