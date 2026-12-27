"""Production page: ``/picturebooks/productions/{task_id}/view``.

One page per production, built from ``GET /picturebooks/productions/{id}``
and nothing else. Top to bottom it answers: what is happening (status block
and the seven stages), what do I do (the single issue, its fix and one
button), what has been made (pages), and where are the files (deliverables).
Raw errors and node keys stay folded under "technical details".

Polling: every 3 s while running, every 20 s otherwise (another tab or the
task center may change it).
"""

from html import escape

from taletoon.api.ui.layout import render_app_shell

_BODY = """
<section class="pv" data-production-page data-task-id="__TASK_ID__">
  <header class="pv-head" data-i18n-skip>
    <div>
      <p class="crumbs"><a href="/picturebooks/fairy-tale-comic/view" data-pv-crumb></a> / <span data-pv-crumb-title></span></p>
      <h1 data-pv-title>…</h1>
      <p class="meta" data-pv-meta></p>
    </div>
    <div class="actions">
      <button type="button" class="btn" data-pv-pause hidden></button>
      <button type="button" class="btn ghost" data-pv-cancel hidden></button>
      <a class="btn" data-pv-again hidden></a>
    </div>
  </header>
  <div class="pv-error" data-pv-load-error hidden></div>

  <section class="pv-card pv-hero" data-pv-hero aria-live="polite" data-i18n-skip>
    <div class="pv-hero-top">
      <div class="pv-hero-main">
        <span class="pv-hero-icon" aria-hidden="true" data-pv-icon></span>
        <div><span data-pv-badge></span><h2 data-pv-headline>…</h2><p class="pv-hero-sub" data-pv-subtitle></p></div>
      </div>
      <div class="pv-hero-progress"><strong data-pv-percent>0%</strong><div class="pv-bar"><span data-pv-bar style="width:0%"></span></div><span data-pv-time></span></div>
    </div>
    <ol class="pv-steps" data-pv-steps></ol>
  </section>

  <section class="pv-card pv-issue" role="alert" data-pv-issue hidden data-i18n-skip>
    <div class="pv-issue-body">
      <div>
        <p class="pv-k" data-pv-k-what></p>
        <h2 data-pv-issue-title></h2>
        <p data-pv-issue-why></p>
        <p data-pv-issue-affected></p>
      </div>
      <div>
        <p class="pv-k" data-pv-k-fix></p>
        <ol data-pv-issue-steps></ol>
        <figure data-pv-review hidden style="margin:0;display:flex;flex-direction:column;gap:6px">
          <a data-pv-review-link target="_blank" rel="noopener"><img data-pv-review-img alt="" style="width:100%;border-radius:6px;border:1px solid var(--border)" /></a>
          <figcaption class="hint" data-pv-review-caption></figcaption>
        </figure>
        <div class="pv-script" data-pv-script hidden>
          <p class="pv-script-estimate" data-pv-script-estimate></p>
          <div class="pv-script-check" data-pv-script-check></div>
          <div class="pv-script-lines" data-pv-script-lines></div>
          <div class="pv-issue-actions">
            <button type="button" class="btn primary" data-pv-script-confirm></button>
            <button type="button" class="btn" data-pv-script-regenerate></button>
          </div>
        </div>
        <p class="pv-keep" data-pv-keep></p>
        <div class="pv-issue-actions">
          <button type="button" class="btn primary" data-pv-continue></button>
          <button type="button" class="btn" data-pv-accept-page hidden></button>
          <a class="btn" href="/settings/models/view" data-pv-settings hidden></a>
          <button type="button" class="btn ghost" data-pv-tech-toggle aria-expanded="false"></button>
        </div>
      </div>
    </div>
    <dl class="pv-tech" data-pv-tech hidden></dl>
  </section>

  <div class="pv-grid" data-i18n-skip>
    <section class="pv-card pv-main">
      <header><div><h2 data-pv-pages-title></h2><p data-pv-pages-meta></p></div></header>
      <div class="pv-pages" data-pv-pages></div>
    </section>
    <aside>
      <section class="pv-card">
        <header><h2 data-pv-outputs-title></h2><a class="btn sm" data-pv-zip data-save="video" hidden></a></header>
        <ul class="pv-list" data-pv-outputs></ul>
        <details class="pv-adjust" data-pv-adjust hidden>
          <summary data-pv-adjust-title></summary>
          <div class="form-grid">
            <label><span data-pv-turn-label></span><select data-pv-turn-preset></select></label>
            <label class="checkbox-row"><input type="checkbox" data-pv-turn-sound /> <span data-pv-turn-sound-label></span></label>
            <button type="button" class="btn" data-pv-recompose></button>
            <label><span data-pv-srt-label></span><input type="file" accept=".srt,text/plain" data-pv-srt-file /></label>
            <button type="button" class="btn" data-pv-srt-import></button>
          </div>
          <p class="hint" data-pv-adjust-status aria-live="polite"></p>
        </details>
      </section>
      <section class="pv-card" data-pv-cost-card hidden>
        <header><h2 data-pv-cost-title></h2></header>
        <dl class="pv-setup" data-pv-cost></dl>
        <p class="hint" data-pv-cost-hint style="padding:0 var(--space-5) var(--space-4)"></p>
      </section>
      <section class="pv-card">
        <header><h2 data-pv-activity-title></h2><a href="/tasks/view" data-pv-all-tasks></a></header>
        <ol class="pv-feed" data-pv-activity></ol>
      </section>
      <section class="pv-card">
        <header><h2 data-pv-setup-title></h2><span class="pv-badge" data-pv-locked></span></header>
        <dl class="pv-setup" data-pv-setup></dl>
      </section>
    </aside>
  </div>
</section>
"""

_JS = r"""
(function(){
  var P = window.PV, L = P.L, esc = P.esc;
  var root = document.querySelector('[data-production-page]');
  var taskId = root.dataset.taskId;
  var $ = function(sel){ return root.querySelector(sel); };
  var view = null, timer = null, techOpen = false, cancelArmed = false, variants = null;
  var ICONS = { attention: 'M12 7v6M12 16.5v.5', paused: 'M9 7v10M15 7v10', running: 'M12 6v6l4 2', done: 'M5 12.5l4.5 4.5L19 7.5', cancelled: 'M7 7l10 10M17 7L7 17' };

  // Static labels, set once in the interface language.
  [['[data-pv-crumb]', '童话工作室', 'Fairy-tale studio'], ['[data-pv-k-what]', '发生了什么', 'What happened'], ['[data-pv-k-fix]', '怎么处理', 'How to fix'],
   ['[data-pv-settings]', '打开模型设置', 'Open model settings'], ['[data-pv-pages-title]', '漫画页', 'Comic pages'], ['[data-pv-outputs-title]', '交付文件', 'Deliverables'],
   ['[data-pv-zip]', '全部下载', 'Download all'], ['[data-pv-adjust-title]', '调整成片', 'Adjust the finished video'], ['[data-pv-turn-label]', '翻页效果', 'Page turn'],
   ['[data-pv-turn-sound-label]', '翻页音效', 'Page-turn sound'], ['[data-pv-recompose]', '重新合成视频', 'Re-render video'],
   ['[data-pv-srt-label]', '修改后的中文 SRT', 'Revised Chinese SRT'], ['[data-pv-srt-import]', '按新字幕重新配音', 'Re-record from this SRT'],
   ['[data-pv-activity-title]', '最近动态', 'Recent activity'], ['[data-pv-all-tasks]', '任务中心', 'Task center'], ['[data-pv-setup-title]', '创作设定', 'Setup'],
   ['[data-pv-locked]', '已锁定', 'Locked'], ['[data-pv-again]', '再做一版', 'New production']
  ].forEach(function(row){ var el = $(row[0]); if (el) el.textContent = L(row[1], row[2]); });

  $('[data-pv-turn-preset]').innerHTML = [['gentle_book', '柔和翻页（0.6 秒）', 'Gentle (0.6 s)'], ['standard_book', '标准翻页（0.4 秒）', 'Standard (0.4 s)'], ['brisk_book', '快速翻页（0.25 秒）', 'Brisk (0.25 s)']]
    .map(function(o){ return '<option value="' + o[0] + '">' + esc(L(o[1], o[2])) + '</option>'; }).join('');

  function render(v) {
    view = v;
    var story = v.story || {};
    var title = L(story.title_zh, story.title_en);
    document.title = title + ' · TaleToon';
    $('[data-pv-title]').textContent = title;
    $('[data-pv-crumb-title]').textContent = title;
    $('[data-pv-meta]').textContent = L(v.kind_label, v.kind_label_en) + ' · 16:9 · English + 中文' + (v.times.submitted_at ? ' · ' + L('开始于', 'started') + ' ' + P.ago(v.times.submitted_at) : '');

    var hero = $('[data-pv-hero]'); hero.dataset.state = v.state;
    $('[data-pv-icon]').innerHTML = '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="' + (ICONS[v.state] || ICONS.running) + '"></path></svg>';
    $('[data-pv-badge]').innerHTML = P.badge(v.state);
    $('[data-pv-headline]').textContent = L(v.headline.title, v.headline.title_en);
    $('[data-pv-subtitle]').textContent = L(v.headline.subtitle, v.headline.subtitle_en);
    $('[data-pv-percent]').textContent = v.progress + '%';
    $('[data-pv-bar]').style.width = v.progress + '%';
    var t = v.times, worked = P.duration(t.elapsed_seconds);
    $('[data-pv-time]').textContent = v.state === 'running' ? L('已运行 ', 'Running ') + worked + ' · ' + L('刚刚更新', 'updated just now')
      : v.state === 'done' ? L('已完成 · 用时 ', 'Finished · took ') + worked
      : (t.updated_at ? P.ago(t.updated_at) + ' · ' : '') + L('已运行 ', 'ran ') + worked;
    $('[data-pv-steps]').innerHTML = P.steps(v.stages);

    renderIssue(v);
    renderActions(v);
    renderPages(v.pages || []);
    renderOutputs(v);
    renderActivity(v.activity || []);
    $('[data-pv-setup]').innerHTML = (v.setup || []).map(function(row){ return '<dt>' + esc(L(row.label, row.label_en)) + '</dt><dd>' + esc(row.value) + '</dd>'; }).join('');
    renderCost(v.cost);
  }

  function renderIssue(v) {
    var issue = v.issue, box = $('[data-pv-issue]');
    box.hidden = !(issue && v.state === 'attention');
    if (box.hidden) return;
    $('[data-pv-issue-title]').textContent = P.issueTitle(issue);
    $('[data-pv-issue-why]').textContent = L(issue.explanation, issue.explanation_en);
    var waiting = P.en ? issue.waiting_stages_en : issue.waiting_stages;
    var affected = $('[data-pv-issue-affected]');
    affected.hidden = !(waiting || []).length;
    affected.innerHTML = '<strong>' + esc(L('因此等待中的：', 'Waiting on this: ')) + '</strong>' + esc((waiting || []).join(L('、', ', ')));
    $('[data-pv-issue-steps]').innerHTML = P.issueSteps(issue).concat(issue.script_review ? [] : [L('回到这里，点下面的按钮。', 'Come back and press the button below.')])
      .filter(function(step, i, all){ return all.indexOf(step) === i; }).map(function(step){ return '<li>' + esc(step) + '</li>'; }).join('');
    var kept = (v.stages || []).filter(function(s){ return s.status === 'done'; }).length;
    $('[data-pv-keep]').textContent = kept ? L('已完成的 ' + kept + ' 个阶段会保留，不会重复收费。', 'The ' + kept + ' finished stages are kept and will not be paid for again.') : '';
    var cont = $('[data-pv-continue]'); cont.textContent = P.actionLabel(issue); cont.hidden = !v.actions.continue;
    var decision = issue.review_decision, figure = $('[data-pv-review]'), accept = $('[data-pv-accept-page]');
    figure.hidden = !decision; accept.hidden = !decision;
    if (decision) {
      $('[data-pv-review-img]').src = decision.image_url;
      $('[data-pv-review-img]').alt = L('审核未通过的这一页', 'The page the review rejected');
      $('[data-pv-review-link]').href = decision.image_url;
      $('[data-pv-review-caption]').textContent = L('审核未通过的这一页（点开看大图）', 'The rejected page (open full size)');
      accept.textContent = L('这张可以，就用它', 'Use this page');
    }
    renderScript(issue.script_review);
    $('[data-pv-settings]').hidden = !issue.settings_link;
    var toggle = $('[data-pv-tech-toggle]');
    toggle.textContent = techOpen ? L('收起技术详情', 'Hide technical details') : L('技术详情', 'Technical details');
    toggle.setAttribute('aria-expanded', techOpen ? 'true' : 'false');
    var tech = $('[data-pv-tech]'); tech.hidden = !techOpen;
    var info = issue.technical || {};
    tech.innerHTML = [['step', info.step], ['error', info.error], ['category', info.category], ['attempt', info.attempt != null ? info.attempt + '/' + info.max_attempts : ''], ['http', info.http_status], ['task', info.task_id]]
      .filter(function(r){ return r[1] !== undefined && r[1] !== null && r[1] !== ''; }).map(function(r){ return '<dt>' + r[0] + '</dt><dd>' + esc(r[1]) + '</dd>'; }).join('');
  }

  function renderCost(cost) {
    var card = $('[data-pv-cost-card]');
    card.hidden = !cost || (!cost.estimate && !cost.actual.images && !cost.actual.tts_chars && !cost.actual.text_tokens);
    if (card.hidden) return;
    $('[data-pv-cost-title]').textContent = L('费用', 'Cost');
    var money = function(value){ return value == null ? '' : ' · ≈ ' + value + ' ' + cost.currency; };
    var rows = [];
    var e = cost.estimate;
    if (e) rows.push([L('预计', 'Estimated'), L(e.images + ' 张图片 · ' + e.narration_chars + ' 字配音 · ' + e.reviews + ' 次审核', e.images + ' images · ' + e.narration_chars + ' narration chars · ' + e.reviews + ' reviews') + money(e.cost)]);
    var a = cost.actual;
    rows.push([L('已用', 'Used so far'), L(a.images + ' 张图片 · ' + a.tts_chars + ' 字配音 · ' + a.reviews + ' 次审核 · ' + a.text_tokens + ' 个文字 token', a.images + ' images · ' + a.tts_chars + ' narration chars · ' + a.reviews + ' reviews · ' + a.text_tokens + ' text tokens') + money(a.cost)]);
    if (a.extra_images) rows.push([L('其中重画/重试', 'Redraws/retries'), L(a.extra_images + ' 张图片', a.extra_images + ' images')]);
    $('[data-pv-cost]').innerHTML = rows.map(function(r){ return '<dt>' + esc(r[0]) + '</dt><dd>' + esc(r[1]) + '</dd>'; }).join('');
    $('[data-pv-cost-hint]').textContent = cost.priced ? '' : L('在 .env 设置 PRICE_IMAGE 等单价后，这里会显示金额。', 'Set PRICE_IMAGE and the other prices in .env to see amounts here.');
  }

  function renderScript(review) {
    var box = $('[data-pv-script]');
    box.hidden = !review;
    if (!review) return;
    var e = review.estimate || {};
    var cost = e.priced && e.cost != null ? L('，预计费用约 ' + e.cost + ' ' + e.currency, ', about ' + e.cost + ' ' + e.currency) : '';
    $('[data-pv-script-estimate]').textContent = L(
      '确认后将生成：' + e.pages + ' 页漫画、共 ' + e.images + ' 张图片（含 ' + e.character_sheets + ' 张角色设定图和封面），约 ' + e.narration_chars + ' 字中英文配音' + cost + '。',
      'After you confirm: ' + e.pages + ' comic pages, ' + e.images + ' images in all (including ' + e.character_sheets + ' character sheets and the covers), about ' + e.narration_chars + ' characters of English and Chinese narration' + cost + '.');
    var c = review.comprehension || {};
    var head = c.status === 'passed' ? L('✓ 只看旁白能看懂关键情节', '✓ The key reasoning is clear from the narration alone')
      : c.status === 'failed' ? L('! 只看旁白还讲不清关键情节', '! The key reasoning is not clear from the narration alone')
      : L('这个故事没有需要推理才能看懂的情节。', 'This story has no reasoning that needs checking.');
    $('[data-pv-script-check]').innerHTML = '<strong>' + esc(head) + '</strong>' + (c.questions || []).map(function(q){
      return '<div class="hint">' + esc(q.question) + ' → ' + esc(q.answer) + '</div>';
    }).join('');
    $('[data-pv-script-lines]').innerHTML = (review.episodes || []).map(function(ep){
      return '<h3>' + esc(L('第 ' + ep.episode_no + ' 集', 'Episode ' + ep.episode_no)) + (ep.title ? ' · ' + esc(ep.title) : '') + '</h3><ol>' +
        (ep.lines || []).map(function(line){ return '<li>' + esc(line.narration) + '</li>'; }).join('') + '</ol>';
    }).join('');
    $('[data-pv-script-confirm]').textContent = L('确认，开始画图', 'Confirm and draw');
    $('[data-pv-script-regenerate]').textContent = L('重新生成剧本', 'Regenerate the script');
  }

  function renderActions(v) {
    var pause = $('[data-pv-pause]'); pause.hidden = !v.actions.pause; pause.textContent = L('暂停', 'Pause');
    var cancel = $('[data-pv-cancel]'); cancel.hidden = !v.actions.cancel;
    cancel.textContent = cancelArmed ? L('确认取消制作？', 'Really cancel?') : L('取消制作', 'Cancel production');
    var again = $('[data-pv-again]'); again.hidden = !(v.state === 'done' || v.state === 'cancelled');
    again.href = '/picturebooks/fairy-tale-comic/view?q=' + encodeURIComponent((v.story || {}).title_zh || '');
  }

  function renderPages(pages) {
    var done = pages.filter(function(p){ return p.status === 'done'; }).length;
    $('[data-pv-pages-meta]').textContent = pages.length ? L('已完成 ' + done + '/' + pages.length + ' · 每页都会对照角色设定图审核', done + ' of ' + pages.length + ' drawn · each page is checked against the character sheets') : L('故事规划完成后会列出每一页。', 'Pages appear once the story is planned.');
    var labels = { done: ['已完成', 'Drawn'], active: ['绘制中', 'Drawing'], attention: ['需处理', 'Needs you'], waiting: ['等待', 'Waiting'] };
    $('[data-pv-pages]').innerHTML = pages.map(function(p){
      var inside = p.image_url ? '<img src="' + esc(p.image_url) + '" alt="' + esc(L('第 ' + p.number + ' 页', 'Page ' + p.number)) + '" loading="lazy" />' : (p.status === 'active' ? esc(L('绘制中…', 'Drawing…')) : '');
      var lab = labels[p.status] || labels.waiting;
      return '<figure class="pv-page" data-status="' + esc(p.status) + '"><div class="pv-page-img">' + inside + '</div><figcaption><span>' + esc(L('第 ' + p.number + ' 页', 'Page ' + p.number)) + '</span><span>' + esc(L(lab[0], lab[1])) + '</span></figcaption></figure>';
    }).join('') || '<p class="pv-empty">' + esc(L('还没有漫画页。', 'No pages yet.')) + '</p>';
  }

  function renderOutputs(v) {
    var outputs = v.outputs || [];
    $('[data-pv-outputs]').innerHTML = outputs.map(function(o){
      var right = o.ready ? '<span style="display:flex;gap:6px">' + (o.video_url ? '<a class="btn sm" href="' + esc(o.video_url) + '" data-save="video" download>MP4</a>' : '') + (o.subtitle_url ? '<a class="btn sm ghost" href="' + esc(o.subtitle_url) + '" data-save="video" download>SRT</a>' : '') + '</span>'
        : '<span class="pv-badge">' + esc(L('未完成', 'Not ready')) + '</span>';
      return '<li><span><strong>' + esc(L(o.name, o.name_en)) + '</strong><small>' + esc(o.ready ? L('视频与字幕已通过检查', 'Video and subtitles passed checks') : L('配音与合成完成后可下载', 'Available after narration and rendering')) + '</small></span>' + right + '</li>';
    }).join('') || '<li><small>' + esc(L('交付文件会在合成完成后出现。', 'Files appear after rendering.')) + '</small></li>';
    var done = v.state === 'done', project = (v.story || {}).project_id;
    var zip = $('[data-pv-zip]'); zip.hidden = !(done && project); if (project) zip.href = '/picturebooks/' + encodeURIComponent(project) + '/readable-delivery.zip';
    $('[data-pv-adjust]').hidden = !(done && project);
    if (done && project && variants === null) loadVariants(project);
  }

  function renderActivity(rows) {
    $('[data-pv-activity]').innerHTML = rows.map(function(r){ return '<li data-kind="' + esc(r.kind) + '"><time>' + esc(P.clock(r.time)) + '</time><span>' + esc(L(r.text, r.text_en)) + '</span></li>'; }).join('')
      || '<li><time></time><span>' + esc(L('还没有动态。', 'Nothing yet.')) + '</span></li>';
  }

  function loadVariants(project) {
    variants = {};
    fetch('/picturebooks/' + encodeURIComponent(project) + '/delivery-variants').then(function(r){ return r.json(); }).then(function(data){
      (data.variants || []).forEach(function(item){ if (item.status === 'succeeded') variants[item.language] = item.delivery_variant_id; });
    }).catch(function(){});
  }

  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(load, view && view.state === 'running' ? 3000 : 20000);
  }
  function load() {
    return fetch('/picturebooks/productions/' + encodeURIComponent(taskId)).then(function(r){
      if (!r.ok) throw new Error(r.status === 404 ? L('找不到这个制作任务。', 'This production was not found.') : 'HTTP ' + r.status);
      return r.json();
    }).then(function(v){ $('[data-pv-load-error]').hidden = true; render(v); schedule(); })
      .catch(function(error){ var box = $('[data-pv-load-error]'); box.hidden = false; box.textContent = error.message || String(error); schedule(); });
  }
  function act(verb, button) {
    if (button) button.disabled = true;
    return P.post('/picturebooks/productions/' + encodeURIComponent(taskId) + '/' + verb).then(render)
      .catch(function(error){ var box = $('[data-pv-load-error]'); box.hidden = false; box.textContent = error.message; })
      .finally(function(){ if (button) button.disabled = false; schedule(); });
  }

  $('[data-pv-continue]').addEventListener('click', function(e){
    var decision = view && view.issue && view.issue.review_decision;
    act(decision ? 'pages/redraw' : 'continue', e.currentTarget);
  });
  $('[data-pv-accept-page]').addEventListener('click', function(e){ act('pages/accept', e.currentTarget); });
  $('[data-pv-script-confirm]').addEventListener('click', function(e){ act('script/confirm', e.currentTarget); });
  $('[data-pv-script-regenerate]').addEventListener('click', function(e){ act('script/regenerate', e.currentTarget); });
  $('[data-pv-pause]').addEventListener('click', function(e){ act('pause', e.currentTarget); });
  $('[data-pv-cancel]').addEventListener('click', function(e){
    if (!cancelArmed) { cancelArmed = true; renderActions(view); setTimeout(function(){ cancelArmed = false; if (view) renderActions(view); }, 4000); return; }
    cancelArmed = false; act('cancel', e.currentTarget);
  });
  $('[data-pv-tech-toggle]').addEventListener('click', function(){ techOpen = !techOpen; if (view) renderIssue(view); });
  $('[data-pv-recompose]').addEventListener('click', function(e){
    var project = view && view.story.project_id, variant = variants && variants.en; var status = $('[data-pv-adjust-status]');
    if (!project || !variant) { status.textContent = L('还没有可重新合成的英文版本。', 'No finished English version to re-render yet.'); return; }
    e.currentTarget.disabled = true;
    fetch('/picturebooks/' + encodeURIComponent(project) + '/delivery-variants/' + encodeURIComponent(variant) + '/recompose', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ page_turn: { preset: $('[data-pv-turn-preset]').value, sound_enabled: $('[data-pv-turn-sound]').checked } }) })
      .then(function(r){ return r.json().then(function(b){ if (!r.ok) throw new Error((b.detail && (b.detail.message || b.detail)) || 'HTTP ' + r.status); return b; }); })
      .then(function(task){ window.location.href = '/picturebooks/productions/' + encodeURIComponent(task.task_id) + '/view'; })
      .catch(function(error){ status.textContent = error.message; e.currentTarget.disabled = false; });
  });
  $('[data-pv-srt-import]').addEventListener('click', function(e){
    var project = view && view.story.project_id, variant = variants && variants.zh, file = $('[data-pv-srt-file]').files[0]; var status = $('[data-pv-adjust-status]');
    if (!project || !variant || !file) { status.textContent = L('请先选择修改后的中文 SRT。', 'Choose the revised Chinese SRT first.'); return; }
    var form = new FormData(); form.append('srt_file', file); form.append('speed', '1.05');
    e.currentTarget.disabled = true;
    fetch('/picturebooks/' + encodeURIComponent(project) + '/delivery-variants/' + encodeURIComponent(variant) + '/narration-revisions/import-srt', { method: 'POST', body: form })
      .then(function(r){ return r.json().then(function(b){ if (!r.ok) throw new Error((b.detail && (b.detail.message || b.detail)) || 'HTTP ' + r.status); return b; }); })
      .then(function(data){ window.location.href = '/picturebooks/productions/' + encodeURIComponent(data.task_id) + '/view'; })
      .catch(function(error){ status.textContent = error.message; e.currentTarget.disabled = false; });
  });
  document.addEventListener('visibilitychange', function(){ if (!document.hidden) load(); });
  load();
})();
"""


def render_production_page(payload: dict) -> str:
    task_id = str(payload.get("task_id") or "")
    body = _BODY.replace("__TASK_ID__", escape(task_id, quote=True))
    return render_app_shell(
        active="fairy_tale_comic",
        title="制作详情",
        body_html=body,
        payload={"task_id": task_id},
        extra_js=_JS,
        show_header=False,
    )


__all__ = ["render_production_page"]
