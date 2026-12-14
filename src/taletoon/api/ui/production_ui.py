"""Shared rendering for the production view payload.

The production page, the task center and the series page all show the same
things: a state badge, the seven-stage strip, the one issue with its fix and
button, a compact progress bar. They render ``build_production_view`` /
``summarize_task`` payloads with these helpers, so a status is drawn the same
way everywhere and none of them derives status on its own.

``window.PV.L(zh, en)`` picks the text for the interface language; the
server sends both.
"""

PRODUCTION_CSS = r"""
/* ---------- Production view ---------- */
.pv { display: flex; flex-direction: column; gap: var(--space-6); max-width: 1280px; }
.pv-head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-end; gap: var(--space-4); }
.pv-head h1 { margin: 2px 0 0; font: 600 28px/36px var(--font-sans); color: var(--ink); }
.pv-head .crumbs { margin: 0; font-size: 12px; line-height: 16px; color: var(--ink-subtle); }
.pv-head .meta { margin: 4px 0 0; color: var(--ink-muted); }
.pv-head .actions { display: flex; gap: var(--space-2); flex-wrap: wrap; }
.pv-card { background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius-md); box-shadow: var(--shadow-card); overflow: hidden; }
.pv-card > header { display: flex; justify-content: space-between; align-items: center; gap: var(--space-3); padding: var(--space-4) var(--space-6); border-bottom: 1px solid var(--border); }
.pv-card > header h2 { margin: 0; font: 600 15px/22px var(--font-sans); }
.pv-card > header p { margin: 2px 0 0; font-size: 12px; line-height: 16px; color: var(--ink-subtle); }
.pv-hero-top { display: flex; flex-wrap: wrap; gap: var(--space-4) var(--space-8); align-items: center; justify-content: space-between; padding: var(--space-6); border-bottom: 1px solid var(--border); }
.pv-hero[data-state="attention"] .pv-hero-top, .pv-hero[data-state="paused"] .pv-hero-top { background: var(--warning-soft); }
.pv-hero[data-state="running"] .pv-hero-top { background: var(--info-soft); }
.pv-hero[data-state="done"] .pv-hero-top { background: var(--success-soft); }
.pv-hero-main { display: flex; gap: var(--space-4); align-items: center; min-width: 0; }
.pv-hero-icon { flex: none; width: 44px; height: 44px; border-radius: 50%; display: flex; align-items: center; justify-content: center; background: var(--ink-subtle); color: #fff; }
.pv-hero[data-state="attention"] .pv-hero-icon, .pv-hero[data-state="paused"] .pv-hero-icon { background: var(--warning); }
.pv-hero[data-state="running"] .pv-hero-icon { background: var(--info); }
.pv-hero[data-state="done"] .pv-hero-icon { background: var(--success); }
.pv-hero h2 { margin: 6px 0 0; font: 600 22px/30px var(--font-sans); color: var(--ink); }
.pv-hero-sub { margin: 2px 0 0; color: var(--ink-muted); }
.pv-hero-progress { display: flex; flex-direction: column; align-items: flex-end; gap: 6px; min-width: 200px; }
.pv-hero-progress strong { font: 600 28px/34px var(--font-sans); font-variant-numeric: tabular-nums; }
.pv-hero-progress span { font-size: 12px; line-height: 16px; color: var(--ink-subtle); }
.pv-bar { width: 220px; height: 6px; border-radius: 3px; background: var(--surface-sunken); overflow: hidden; }
.pv-bar > span { display: block; height: 100%; background: var(--brand); border-radius: 3px; transition: width .4s; }
.pv-steps { list-style: none; margin: 0; padding: var(--space-4) var(--space-6) var(--space-6); display: grid; grid-template-columns: repeat(auto-fit, minmax(112px, 1fr)); gap: var(--space-2); }
.pv-step { display: flex; flex-direction: column; gap: 6px; min-width: 0; padding: var(--space-3); border-radius: var(--radius-sm); border: 1px solid var(--border); background: var(--surface); }
.pv-step[data-status="active"] { border-color: #c9d3f2; background: var(--info-soft); }
.pv-step[data-status="attention"] { border-color: #f0d6b4; background: var(--warning-soft); }
.pv-step-top { display: flex; align-items: center; gap: var(--space-2); }
.pv-dot { flex: none; width: 20px; height: 20px; border-radius: 50%; display: flex; align-items: center; justify-content: center; font: 600 12px/12px var(--font-sans); color: #fff; background: var(--control-border); }
.pv-step[data-status="done"] .pv-dot { background: var(--success); }
.pv-step[data-status="active"] .pv-dot { background: var(--info); }
.pv-step[data-status="attention"] .pv-dot { background: var(--warning); }
.pv-step-label { font: 500 13px/18px var(--font-sans); color: var(--ink); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.pv-step-count { font-size: 12px; line-height: 16px; color: var(--ink-subtle); font-variant-numeric: tabular-nums; }
.pv-issue { border-color: #f0d6b4; }
.pv-issue-body { padding: var(--space-6); display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: var(--space-6); }
.pv-issue-body > div { display: flex; flex-direction: column; gap: var(--space-3); }
.pv-k { margin: 0; font: 500 12px/16px var(--font-sans); letter-spacing: .02em; color: var(--ink-subtle); text-transform: uppercase; }
.pv-issue h2 { margin: 0; font: 600 18px/26px var(--font-sans); color: var(--ink); }
.pv-issue p { margin: 0; color: var(--ink-muted); }
.pv-issue ol { margin: 0; padding-left: 20px; display: flex; flex-direction: column; gap: 6px; color: var(--ink); }
.pv-keep { font-size: 13px; line-height: 20px; color: var(--success) !important; }
.pv-issue-actions { display: flex; flex-wrap: wrap; gap: var(--space-2); margin-top: 4px; }
.pv-script { display: flex; flex-direction: column; gap: var(--space-3); }
.pv-script-estimate { color: var(--ink) !important; }
.pv-script-check { display: flex; flex-direction: column; gap: 4px; }
.pv-script-lines { max-height: 360px; overflow: auto; padding: var(--space-3); border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--surface); }
.pv-script-lines h3 { margin: var(--space-2) 0; font: 600 13px/20px var(--font-sans); color: var(--ink-muted); }
.pv-script-lines ol { gap: 4px; }
.pv-tech { margin: 0; padding: var(--space-4) var(--space-6); border-top: 1px solid var(--border); background: var(--surface-sunken); display: grid; grid-template-columns: auto 1fr; gap: 6px var(--space-4); font: 12px/18px var(--font-mono); color: var(--ink-muted); word-break: break-word; }
.pv-tech dd { margin: 0; }
.pv-grid { display: flex; flex-wrap: wrap; gap: var(--space-6); align-items: flex-start; }
.pv-grid > .pv-main { flex: 3 1 560px; min-width: 0; }
.pv-grid > aside { flex: 2 1 340px; min-width: 0; display: flex; flex-direction: column; gap: var(--space-6); }
.pv-pages { padding: var(--space-6); display: grid; grid-template-columns: repeat(auto-fill, minmax(140px, 1fr)); gap: var(--space-3); }
.pv-page { margin: 0; display: flex; flex-direction: column; gap: 6px; }
.pv-page-img { aspect-ratio: 16 / 9; border-radius: var(--radius-sm); border: 1px solid var(--border); background: var(--surface-sunken); display: flex; align-items: center; justify-content: center; overflow: hidden; font-size: 12px; color: var(--ink-subtle); }
.pv-page-img img { width: 100%; height: 100%; object-fit: cover; }
.pv-page[data-status="active"] .pv-page-img { border-color: #c9d3f2; background: var(--info-soft); color: var(--info); }
.pv-page[data-status="attention"] .pv-page-img { border-color: #f0d6b4; background: var(--warning-soft); color: var(--warning); }
.pv-page figcaption { display: flex; justify-content: space-between; gap: var(--space-2); font-size: 12px; line-height: 16px; color: var(--ink-muted); }
.pv-list { list-style: none; margin: 0; padding: 0; }
.pv-list > li { display: flex; gap: var(--space-3); align-items: center; justify-content: space-between; padding: 14px var(--space-6); border-bottom: 1px solid var(--border); }
.pv-list > li:last-child { border-bottom: 0; }
.pv-list strong { display: block; font-weight: 500; color: var(--ink); }
.pv-list small { display: block; font-size: 12px; line-height: 16px; color: var(--ink-subtle); }
.pv-feed { list-style: none; margin: 0; padding: var(--space-2) var(--space-6) var(--space-4); }
.pv-feed li { display: grid; grid-template-columns: 52px 1fr; gap: var(--space-3); padding: var(--space-2) 0; border-bottom: 1px solid var(--surface-sunken); font-size: 13px; line-height: 20px; color: var(--ink-muted); }
.pv-feed li:last-child { border-bottom: 0; }
.pv-feed time { color: var(--ink-subtle); font-variant-numeric: tabular-nums; }
.pv-feed li[data-kind="failed"] span { color: var(--warning); }
.pv-feed li[data-kind="done"] span { color: var(--ink); }
.pv-setup { margin: 0; padding: var(--space-4) var(--space-6); display: grid; grid-template-columns: auto 1fr; gap: 10px var(--space-4); font-size: 14px; }
.pv-setup dt { color: var(--ink-subtle); }
.pv-setup dd { margin: 0; word-break: break-word; }
.pv-adjust { padding: var(--space-4) var(--space-6); border-top: 1px solid var(--border); }
.pv-adjust .form-grid { margin-top: var(--space-3); }
.pv-mini { display: flex; gap: 3px; }
.pv-mini span { flex: 1; height: 6px; border-radius: 3px; background: var(--border); }
.pv-mini span[data-status="done"] { background: var(--success); }
.pv-mini span[data-status="active"] { background: var(--info); }
.pv-mini span[data-status="attention"] { background: var(--warning); }
.pv-badge { display: inline-flex; align-items: center; gap: 6px; height: 22px; padding: 0 var(--space-2); border-radius: var(--radius-sm); background: var(--neutral-soft); color: var(--ink-muted); font: 500 12px/16px var(--font-sans); white-space: nowrap; }
.pv-badge::before { content: ""; width: 6px; height: 6px; border-radius: 50%; background: currentColor; }
.pv-badge[data-state="running"] { background: var(--info-soft); color: var(--info); }
.pv-badge[data-state="attention"], .pv-badge[data-state="paused"] { background: var(--warning-soft); color: var(--warning); }
.pv-badge[data-state="done"] { background: var(--success-soft); color: var(--success); }
.pv-badge[data-state="failed"] { background: var(--danger-soft); color: var(--danger); }
.pv-empty { padding: var(--space-6); color: var(--ink-subtle); }
.pv-error { padding: var(--space-4) var(--space-6); border-radius: var(--radius-md); background: var(--danger-soft); color: var(--danger); }
"""

PRODUCTION_UI_JS = r"""
(function(){
  var en = (window.UI_LANG || document.documentElement.dataset.lang) === 'en';
  function L(zh, enText) { return en && enText ? enText : (zh || enText || ''); }
  function esc(v) { return String(v == null ? '' : v).replace(/[&<>"']/g, function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]; }); }
  var STATE = {
    running: ['制作中', 'In progress'], attention: ['需要你处理', 'Needs you'], paused: ['已暂停', 'Paused'],
    done: ['已完成', 'Done'], cancelled: ['已取消', 'Cancelled'], superseded: ['已被新任务取代', 'Superseded']
  };
  function badge(state) { var s = STATE[state] || [state, state]; return '<span class="pv-badge" data-state="' + esc(state) + '" data-i18n-skip>' + esc(L(s[0], s[1])) + '</span>'; }
  function duration(seconds) {
    seconds = Math.max(0, Math.round(seconds || 0));
    var h = Math.floor(seconds / 3600), m = Math.floor(seconds % 3600 / 60), s = seconds % 60;
    if (h) return en ? h + ' h ' + m + ' min' : h + ' 小时 ' + m + ' 分';
    if (m) return en ? m + ' min' : m + ' 分钟';
    return en ? s + ' s' : s + ' 秒';
  }
  function clock(iso) {
    var d = window.parseServerTime ? window.parseServerTime(iso) : new Date(iso);
    if (!d || isNaN(d)) return '';
    return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
  }
  function ago(iso) {
    var text = iso && window.formatRelativeTime ? window.formatRelativeTime(iso) : '';
    return en && window.T ? window.T(text) : text;  // the shared formatter speaks Chinese
  }
  function stepCount(stage) {
    if (stage.status === 'done') return stage.total > 1 ? stage.total + '/' + stage.total : L('完成', 'Done');
    if (stage.status === 'attention') return L('需要处理', 'Needs you');
    if (stage.status === 'active') return stage.done + '/' + stage.total + ' · ' + L('进行中', 'in progress');
    return (stage.total > 1 ? stage.done + '/' + stage.total + ' · ' : '') + L('等待', 'Waiting');
  }
  function steps(stages) {
    return (stages || []).map(function(stage, index){
      var mark = stage.status === 'done' ? '✓' : stage.status === 'attention' ? '!' : stage.status === 'active' ? '•' : String(index + 1);
      return '<li class="pv-step" data-status="' + esc(stage.status) + '"><span class="pv-step-top"><span class="pv-dot" aria-hidden="true">' + mark +
        '</span><span class="pv-step-label">' + esc(L(stage.label, stage.label_en)) + '</span></span><span class="pv-step-count">' + esc(stepCount(stage)) + '</span></li>';
    }).join('');
  }
  function mini(stages) { return '<div class="pv-mini" aria-hidden="true">' + (stages || []).map(function(s){ return '<span data-status="' + esc(s.status) + '"></span>'; }).join('') + '</div>'; }
  function issueTitle(issue) { return issue ? L(issue.title, issue.title_en) : ''; }
  function issueSteps(issue) { var list = en && (issue.steps_en || []).length ? issue.steps_en : issue.steps || []; return list; }
  function actionLabel(issue) { return issue ? L(issue.action_label, issue.action_label_en) : L('从中断处继续', 'Continue from here'); }
  function post(url) {
    return fetch(url, { method: 'POST' }).then(function(r){
      return r.json().catch(function(){ return {}; }).then(function(body){
        if (!r.ok) { var d = body && body.detail; throw new Error(typeof d === 'string' ? d : (d && d.message) || ('HTTP ' + r.status)); }
        return body;
      });
    });
  }
  window.PV = { L: L, esc: esc, badge: badge, duration: duration, clock: clock, ago: ago, steps: steps, mini: mini,
    issueTitle: issueTitle, issueSteps: issueSteps, actionLabel: actionLabel, post: post, en: en };
})();
"""

__all__ = ["PRODUCTION_CSS", "PRODUCTION_UI_JS"]
