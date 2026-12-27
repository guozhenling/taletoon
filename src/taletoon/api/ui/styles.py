"""Design tokens and shared CSS for the workbench App Shell.

A single ``WORKBENCH_CSS`` string is injected into every page by
``render_app_shell``. It implements the *Workbench UI* design system, which
Creator Assistant and TaleToon share:

- a light, neutral workbench with one teal brand accent;
- fixed status colours (success / info / warning / danger);
- IBM Plex Sans with Noto Sans SC for Chinese text.

The legacy custom properties (``--accent``, ``--line``, ``--ink-soft`` ...)
are kept as aliases of the new tokens, and the legacy class names
(``.panel``, ``.btn.primary``, ``.status-chip`` ...) are restyled rather than
renamed. Page modules therefore pick up the new look without markup changes.
"""

FONT_LINKS = (
    '<link rel="preconnect" href="https://fonts.googleapis.com" />'
    '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />'
    '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500'
    '&family=IBM+Plex+Sans:wght@400;500;600&family=Noto+Sans+SC:wght@400;500;600&display=swap" />'
)

WORKBENCH_CSS = """
:root {
  /* Workbench UI tokens */
  --canvas: #f6f6f3; --surface: #ffffff; --surface-sunken: #efefeb;
  --border: #e3e3de; --border-strong: #c9c9c2; --control-border: #86868e;
  --ink: #17171a; --ink-muted: #4f4f57; --ink-subtle: #6a6a72;
  --brand: #0e6e66; --brand-hover: #0a5852; --brand-soft: #e3f2ef; --on-brand: #ffffff;
  --success: #17703a; --success-soft: #e6f4ea; --warning: #9a4a0b; --warning-soft: #fcf0e1;
  --danger: #b42323; --danger-soft: #fbeaea; --info: #2347b8; --info-soft: #e9eefb;
  --neutral-soft: #ecece8; --nav: #17171a; --nav-active: #2a2a2f; --on-nav: #f4f4f1; --on-nav-muted: #a5a5ad;
  --shadow-card: 0 1px 2px rgba(23,23,26,0.06);
  --shadow-overlay: 0 12px 32px rgba(23,23,26,0.16), 0 2px 6px rgba(23,23,26,0.08);
  --space-1: 4px; --space-2: 8px; --space-3: 12px; --space-4: 16px; --space-6: 24px; --space-8: 32px;
  --radius-sm: 6px; --radius-md: 10px; --radius-pill: 999px;
  --font-sans: "IBM Plex Sans", "Noto Sans SC", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif;
  --font-mono: "IBM Plex Mono", "SFMono-Regular", Menlo, Consolas, monospace;
  /* Legacy aliases used by page-local styles */
  --bg: var(--canvas); --surface-strong: var(--surface); --ink-soft: var(--ink-muted);
  --accent: var(--brand); --accent-2: var(--brand-hover); --accent-soft: var(--brand-soft);
  --line: var(--border); --ok: var(--success); --warn: var(--warning); --err: var(--danger);
  --radius-xl: var(--radius-md); --radius-lg: var(--radius-md); --shadow: var(--shadow-card);
}
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body {
  margin: 0; min-height: 100vh; background: var(--canvas); color: var(--ink);
  font: 400 14px/20px var(--font-sans); -webkit-font-smoothing: antialiased;
}
html[data-lang="en"]:not([data-i18n-ready]) body { visibility: hidden; }
a { color: var(--brand); }
a:hover { color: var(--brand-hover); }
:focus-visible { outline: 2px solid var(--brand); outline-offset: 2px; }
h1, h2, h3, h4 { color: var(--ink); }
code, pre, kbd { font-family: var(--font-mono); }
code { background: var(--surface-sunken); padding: 1px 6px; border-radius: 4px; font-size: 12px; }

/* ---------- App shell ---------- */
.app-shell { min-height: 100vh; display: flex; align-items: stretch; }
.side-nav {
  position: sticky; top: 0; height: 100vh; flex: 0 0 232px; width: 232px;
  display: flex; flex-direction: column; gap: var(--space-1);
  padding: var(--space-4) var(--space-3); overflow-y: auto;
  background: var(--nav); color: var(--on-nav);
}
.brand { display: flex; align-items: center; gap: var(--space-2); padding: var(--space-2) var(--space-3) var(--space-4); font: 600 15px/22px var(--font-sans); color: var(--on-nav); text-decoration: none; }
.brand:hover { color: var(--on-nav); }
.brand-mark { width: 24px; height: 24px; flex: none; border-radius: var(--radius-sm); background: var(--brand); }
.nav-group { display: grid; gap: 2px; }
.nav-group-label { padding: var(--space-4) var(--space-3) var(--space-1); font: 500 11px/16px var(--font-sans); letter-spacing: .06em; text-transform: uppercase; color: var(--on-nav-muted); }
.nav-link {
  display: flex; align-items: center; gap: var(--space-3); min-height: 36px; padding: 0 var(--space-3);
  border-radius: var(--radius-sm); color: var(--on-nav-muted); text-decoration: none; font: 500 14px/20px var(--font-sans);
}
.nav-link:hover { background: var(--nav-active); color: var(--on-nav); }
.nav-link[aria-current="page"] { background: var(--nav-active); color: var(--on-nav); box-shadow: inset 2px 0 0 var(--brand); }
.nav-footer { margin-top: auto; display: grid; gap: var(--space-2); padding: var(--space-4) var(--space-3) var(--space-2); }
.nav-footer .nav-group-label { padding: 0; }
.lang-switch { display: inline-flex; padding: 2px; gap: 2px; border-radius: var(--radius-sm); background: var(--nav-active); width: max-content; }
.lang-switch button { height: 28px; padding: 0 var(--space-3); border: 0; border-radius: 4px; background: transparent; color: var(--on-nav-muted); font: 500 13px/20px var(--font-sans); cursor: pointer; }
.lang-switch button[aria-pressed="true"] { background: var(--on-nav); color: var(--nav); }
.main-column { flex: 1 1 auto; min-width: 0; padding: var(--space-8); display: flex; flex-direction: column; gap: var(--space-6); }
.main-column > * { width: 100%; max-width: 1280px; margin-left: auto; margin-right: auto; }

/* ---------- Page header ---------- */
.top-context { display: flex; align-items: flex-end; justify-content: space-between; gap: var(--space-6); flex-wrap: wrap; }
.top-context .crumbs { margin: 0 0 var(--space-1); font-size: 12px; line-height: 16px; color: var(--ink-subtle); }
.top-context h1 { margin: 0; font: 600 28px/34px var(--font-sans); letter-spacing: -0.01em; }
.top-context p.subtitle { margin: var(--space-1) 0 0; max-width: 680px; color: var(--ink-muted); }
.top-actions { display: flex; gap: var(--space-2); flex: none; }
.task-trigger { position: relative; }
.task-trigger .dot { display: none; position: absolute; top: 6px; right: 6px; width: 8px; height: 8px; border-radius: var(--radius-pill); background: var(--info); }
body[data-active-task-status="running"] .task-trigger .dot,
body[data-active-task-status="accepted"] .task-trigger .dot,
body[data-active-task-status="submitting"] .task-trigger .dot { display: block; }
body[data-active-task-status="failed"] .task-trigger .dot { display: block; background: var(--danger); }

/* ---------- Cards / panels ---------- */
.panel, .card {
  background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius-md);
  box-shadow: var(--shadow-card); padding: var(--space-6); min-width: 0;
}
.panel h2 { margin: 0 0 var(--space-3); font: 600 15px/22px var(--font-sans); }
.panel h3 { margin: 0 0 var(--space-2); font: 600 14px/20px var(--font-sans); }
.panel > label { margin-top: var(--space-3); }
.panel > label.checkbox-row { margin-top: var(--space-2); }
.panel > .submit-row, .panel > .subpanel, .panel > .field-error { margin-top: var(--space-4); }
.metric-card { display: grid; gap: 2px; padding: var(--space-4) var(--space-6); }
.metric-card .metric-label { margin: 0; font: 500 12px/16px var(--font-sans); color: var(--ink-subtle); }
.metric-card .metric-value { margin: 0; font: 600 28px/34px var(--font-sans); color: var(--ink); font-variant-numeric: tabular-nums; }
.subpanel { padding: var(--space-4); border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--canvas); }
.eyebrow { margin: 0 0 var(--space-1); font: 500 12px/16px var(--font-sans); letter-spacing: .02em; color: var(--ink-subtle); }
.grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: var(--space-4); }
.grid-3 { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: var(--space-3); }
.muted { color: var(--ink-muted); font-size: 13px; line-height: 20px; }
.hint { color: var(--ink-subtle); font-size: 12px; line-height: 16px; }
.footer-note { margin-top: var(--space-4); font-size: 12px; color: var(--ink-subtle); }
.empty-state { padding: var(--space-8) var(--space-6); text-align: center; border: 1px dashed var(--border-strong); border-radius: var(--radius-md); background: var(--surface); color: var(--ink-subtle); }
.empty-state h2, .empty-state h3 { margin: 0 0 var(--space-1); font: 600 15px/22px var(--font-sans); color: var(--ink); }
.empty-state .submit-row { justify-content: center; margin-top: var(--space-3); }

/* ---------- Buttons ---------- */
.btn, .copy-btn {
  appearance: none; display: inline-flex; align-items: center; justify-content: center; gap: var(--space-2);
  min-height: 36px; padding: 0 var(--space-4); border: 1px solid var(--control-border); border-radius: var(--radius-sm);
  background: var(--surface); color: var(--ink); font: 500 14px/20px var(--font-sans); text-decoration: none;
  white-space: nowrap; cursor: pointer; transition: background-color .12s ease, border-color .12s ease;
}
.btn:hover, .copy-btn:hover { background: var(--surface-sunken); color: var(--ink); }
.btn.primary { background: var(--brand); border-color: var(--brand); color: var(--on-brand); }
.btn.primary:hover { background: var(--brand-hover); border-color: var(--brand-hover); color: var(--on-brand); }
.btn.ghost { background: transparent; border-color: transparent; color: var(--ink-muted); }
.btn.ghost:hover { background: var(--surface-sunken); color: var(--ink); }
.btn.danger, .btn.sl-danger { color: var(--danger); border-color: var(--danger); background: var(--surface); }
.btn.danger:hover, .btn.sl-danger:hover { background: var(--danger-soft); }
.btn.sm, .copy-btn { min-height: 28px; padding: 0 var(--space-3); font-size: 13px; }
button:disabled, .btn[aria-disabled="true"] { opacity: .45; cursor: not-allowed; }
.submit-row { display: flex; align-items: center; gap: var(--space-3); flex-wrap: wrap; }

/* ---------- Status ---------- */
.status-chip, .status-badge {
  display: inline-flex; align-items: center; gap: 6px; height: 22px; padding: 0 var(--space-2);
  border-radius: var(--radius-sm); background: var(--neutral-soft); color: var(--ink-muted);
  font: 500 12px/16px var(--font-sans); letter-spacing: .02em; white-space: nowrap;
}
.status-chip::before, .status-badge::before { content: ""; width: 6px; height: 6px; border-radius: var(--radius-pill); background: currentColor; }
.status-chip.running, .status-badge.is-running { background: var(--info-soft); color: var(--info); }
.status-chip.succeeded, .status-badge.is-succeeded { background: var(--success-soft); color: var(--success); }
.status-chip.failed, .status-badge.is-failed { background: var(--danger-soft); color: var(--danger); }
.status-chip.stale, .status-badge.is-stale, .status-chip.paused, .status-badge.is-paused { background: var(--warning-soft); color: var(--warning); }
.chip { display: inline-flex; align-items: center; gap: 4px; height: 24px; padding: 0 var(--space-2); border-radius: var(--radius-sm); background: var(--brand-soft); color: var(--brand); font: 500 12px/16px var(--font-sans); }
.chip button { margin-left: 2px; border: 0; background: transparent; cursor: pointer; color: inherit; }
.status-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: var(--space-4); }
.status-item { display: grid; gap: 2px; }
.status-item .k { font: 500 12px/16px var(--font-sans); color: var(--ink-subtle); }
.status-item .v { font-size: 14px; font-weight: 500; word-break: break-word; }

/* ---------- Tabs ---------- */
.tabs { display: inline-flex; flex-wrap: wrap; gap: 2px; padding: 2px; margin-bottom: var(--space-4); border-radius: var(--radius-sm); background: var(--surface-sunken); }
.tab { appearance: none; height: 32px; padding: 0 var(--space-3); border: 0; border-radius: 4px; background: transparent; color: var(--ink-muted); font: 500 13px/20px var(--font-sans); cursor: pointer; }
.tab[aria-selected="true"] { background: var(--surface); color: var(--ink); box-shadow: var(--shadow-card); }

/* ---------- Forms ---------- */
form.task-form, form.inline, .stacked-form { display: grid; gap: var(--space-3); }
label { display: grid; gap: 6px; font: 500 12px/16px var(--font-sans); letter-spacing: .02em; color: var(--ink-muted); }
input, select, textarea {
  width: 100%; min-height: 36px; padding: 0 var(--space-3); border: 1px solid var(--control-border); border-radius: var(--radius-sm);
  background: var(--surface); color: var(--ink); font: 400 14px/20px var(--font-sans); letter-spacing: 0;
}
textarea { min-height: 88px; padding: var(--space-2) var(--space-3); resize: vertical; }
input::placeholder, textarea::placeholder { color: var(--ink-subtle); }
input:focus, select:focus, textarea:focus { outline: 2px solid var(--brand); outline-offset: 0; border-color: var(--brand); }
input:disabled, select:disabled { background: var(--surface-sunken); color: var(--ink-subtle); }
input[type="file"] { padding: 6px; }
input[type="checkbox"], input[type="radio"] { width: 16px; min-height: 16px; height: 16px; padding: 0; accent-color: var(--brand); }
.form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: var(--space-3) var(--space-4); align-items: start; }
.field-stack { display: flex; flex-direction: column; gap: var(--space-2); }
.field-error { color: var(--danger); font-size: 12px; line-height: 16px; min-height: 1px; }
.advanced-field { color: var(--ink-subtle); font-size: 12px; }
.checkbox-row { display: flex; gap: var(--space-2); align-items: flex-start; }
.checkbox-row input[type="checkbox"] { margin-top: 2px; cursor: pointer; }
.checkbox-row span { font: 400 14px/20px var(--font-sans); color: var(--ink); letter-spacing: 0; }
.choice-row { display: flex; flex-wrap: wrap; gap: var(--space-2); }
.choice-chip { display: inline-flex; align-items: center; gap: 6px; padding: 6px 10px; border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--surface); cursor: pointer; font: 400 13px/20px var(--font-sans); color: var(--ink); }
.picker { position: relative; display: grid; gap: var(--space-2); }
.picker-trigger { text-align: left; width: 100%; min-height: 36px; padding: 0 var(--space-3); border: 1px solid var(--control-border); border-radius: var(--radius-sm); background: var(--surface); color: var(--ink); cursor: pointer; font: inherit; }
.picker-panel { padding: var(--space-2); border: 1px solid var(--border); border-radius: var(--radius-md); background: var(--surface); box-shadow: var(--shadow-overlay); z-index: 5; }
.picker-search { width: 100%; margin-bottom: var(--space-2); }
.picker-option { display: grid; gap: 2px; width: 100%; padding: var(--space-2); text-align: left; border: 1px solid transparent; background: transparent; border-radius: var(--radius-sm); cursor: pointer; font: inherit; color: var(--ink); }
.picker-option:hover { background: var(--canvas); border-color: var(--border); }
.picker-option span { color: var(--ink-subtle); font-size: 12px; }
.picker-selected { display: flex; flex-wrap: wrap; gap: 6px; }
dialog { border: 1px solid var(--border); border-radius: var(--radius-md); box-shadow: var(--shadow-overlay); padding: var(--space-6); color: var(--ink); }
dialog::backdrop { background: rgba(23,23,26,.32); }
details > summary { cursor: pointer; font-weight: 500; color: var(--ink); }

/* ---------- Tables ---------- */
.table-wrap { overflow-x: auto; }
table.data-table { width: 100%; border-collapse: collapse; font-size: 14px; line-height: 20px; }
table.data-table th {
  text-align: left; white-space: nowrap; padding: var(--space-2) var(--space-3); background: var(--surface-sunken);
  font: 500 12px/16px var(--font-sans); letter-spacing: .02em; color: var(--ink-subtle); border-bottom: 1px solid var(--border);
}
table.data-table td { padding: var(--space-3); border-bottom: 1px solid var(--border); color: var(--ink-muted); vertical-align: top; }
table.data-table tbody tr:hover td { background: var(--canvas); }
table.data-table tbody tr:last-child td { border-bottom: 0; }
table.data-table tbody tr[aria-selected="true"] td { background: var(--brand-soft); }
.row-link { color: var(--ink); font-weight: 500; text-decoration: none; }
.row-link:hover { color: var(--brand); }
.num { text-align: right; font-variant-numeric: tabular-nums; }

/* ---------- Logs, results, prompts ---------- */
.event-log { max-height: 320px; overflow-y: auto; border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--surface-sunken); font: 12px/18px var(--font-mono); color: var(--ink-muted); }
.event-row { display: grid; grid-template-columns: 96px minmax(120px, 180px) 72px 1fr; gap: var(--space-3); padding: 6px var(--space-3); border-top: 1px solid var(--border); align-items: baseline; }
.event-row:first-child { border-top: 0; }
.event-row .lvl { font-size: 11px; text-transform: uppercase; letter-spacing: .06em; font-weight: 500; }
.lvl-info { color: var(--info); } .lvl-success { color: var(--success); } .lvl-warning { color: var(--warning); } .lvl-error { color: var(--danger); }
.event-log .empty { padding: var(--space-4); color: var(--ink-subtle); font-family: var(--font-sans); }
.result-box { padding: var(--space-4); border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--canvas); }
.result-box .artifact-path, .artifact-path { word-break: break-all; font: 12px/18px var(--font-mono); color: var(--ink-muted); }
details.diag { margin-top: var(--space-3); }
details.diag summary { font-size: 12px; color: var(--ink-muted); }
details.diag pre, .prompt-block pre {
  margin: var(--space-2) 0 0; padding: var(--space-3); border-radius: var(--radius-sm); background: var(--surface-sunken);
  color: var(--ink-muted); font: 12px/18px var(--font-mono); white-space: pre-wrap; word-break: break-word;
}
.storyboard-shot { padding: var(--space-4); border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--surface); margin: var(--space-2) 0; }
.storyboard-shot h3 { margin: 0 0 6px; font-size: 14px; }

/* ---------- Task drawer (overlay) ---------- */
.task-drawer {
  position: fixed; top: var(--space-4); right: var(--space-4); z-index: 40; width: 400px; max-width: calc(100vw - 32px);
  max-height: calc(100vh - 32px); overflow-y: auto; display: none; flex-direction: column;
  background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius-md); box-shadow: var(--shadow-overlay);
}
.task-drawer.is-open { display: flex; }
.task-drawer-head { display: flex; align-items: center; justify-content: space-between; padding: var(--space-4) var(--space-4) var(--space-3) var(--space-6); border-bottom: 1px solid var(--border); }
.task-drawer-head h2 { margin: 0; font: 600 15px/22px var(--font-sans); }
.task-drawer-body { display: grid; gap: var(--space-3); padding: var(--space-4) var(--space-6) var(--space-6); }
.task-drawer-body .task-name { margin: 0; font-weight: 500; color: var(--ink); }
.task-drawer-body .task-meta { margin: 0; font-size: 12px; line-height: 16px; color: var(--ink-subtle); }
.task-drawer-body .row { display: flex; align-items: center; justify-content: space-between; gap: var(--space-3); }

/* ---------- Toast ---------- */
[data-toast] {
  position: fixed; bottom: var(--space-6); left: 50%; transform: translateX(-50%); z-index: 60;
  padding: 10px var(--space-4); border-radius: var(--radius-sm); background: var(--ink); color: var(--on-nav);
  font: 500 13px/20px var(--font-sans); box-shadow: var(--shadow-overlay);
  max-width: min(720px, calc(100vw - 32px)); overflow-wrap: anywhere;
}
[data-toast][data-kind="error"] { background: var(--danger); color: #fff; }
[data-toast][data-kind="success"] { background: var(--success); color: #fff; }
[hidden] { display: none !important; }

/* ---------- Responsive ---------- */
@media (max-width: 900px) {
  .app-shell { flex-direction: column; }
  .side-nav { position: static; height: auto; width: auto; flex: none; }
  .nav-group { grid-template-columns: repeat(auto-fill, minmax(160px, 1fr)); }
  .nav-footer { margin-top: var(--space-2); }
  .main-column { padding: var(--space-4); }
  .grid-2, .grid-3 { grid-template-columns: 1fr; }
}
@media (prefers-reduced-motion: reduce) { * { transition: none !important; } }
"""
