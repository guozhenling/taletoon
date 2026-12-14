"""Task center page: ``/tasks/view``.

What needs you comes first, then what is running, then history. Every row
carries its plain-language cause and the one action that resumes it, so most
problems are handled from this page without opening anything. Productions
open their production page; the data comes from ``/workbench/task-summaries``
(the same view model the production page uses), refreshed every 5 seconds.
"""

from taletoon.api.ui.layout import render_app_shell

_BODY = """
<section class="pv" data-task-center data-i18n-skip>
  <header class="pv-head">
    <div><p class="meta" data-tc-desc></p></div>
    <div class="tabs" role="group" data-tc-filters style="margin:0"></div>
  </header>
  <div class="pv-error" data-tc-error hidden></div>
  <section data-tc-group="decisions" style="display:flex;flex-direction:column;gap:12px"></section>
  <section data-tc-group="attention" style="display:flex;flex-direction:column;gap:12px"></section>
  <section data-tc-group="running" style="display:flex;flex-direction:column;gap:12px"></section>
  <section class="pv-card" data-tc-group="history"></section>
</section>
"""

_JS = r"""
(function(){
  var P = window.PV, L = P.L, esc = P.esc;
  var root = document.querySelector('[data-task-center]');
  var $ = function(sel){ return root.querySelector(sel); };
  var filter = new URLSearchParams(location.search).get('filter') || 'all';
  var focus = new URLSearchParams(location.search).get('task') || '';
  var data = null, timer = null, lastText = '';
  $('[data-tc-desc]').textContent = L('需要你处理的排在最前。每个任务都写明原因和下一步。', 'What needs you comes first. Every task says what happened and what to do next.');

  function filters() {
    var c = (data && data.counts) || {};
    var items = [['all', '全部', 'All'], ['decisions', '等你决定 · ' + (c.decisions || 0), 'Your decision · ' + (c.decisions || 0)],
      ['attention', '需处理 · ' + (c.attention || 0), 'Needs you · ' + (c.attention || 0)],
      ['running', '进行中 · ' + (c.running || 0), 'Running · ' + (c.running || 0)], ['history', '历史', 'History']];
    $('[data-tc-filters]').innerHTML = items.map(function(i){ return '<button type="button" class="tab" aria-pressed="' + (filter === i[0]) + '" aria-selected="' + (filter === i[0]) + '" data-filter="' + i[0] + '">' + esc(L(i[1], i[2])) + '</button>'; }).join('');
  }

  function when(row) { return P.ago(row.times.updated_at || row.times.submitted_at); }
  function title(row) { return L(row.title, row.title_en); }

  function card(row) {
    var issue = row.issue, attention = row.state === 'attention';
    var action = '';
    if (row.decision) action = '<a class="btn primary" href="' + esc(row.url) + '">' + esc(L('去' + row.decision.label, row.decision.label_en)) + '</a>';
    else if (row.actions.continue) action = '<button type="button" class="btn primary" data-continue="' + esc(row.task_id) + '">' + esc(P.actionLabel(issue)) + '</button>';
    else if (row.actions.retry && row.retry_url) action = '<button type="button" class="btn primary" data-retry="' + esc(row.retry_url) + '">' + esc(P.actionLabel(issue)) + '</button>';
    var steps = issue ? P.issueSteps(issue) : [];
    var where = row.stages && row.stages.length ? P.mini(row.stages) + '<small>' + esc(row.progress != null ? row.progress + '%' : '') + '</small>' : '';
    return '<article class="pv-card" data-tc-row="' + esc(row.task_id) + '"' + (attention ? ' style="border-color:#f0d6b4"' : '') + (row.task_id === focus ? ' data-focus' : '') + '>' +
      '<div style="padding:16px 24px;display:flex;flex-wrap:wrap;gap:16px 24px;align-items:center">' +
        '<div style="flex:1 1 360px;min-width:0;display:flex;flex-direction:column;gap:4px">' +
          '<span style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">' + P.badge(row.state) + '<small style="color:var(--ink-subtle)">' + esc(L(row.kind_label, row.kind_label_en)) + ' · ' + esc(when(row)) + '</small></span>' +
          '<h3 style="margin:0;font:600 16px/24px var(--font-sans)">' + esc(title(row)) + '</h3>' +
          '<p style="margin:0;color:var(--ink)">' + esc(issue ? P.issueTitle(issue) + (issue.explanation ? L('：', ': ') : '') : L(row.headline, row.headline_en)) + (issue ? '<span style="color:var(--ink-muted)">' + esc(L(issue.explanation, issue.explanation_en)) + '</span>' : '') + '</p>' +
          (steps.length ? '<p style="margin:0;font-size:13px;line-height:20px;color:var(--ink-muted)">' + esc(L('怎么处理：', 'What to do: ') + steps.join(' ')) + '</p>' : '') +
        '</div>' +
        (where ? '<div style="flex:0 1 220px;display:flex;flex-direction:column;gap:6px">' + where + '</div>' : '') +
        '<div style="display:flex;gap:8px;flex-wrap:wrap">' + action + (row.decision ? '' : '<a class="btn' + (action ? ' ghost' : '') + '" href="' + esc(row.url) + '">' + esc(L('打开', 'Open')) + '</a>') + '</div>' +
      '</div></article>';
  }

  function historyTable(rows) {
    var badgeState = function(r){ return r.state === 'superseded' ? 'superseded' : r.state; };
    var note = function(r){
      if (r.state === 'superseded') return L('之后已重新运行', 'Ran again later') + (r.issue ? ' · ' + P.issueTitle(r.issue) : '');
      if (r.state === 'cancelled') return L('已取消', 'Cancelled');
      return L(r.headline, r.headline_en) || '';
    };
    return '<header><h2>' + esc(L('历史任务', 'History')) + '</h2><p>' + esc(L('最近 ' + rows.length + ' 个', 'Last ' + rows.length)) + '</p></header>' +
      (rows.length ? '<div class="table-wrap"><table class="data-table"><thead><tr><th>' + esc(L('任务', 'Task')) + '</th><th>' + esc(L('结果', 'Result')) + '</th><th>' + esc(L('开始', 'Started')) + '</th><th class="num">' + esc(L('用时', 'Took')) + '</th><th></th></tr></thead><tbody>' +
        rows.map(function(r){ return '<tr' + (r.task_id === focus ? ' aria-selected="true"' : '') + '><td><a class="row-link" href="' + esc(r.url) + '">' + esc(title(r)) + '</a><br><small style="color:var(--ink-subtle)">' + esc(L(r.kind_label, r.kind_label_en)) + '</small></td><td>' + P.badge(badgeState(r)) + '<br><small>' + esc(note(r)) + '</small></td><td>' + esc(P.ago(r.times.submitted_at)) + '</td><td class="num">' + esc(P.duration(r.times.elapsed_seconds)) + '</td><td class="num"><a href="' + esc(r.url) + '">' + esc(L('打开', 'Open')) + '</a></td></tr>'; }).join('') +
        '</tbody></table></div>' : '<p class="pv-empty">' + esc(L('还没有历史任务。', 'No finished tasks yet.')) + '</p>');
  }

  function group(name, label, rows, color) {
    var host = $('[data-tc-group="' + name + '"]');
    host.hidden = !(filter === 'all' || filter === name) || (name === 'decisions' && filter === 'all' && !rows.length);
    if (host.hidden) return;
    if (name === 'history') { host.innerHTML = historyTable(rows); return; }
    host.innerHTML = '<h2 style="margin:0;font:600 15px/22px var(--font-sans);color:' + color + '">' + esc(label) + ' · ' + rows.length + '</h2>' +
      (rows.length ? rows.map(card).join('') : '<p class="pv-empty" style="padding:0">' + esc(name === 'decisions' ? L('没有等你决定的事。', 'Nothing is waiting for your decision.') : name === 'attention' ? L('没有需要你处理的任务。', 'Nothing needs you.') : L('没有正在运行的任务。', 'Nothing is running.')) + '</p>');
  }

  function render() {
    filters();
    group('decisions', L('等你决定', 'Waiting for your decision'), data.decisions || [], 'var(--brand)');
    group('attention', L('需要你处理', 'Needs you'), data.attention, 'var(--warning)');
    group('running', L('进行中', 'Running'), data.running, 'var(--info)');
    group('history', '', data.history, '');
  }
  function load() {
    fetch('/workbench/task-summaries').then(function(r){ if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
      .then(function(d){
        // Re-render only on change: replacing the cards mid-click would swallow the click.
        var text = JSON.stringify(d); if (text === lastText) return; lastText = text;
        data = d; $('[data-tc-error]').hidden = true; render();
      })
      .catch(function(e){ var box = $('[data-tc-error]'); box.hidden = false; box.textContent = L('读取任务失败：', 'Could not load tasks: ') + e.message; })
      .finally(function(){ clearTimeout(timer); timer = setTimeout(load, 5000); });
  }
  root.addEventListener('click', function(e){
    var f = e.target.closest('[data-filter]');
    if (f) { filter = f.dataset.filter; window.history.replaceState(null, '', filter === 'all' ? location.pathname : '?filter=' + filter); if (data) render(); return; }
    var c = e.target.closest('[data-continue]'), r = e.target.closest('[data-retry]');
    if (!c && !r) return;
    var button = c || r; button.disabled = true;
    var url = c ? '/picturebooks/productions/' + encodeURIComponent(c.dataset.continue) + '/continue' : r.dataset.retry;
    P.post(url).then(load).catch(function(err){ var box = $('[data-tc-error]'); box.hidden = false; box.textContent = err.message; button.disabled = false; });
  });
  load();
})();
"""


def render_task_center_page(payload: dict) -> str:
    return render_app_shell(
        active="tasks",
        title="任务中心",
        subtitle="",
        body_html=_BODY,
        payload=payload,
        task_drawer=False,
        extra_js=_JS,
    )
