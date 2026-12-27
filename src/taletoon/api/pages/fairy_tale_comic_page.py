"""Fairy-tale comic autonomous-production workbench."""

from __future__ import annotations

from taletoon.api.ui.layout import render_app_shell

_BODY = """
<section class="page" id="fairy-tale-comic" data-fairy-tale-comic>
  <style>
    #fairy-tale-comic { --ft-ink:var(--ink); --ft-muted:var(--ink-subtle); --ft-paper:var(--surface); --ft-canvas:var(--surface); --ft-accent:var(--brand); --ft-line:var(--border); display:grid; gap:24px; }
    #fairy-tale-comic .ft-panel { padding:24px; border:1px solid var(--ft-line); border-radius:10px; background:var(--ft-canvas); box-shadow:var(--shadow-card); }
    #fairy-tale-comic .ft-panel h2, #fairy-tale-comic .ft-panel h3 { margin:0 0 8px; color:var(--ft-ink); }
    #fairy-tale-comic .ft-panel-intro, #fairy-tale-comic .ft-muted { margin:0 0 18px; color:var(--ink-muted); line-height:1.6; }
    #fairy-tale-comic .ft-search { width:100%; min-height:44px; box-sizing:border-box; padding:0 12px; border:1px solid var(--ft-line); border-radius:6px; background:var(--surface); }
    #fairy-tale-comic .ft-cards, #fairy-tale-comic .ft-production, #fairy-tale-comic .ft-output-grid { display:grid; gap:10px; }
    #fairy-tale-comic .ft-source-card { display:grid; gap:0; overflow:hidden; border:1px solid var(--ft-line); border-radius:10px; background:var(--ft-paper); transition:border-color .18s ease, box-shadow .18s ease; }
    #fairy-tale-comic .ft-source-card:hover { border-color:var(--border-strong); box-shadow:var(--shadow-card); }
    #fairy-tale-comic .ft-source-card h3, #fairy-tale-comic .ft-source-card p { margin:0; } #fairy-tale-comic .ft-source-card h3 span { display:block; margin-top:4px; color:var(--ft-muted); font-size:12px; font-weight:500; } #fairy-tale-comic .ft-source-card p { color:var(--ink-muted); font-size:13px; line-height:1.45; }
    #fairy-tale-comic .ft-source-meta { display:flex; gap:8px; flex-wrap:wrap; margin-top:9px; color:var(--ft-muted); font-size:12px; } #fairy-tale-comic .ft-source-meta strong { color:var(--warning); }
    #fairy-tale-comic .ft-actions { display:flex; gap:10px; align-items:center; justify-content:space-between; flex-wrap:wrap; margin-top:18px; }
    #fairy-tale-comic .ft-form { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:14px; } #fairy-tale-comic .ft-form label { display:grid; gap:6px; color:var(--ft-ink); font-weight:700; } #fairy-tale-comic .ft-form input, #fairy-tale-comic .ft-form select { min-height:40px; box-sizing:border-box; padding:0 10px; border:1px solid var(--ft-line); border-radius:5px; background:var(--surface); color:var(--ft-ink); font:400 14px/20px var(--font-sans); }
    #fairy-tale-comic .ft-form details { grid-column:1/-1; padding:14px; border:1px solid var(--ft-line); border-radius:6px; background:var(--surface); } #fairy-tale-comic .ft-form summary { cursor:pointer; color:var(--ft-ink); font-weight:600; } #fairy-tale-comic .ft-advanced-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:14px; margin-top:14px; }
    #fairy-tale-comic .ft-source-summary { grid-column:1/-1; padding:12px; border-left:3px solid var(--ft-accent); background:var(--brand-soft); color:var(--ink); } #fairy-tale-comic .ft-fixed-format { grid-column:1/-1; padding:10px 12px; border:1px solid var(--border); border-radius:5px; background:var(--success-soft); color:var(--success); font-weight:700; }
    #fairy-tale-comic .ft-status { min-height:20px; color:var(--ink-muted); } #fairy-tale-comic > .ft-status { margin:0; } #fairy-tale-comic > .ft-status:empty { display:none; } #fairy-tale-comic .ft-status[data-kind="error"] { color:var(--danger); } #fairy-tale-comic .ft-status[data-kind="success"] { color:var(--success); }
    #fairy-tale-comic .ft-node, #fairy-tale-comic .ft-output-card, #fairy-tale-comic .ft-legacy { padding:14px; border:1px solid var(--ft-line); border-radius:6px; background:var(--surface); } #fairy-tale-comic .ft-node header, #fairy-tale-comic .ft-output-card header { display:flex; justify-content:space-between; gap:12px; } #fairy-tale-comic .ft-node p, #fairy-tale-comic .ft-output-card p { margin:8px 0 0; color:var(--ink-muted); font-size:13px; } #fairy-tale-comic #ft-production-details { display:grid; gap:10px; } #fairy-tale-comic .ft-node pre { margin:8px 0 0; white-space:pre-wrap; overflow-wrap:anywhere; color:var(--ink-muted); font:12px/1.45 ui-monospace, SFMono-Regular, Menlo, monospace; }
    #fairy-tale-comic .ft-output-grid { grid-template-columns:repeat(2,minmax(0,1fr)); } #fairy-tale-comic .ft-output-card a { display:inline-block; margin:10px 10px 0 0; color:var(--brand); font-weight:600; }
    #fairy-tale-comic .ft-page-turn-controls { display:flex; align-items:end; gap:12px; flex-wrap:wrap; margin:14px 0; padding:14px; border:1px solid var(--ft-line); border-radius:6px; background:var(--surface); } #fairy-tale-comic .ft-page-turn-controls label { display:grid; gap:6px; color:var(--ft-ink); font-size:13px; font-weight:700; } #fairy-tale-comic .ft-page-turn-controls select { min-height:38px; padding:0 10px; border:1px solid var(--ft-line); border-radius:5px; background:var(--surface); color:var(--ft-ink); font:400 14px/20px var(--font-sans); } #fairy-tale-comic .ft-page-turn-controls .ft-check { display:flex; align-items:center; gap:7px; min-height:38px; }
    #fairy-tale-comic .ft-warning { padding:12px; border-radius:6px; background:var(--warning-soft); color:var(--warning); font-weight:700; } #fairy-tale-comic .ft-resume-list { display:flex; gap:8px; flex-wrap:wrap; }
    #fairy-tale-comic .ft-source-main { display:grid; grid-template-columns:34px minmax(0,1fr) auto; gap:14px; align-items:center; padding:17px 18px; }
    #fairy-tale-comic .ft-source-actions { display:flex; gap:8px; align-items:center; flex-wrap:wrap; justify-content:flex-end; }
    #fairy-tale-comic .ft-disclosure { display:grid; width:32px; height:32px; place-items:center; padding:0; border:1px solid var(--ft-line); border-radius:50%; background:var(--surface); color:var(--ink-muted); cursor:pointer; font-size:22px; line-height:1; transition:background .18s ease, color .18s ease, border-color .18s ease, transform .18s ease; }
    #fairy-tale-comic .ft-disclosure:hover, #fairy-tale-comic .ft-disclosure:focus-visible { border-color:var(--brand); background:var(--brand-soft); color:var(--brand); outline:0; }
    #fairy-tale-comic .ft-disclosure span { display:block; transform:translateY(-1px); }
    #fairy-tale-comic .ft-project-list { display:grid; gap:8px; margin:0 18px 16px 66px; padding:14px 0 0; border-top:1px solid var(--ft-line); }
    #fairy-tale-comic .ft-project-row { display:flex; gap:12px; align-items:center; justify-content:space-between; flex-wrap:wrap; padding:12px 14px; background:var(--canvas); border:1px solid var(--border); border-radius:7px; font-size:13px; }
    #fairy-tale-comic .ft-source-detail { position:fixed; inset:0; z-index:20; display:flex; justify-content:flex-end; background:rgba(23,23,26,.32); } #fairy-tale-comic .ft-source-detail[hidden] { display:none; } #fairy-tale-comic .ft-source-drawer { width:min(560px,100%); height:100%; overflow:auto; box-sizing:border-box; padding:28px; background:var(--ft-paper); } #fairy-tale-comic .ft-source-drawer header { display:flex; justify-content:space-between; gap:12px; } #fairy-tale-comic .ft-detail-section { padding:15px 0; border-bottom:1px solid var(--ft-line); } #fairy-tale-comic .ft-detail-section h4 { margin:0 0 7px; } #fairy-tale-comic .ft-detail-list { display:grid; gap:7px; margin:0; padding:0; list-style:none; } #fairy-tale-comic .ft-detail-list li { padding:9px; background:var(--surface); border:1px solid var(--ft-line); border-radius:5px; }
    #fairy-tale-comic .ft-auto-control-room { display:grid; gap:14px; margin:18px 0; padding:18px; border:1px solid var(--border); border-radius:10px; background:var(--surface); color:var(--ink); box-shadow:var(--shadow-card); }
    #fairy-tale-comic .ft-auto-control-room h3, #fairy-tale-comic .ft-auto-control-room p { color:inherit; } #fairy-tale-comic .ft-auto-control-room .ft-muted { color:var(--ink-subtle); } #fairy-tale-comic .ft-auto-kicker { margin:0; color:var(--ink-subtle); font-size:12px; font-weight:500; letter-spacing:.02em; }
    #fairy-tale-comic .ft-auto-actions { display:flex; gap:9px; flex-wrap:wrap; }
    #fairy-tale-comic .ft-auto-status { min-height:22px; margin:0; color:var(--ink-muted); font-weight:600; } #fairy-tale-comic .ft-auto-status[data-kind="error"] { color:var(--danger); } #fairy-tale-comic .ft-auto-status[data-kind="success"] { color:var(--success); }
    #fairy-tale-comic .ft-auto-metrics { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:8px; margin:0; } #fairy-tale-comic .ft-auto-metric { padding:11px; border:1px solid var(--border); border-radius:8px; background:var(--canvas); } #fairy-tale-comic .ft-auto-metric dt { color:var(--ink-subtle); font-size:11px; } #fairy-tale-comic .ft-auto-metric dd { margin:4px 0 0; color:var(--ink); font-weight:600; overflow-wrap:anywhere; }
    #fairy-tale-comic .ft-auto-grid { display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1fr); gap:12px; } #fairy-tale-comic .ft-auto-subpanel { padding:12px; border:1px solid var(--border); border-radius:8px; background:var(--canvas); } #fairy-tale-comic .ft-auto-subpanel h4 { margin:0 0 7px; color:var(--ink); font-size:13px; } #fairy-tale-comic .ft-auto-subpanel p { margin:0; color:var(--ink-muted); font-size:13px; line-height:1.5; }
    #fairy-tale-comic .ft-auto-stage-list { display:flex; gap:6px; flex-wrap:wrap; margin:0; padding:0; list-style:none; } #fairy-tale-comic .ft-auto-stage-list li { padding:5px 8px; border:1px solid var(--border); border-radius:999px; color:var(--ink-subtle); font-size:12px; } #fairy-tale-comic .ft-auto-stage-list li[data-active="true"] { border-color:var(--info); background:var(--info-soft); color:var(--info); font-weight:500; }
    #fairy-tale-comic .ft-auto-artifacts { display:grid; gap:6px; margin:0; padding:0; list-style:none; } #fairy-tale-comic .ft-auto-artifacts li { overflow-wrap:anywhere; color:var(--ink-muted); font-size:12px; } #fairy-tale-comic .ft-auto-artifacts a { color:var(--ink-muted); font-weight:600; }
    #fairy-tale-comic .ft-diagnostic { margin-top:16px; padding:12px 14px; border:1px dashed var(--border-strong); border-radius:8px; background:var(--canvas); } #fairy-tale-comic .ft-diagnostic summary { cursor:pointer; color:var(--ink-muted); font-weight:600; } #fairy-tale-comic .ft-diagnostic .ft-actions { margin-top:12px; }
    #fairy-tale-comic button:focus-visible, #fairy-tale-comic a:focus-visible, #fairy-tale-comic input:focus-visible, #fairy-tale-comic select:focus-visible { outline:2px solid var(--brand); outline-offset:2px; }
    @media (prefers-reduced-motion: reduce) { #fairy-tale-comic *, #fairy-tale-comic *::before, #fairy-tale-comic *::after { scroll-behavior:auto !important; transition-duration:0.01ms !important; animation-duration:0.01ms !important; animation-iteration-count:1 !important; } }
    @media (max-width:760px) { #fairy-tale-comic .ft-source-main { grid-template-columns:32px minmax(0,1fr); padding:15px; } #fairy-tale-comic .ft-source-actions { grid-column:2; justify-content:flex-start; } #fairy-tale-comic .ft-project-list { margin-left:15px; margin-right:15px; } #fairy-tale-comic .ft-form, #fairy-tale-comic .ft-advanced-grid, #fairy-tale-comic .ft-output-grid, #fairy-tale-comic .ft-auto-metrics, #fairy-tale-comic .ft-auto-grid { grid-template-columns:1fr; } #fairy-tale-comic .ft-panel { padding:18px; } }
  </style>
  <p id="ft-workflow-status" class="ft-status" aria-live="polite"></p>

  <section class="ft-panel" data-state="select-source">
    <h2>选择已审核童话来源</h2>
    <p class="ft-panel-intro">选择故事后配置一次创作设定，系统会自动完成故事规划、画面、双语配音、字幕与视频交付。</p>
    <div class="ft-form">
      <label>搜索故事<input id="ft-story-search" class="ft-search" type="search" placeholder="输入故事中文名、英文名或别名" autocomplete="off" /></label>
      <label>故事源状态<select id="ft-story-status"><option value="all">全部</option><option value="unmade">未制作</option><option value="in_progress">制作中</option><option value="needs_attention">待处理</option><option value="completed">已完成</option><option value="has_completed">有已完成项目</option></select></label>
      <label>每页数量<select id="ft-page-size"><option value="20">20</option><option value="50">50</option><option value="100">100</option></select></label>
    </div>
    <div id="ft-sources" class="ft-cards" data-source-list role="list" aria-label="童话故事来源">正在加载已审核故事…</div>
    <div class="ft-actions"><button type="button" class="btn" id="ft-page-previous">上一页</button><span id="ft-page-summary" class="ft-muted"></span><button type="button" class="btn" id="ft-page-next">下一页</button></div>
  </section>

  <section class="ft-panel" data-state="settings" hidden>
    <h2>创作设定</h2>
    <p id="ft-selected-source" class="ft-source-summary">尚未选择故事。</p>
    <div class="ft-form">
      <label>节奏<select id="ft-pacing"><option value="auto">自动推荐</option><option value="relaxed">舒缓</option><option value="standard">标准</option><option value="brisk">紧凑</option></select></label>
      <label>改编强度<select id="ft-adaptation-strength"><option value="source_faithful">忠实原故事</option><option value="child_friendly">儿童友好</option><option value="short_video">短视频改编</option></select></label>
      <label>画风预设<select id="ft-visual-style-preset"><option value="european_fairy_tale_comic_v1">欧式童话漫画</option><option value="storybook_comic_v1">温暖绘本漫画</option><option value="japanese_kids_comic_v1">日系儿童漫画</option></select></label>
      <p class="ft-fixed-format">固定 16:9 横屏。每次创作均交付英文版和中文版视频及字幕。</p>
      <label>英文配音<select id="ft-english-voice" disabled><option value="">正在加载配音音色…</option></select><span class="ft-status" data-voice-catalog-status="en">正在读取配音音色…</span><button type="button" class="btn" data-preview-voice="en" disabled>试听英文</button></label>
      <label>中文配音<select id="ft-chinese-voice" disabled><option value="">正在加载配音音色…</option></select><span class="ft-status" data-voice-catalog-status="zh">正在读取配音音色…</span><button type="button" class="btn" data-preview-voice="zh" disabled>试听中文</button></label>
      <label>英文语速<input id="ft-english-speed" type="number" min="0.5" max="2" step="0.05" value="__ENGLISH_SPEED_DEFAULT__" /></label>
      <label>中文语速<input id="ft-chinese-speed" type="number" min="0.5" max="2" step="0.05" value="__CHINESE_SPEED_DEFAULT__" /></label>
      <label>人声音量<input id="ft-shared-volume" type="number" min="0" max="2" step="0.05" value="1" /></label>
      <label>背景音乐<input id="ft-bgm-enabled" type="checkbox" />启用背景音乐</label>
      <label>背景音乐资产 ID<input id="ft-bgm-asset-id" type="text" placeholder="可选" /></label>
      <details>
        <summary>高级设置</summary>
        <div class="ft-advanced-grid">
          <label>视觉风格补充<input id="ft-visual-style" type="text" value="preschool storybook" /></label>
          <label>角色视觉方向<input id="ft-character-visual-direction" type="text" /></label>
          <label>参考报告 ID<input id="ft-reference-report-id" type="text" /></label>
          <label>图片并发数<input id="ft-image-concurrency" type="number" min="1" value="3" /></label>
          <label>配音并发数<input id="ft-tts-concurrency" type="number" min="1" value="5" /></label>
          <label>最大自动重试次数<input id="ft-retry-max-attempts" type="number" min="1" max="2" value="2" /></label>
        </div>
      </details>
    </div>
    <label class="checkbox-row"><input type="checkbox" id="ft-confirm-script" checked /> <span>写好剧本后先让我确认（推荐，确认前不会生成任何图片）</span></label>
    <div class="ft-actions"><button type="button" class="btn" id="ft-back-to-sources">返回故事列表</button><button type="button" class="btn primary" id="ft-submit-creation" disabled>开始创作</button></div>
  </section>

  <section class="ft-panel" data-state="production" hidden>
    <h2>生产与交付</h2>
    <p class="ft-panel-intro">当前设定已冻结。所有中间节点只读展示；质量失败会暂停任务，可从失败节点继续恢复或重试。</p>
    <p id="ft-production-summary" class="ft-status">尚未提交生产任务。</p>
    <div id="ft-production-failure" class="ft-warning" hidden></div>
    <section id="ft-production-details" data-production-details hidden></section>
    <div id="ft-production-list" class="ft-production" data-production-node-progress></div>
    <section class="ft-page-turn-controls" aria-label="漫画页翻页转场">
      <label>页面转场<select id="ft-page-turn-preset"><option value="gentle_book">柔和翻页（0.6 秒）</option><option value="standard_book">标准翻页（0.4 秒）</option><option value="brisk_book">快速翻页（0.25 秒）</option></select></label>
      <label class="ft-check"><input id="ft-page-turn-sound-enabled" type="checkbox" />翻页音效</label>
      <button type="button" class="btn" id="ft-recompose-page-turn" disabled>重新合成视频</button>
      <span id="ft-page-turn-status" class="ft-status"></span>
    </section>
    <section><h3>双语交付</h3><div id="ft-output-cards" class="ft-output-grid"><article class="ft-output-card" data-output-language="en"><header><strong>English output</strong><span>等待生产</span></header><p>完成后可下载 MP4 和 SRT。</p></article><article class="ft-output-card" data-output-language="zh"><header><strong>Chinese output</strong><span>等待生产</span></header><p>完成后可下载 MP4 和 SRT。</p></article></div></section>
    <section id="ft-srt-revision" class="ft-page-turn-controls" hidden aria-label="中文旁白 SRT 修订"><label>上传中文 SRT<input id="ft-srt-revision-file" type="file" accept=".srt,text/plain" /></label><label>中文语速<input id="ft-srt-revision-speed" type="number" min="0.5" max="2" step="0.05" value="1.05" /></label><button type="button" class="btn" id="ft-import-srt-revision">重新生成中文音频和视频</button><span id="ft-srt-revision-status" class="ft-status"></span></section>
    <div class="ft-actions"><button type="button" class="btn" id="ft-back-to-source-list">选择其他故事</button><button type="button" class="btn" data-resume-production hidden>恢复生产</button><button type="button" class="btn primary" data-retry-production hidden>重试失败节点</button></div>
  </section>

  <aside id="ft-source-detail" class="ft-source-detail" hidden aria-label="故事详情" aria-modal="true" role="dialog"><div class="ft-source-drawer" tabindex="-1"><header><div><h3 id="ft-detail-title">故事详情</h3><p id="ft-detail-status" class="ft-status"></p></div><button type="button" class="btn" id="ft-close-source-detail">关闭</button></header><div id="ft-detail-body"></div></div></aside>
</section>
""".replace("__ENGLISH_SPEED_DEFAULT__", "1.0").replace("__CHINESE_SPEED_DEFAULT__", "1.05")


_ODYSSEY_BODY = """
<section class="pv ft-series-workbench" data-series-overview data-series-key="odyssey" hidden>
  <header class="pv-head" data-i18n-skip>
    <div>
      <p class="crumbs"><button type="button" class="btn ghost sm" data-series-back style="padding:0;min-height:0;height:auto"></button> / <span data-sr-crumb></span></p>
      <h1 data-sr-title></h1>
      <p class="meta" data-sr-desc></p>
    </div>
    <div class="actions"><button type="button" class="btn primary" data-sr-make-rest hidden></button></div>
  </header>
  <section class="pv-card" data-sr-summary data-i18n-skip>
    <div style="padding:20px 24px;display:flex;flex-wrap:wrap;gap:16px 40px;align-items:center">
      <div style="flex:1 1 320px;display:flex;flex-direction:column;gap:8px">
        <p class="pv-k" data-sr-progress-k></p>
        <div class="pv-mini" data-sr-segments style="gap:3px"></div>
        <p style="margin:0;color:var(--ink-muted)" data-sr-progress></p>
      </div>
      <div data-sr-callout hidden style="flex:1 1 320px;display:flex;gap:12px;align-items:flex-start;padding:12px 16px;border-radius:8px;background:var(--warning-soft);border:1px solid #f0d6b4"></div>
    </div>
    <div data-sr-cast style="padding:16px 24px;border-top:1px solid var(--border);display:flex;flex-wrap:wrap;gap:12px 24px;align-items:center"></div>
  </section>
  <section style="display:flex;flex-direction:column;gap:12px" data-i18n-skip>
    <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">
      <h2 style="margin:0;font:600 15px/22px var(--font-sans)" data-sr-chapters-title></h2>
      <div class="tabs" role="group" data-sr-filters style="margin:0"></div>
      <select data-series-status-filter hidden aria-hidden="true"><option value=""></option></select>
    </div>
    <p class="hint" data-series-status aria-live="polite"></p>
    <div data-series-chapters aria-live="polite" style="display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:16px"></div>
  </section>
</section>
<section class="ft-panel ft-series-character-preparation" data-chapter-character-preparation hidden>
  <header><div><p class="eyebrow">章节角色准备</p><h2 data-character-preparation-title>补齐本章角色</h2><p class="ft-muted">这里只显示当前章节缺少的角色形态。审核完成后返回本章下一关。</p></div><button type="button" class="btn" data-character-preparation-back>返回章节</button></header>
  <div data-character-preparation-list class="ft-cards"></div>
</section>
<section class="ft-panel ft-series-chapter-detail" data-chapter-detail hidden>
  <header><p class="eyebrow">章节详情</p><h2 data-chapter-detail-title></h2><p class="ft-muted" data-chapter-detail-status></p></header>
  <section class="pv-card ft-auto-control-room" data-automatic-workbench aria-label="自动生产任务中心">
    <header><div><h2>自动制作本章</h2><p>一次启动，自动推进；遇到问题会停下并说明怎么处理。</p></div></header>
    <div style="padding:16px 24px;display:flex;flex-direction:column;gap:12px">
    <p class="ft-auto-status" data-auto-status aria-live="polite">尚未启动自动生产任务。</p>
    <div data-auto-issue hidden data-i18n-skip></div>
    <div class="ft-auto-actions"><button type="button" class="btn primary" data-auto-chapter-start>自动制作本章</button><button type="button" class="btn" data-auto-series-start>自动制作全部章节</button><button type="button" class="btn" data-auto-pause hidden>暂停</button><button type="button" class="btn" data-auto-resume hidden>继续</button><button type="button" class="btn" data-auto-retry data-auto-retry-target="" hidden>从失败节点重试</button><button type="button" class="btn" data-auto-details>查看任务详情</button></div>
    </div>
    <details class="pv-adjust"><summary>任务详情</summary><dl class="ft-auto-metrics"><div class="ft-auto-metric"><dt>任务 ID</dt><dd data-auto-task-id>未启动</dd></div><div class="ft-auto-metric"><dt>当前章节</dt><dd data-auto-current-chapter>未开始</dd></div><div class="ft-auto-metric"><dt>当前阶段</dt><dd data-auto-current-stage>等待启动</dd></div><div class="ft-auto-metric"><dt>总进度</dt><dd data-auto-progress>0 / 0</dd></div><div class="ft-auto-metric"><dt>并发数</dt><dd data-auto-concurrency>图片 2 · 配音 2</dd></div><div class="ft-auto-metric"><dt>重试数</dt><dd data-auto-retries>0</dd></div></dl><div class="ft-auto-grid"><section class="ft-auto-subpanel"><h4>失败原因与下一步</h4><p data-auto-failure>暂无失败原因。</p><p data-auto-next-action>下一步：等待任务启动。</p></section><section class="ft-auto-subpanel"><h4>阶段进度</h4><ol class="ft-auto-stage-list" data-auto-progress-stages><li>等待任务详情</li></ol></section></div><section class="ft-auto-subpanel"><h4>产物</h4><ul class="ft-auto-artifacts" data-auto-artifacts><li>任务完成后显示产物。</li></ul></section><section class="ft-auto-subpanel" data-auto-details-panel hidden><h4>任务事件与节点详情</h4><div data-auto-task-details>点击“查看任务详情”读取任务详情。</div></section></details>
  </section>
  <div class="ft-tabs" role="tablist" aria-label="章节详情" style="margin-top:16px"><button type="button" class="btn" data-chapter-tab="progress" role="tab">制作进度</button><button type="button" class="btn" data-chapter-tab="storyboard" role="tab">分镜与角色</button><button type="button" class="btn" data-chapter-tab="deliveries" role="tab">交付物</button></div>
  <article data-chapter-panel="progress"><h3>制作进度</h3><p data-chapter-progress>尚未开始。</p></article>
  <article data-chapter-panel="storyboard" hidden><h3>分镜与角色</h3><p data-chapter-storyboard>等待分镜数据。</p><details class="ft-diagnostic" data-diagnostic-actions open><summary>下一步</summary><p class="hint" data-chapter-no-manual hidden>当前没有需要你手动完成的步骤。</p><div data-chapter-review-actions class="ft-actions" hidden><button type="button" class="btn primary" data-chapter-confirm-plan>确认本章故事与分镜计划</button><button type="button" class="btn" data-chapter-create-visual>创建角色设定板</button><button type="button" class="btn" data-chapter-generate-designs>生成角色三视图</button><button type="button" class="btn" data-chapter-approve-visual>确认角色视觉设定</button><button type="button" class="btn" data-chapter-create-pages>生成本章漫画页规划</button><button type="button" class="btn" data-chapter-approve-pages>确认全部漫画页</button><button type="button" class="btn primary" data-chapter-produce>生产本章</button></div></details><p class="ft-status" data-chapter-action-status aria-live="polite"></p><div data-chapter-visual-summary></div><div data-chapter-page-summary></div><div data-chapter-role-chips class="ft-resume-list"></div></article>
  <article data-chapter-panel="deliveries" hidden><h3>交付物</h3><div data-chapter-deliveries class="ft-output-grid"><p>暂无交付物。</p></div></article>
</section>
"""


_ODYSSEY_JS = """
<script>
(function () {
  const seriesBase = '/picturebooks/fairy-tale-series';
  const setupTaskType = 'series_project_setup';
  const statusLabels = { not_started: '未开始', project_setup: '规划与项目准备', planning: '规划中', visual_setup: '待创建角色设定', waiting_character_review: '等待角色审核', waiting_storyboard_confirmation: '等待分镜确认', generating: '生成中', quality_review: '质量复核中', completed: '已完成', failed_action_required: '失败待处理' };
  const state = { seriesId: 'odyssey', chapters: [], selected: null, storyboard: null, visual: null, comicPages: [], automaticTaskId: null, automaticTask: null, automaticSubmissionInFlight: false, automaticPollTimer: null, pendingAutomaticChapterKey: null };
  const $ = selector => document.querySelector(selector);
  const esc = value => String(value == null ? '' : value).replace(/[&<>"']/g, char => ({ '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;' }[char]));
  const NON_JSON_ERROR_FALLBACK = '服务返回了无法解析的错误，请查看任务详情';
  const automaticStatusLabels = { queued: '排队中', running: '执行中', succeeded: '已完成', completed: '已完成', failed: '失败', cancelled: '已取消', paused: '已暂停', paused_by_user: '用户已暂停', paused_action_required: '等待处理', paused_quality_gate: '质量门禁暂停', paused_provider_retry_exhausted: '重试次数已用尽' };
  const chineseTextPattern = /[\u3400-\u9fff]/;
  const safeEventDetailKeys = ['event_type', 'page_no', 'attempt', 'error_code', 'current', 'total', 'retryable', 'node_key', 'node_type', 'parent_task_id', 'delivery_variant_id', 'variant_id', 'progress_current', 'progress_total'];
  function hasChineseText(value) { return chineseTextPattern.test(String(value == null ? '' : value)); }
  function displayValue(value) {
    if (value == null || value === '') return '';
    if (typeof value === 'string') return value;
    if (Array.isArray(value)) return value.map(displayValue).filter(Boolean).join('；');
    if (typeof value === 'object') {
      try { return JSON.stringify(value, null, 2); } catch (_) { return '服务端返回了无法解析的错误。'; }
    }
    return String(value);
  }
  function formatApiError(value, fallback) {
    const message = value && value.message ? value.message : value;
    const text = displayValue(message).trim();
    if (!text || /<\\/?[a-z][\\s\\S]*>/i.test(text)) return fallback || '请求失败，请稍后重试。';
    try {
      const parsed = JSON.parse(text);
      const detail = parsed && parsed.detail != null ? parsed.detail : parsed;
      const parsedText = displayValue(detail).trim();
      return hasChineseText(parsedText) ? parsedText : fallback || NON_JSON_ERROR_FALLBACK;
    } catch (_) { return hasChineseText(text) ? text : fallback || NON_JSON_ERROR_FALLBACK; }
  }
  function boundedEventText(value, limit) {
    const text = displayValue(value).trim(); const maxLength = limit || 240;
    return text.length > maxLength ? text.slice(0, maxLength) + '…' : text;
  }
  function safeEventDetails(value) {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return '';
    return Object.keys(value).filter(key => safeEventDetailKeys.includes(key)).slice(0, 8).map(key => {
      const text = boundedEventText(value[key], 160);
      return text ? key + ': ' + text : '';
    }).filter(Boolean).join(' · ');
  }
  function automaticEventMarkup(event) {
    const stage = boundedEventText(event.stage || event.node_type || '未知阶段', 80);
    const level = boundedEventText(event.level || 'info', 32);
    const message = boundedEventText(event.message || '无消息', 240);
    const details = safeEventDetails(event.details);
    return '<li><strong>' + esc(stage) + '</strong> · <span>' + esc(level) + '</span><p>' + esc(message) + '</p>' + (details ? '<pre>' + esc(details) + '</pre>' : '') + '</li>';
  }
  const api = async (url, options) => {
    const response = await fetch(url, options);
    const responseText = await response.text();
    let data; let parsedResponse = true;
    try { data = responseText ? JSON.parse(responseText) : {}; } catch (_) { parsedResponse = false; data = { detail: responseText }; }
    if (!response.ok) {
      const detail = data.detail;
      const fallback = parsedResponse ? '自动生产任务处理失败，请稍后重试。' : NON_JSON_ERROR_FALLBACK;
      throw new Error(formatApiError(detail, fallback));
    }
    return data;
  };
  const stageTab = target => target && target.stage === 'delivery' ? 'deliveries' : target && ['storyboard', 'visual_setup'].includes(target.stage) ? 'storyboard' : target && target.stage === 'character_preparation' ? 'progress' : 'progress';
  const actionPriority = { failed_action_required: 0, project_setup: 1, planning: 2, visual_setup: 3, waiting_character_review: 4, waiting_storyboard_confirmation: 5, generating: 6, quality_review: 7, not_started: 8, completed: 9 };
  function showSeries(show) { const top = document.querySelector('.top-context'); if (top) top.hidden = show; $('[data-series-overview]').hidden = !show; document.querySelectorAll('[data-state]').forEach(panel => { if (show) panel.hidden = true; }); }
  function renderRoleChips(roles) { return (roles || []).map(role => '<span class="status-chip">' + esc(role.character_id || role.name_zh || role) + (role.form_key ? ' · ' + esc(role.form_key) : '') + '</span>').join('') || '<span class="ft-muted">暂无角色记录</span>'; }
  function defaultTab(chapter) { if (chapter.status === 'completed') return 'deliveries'; if (chapter.status === 'waiting_storyboard_confirmation') return 'storyboard'; return stageTab(chapter.target); }
  const P = window.PV, L = P.L;
  const SR_GROUP = { completed: 'done', generating: 'running', quality_review: 'running', project_setup: 'running', planning: 'running',
    failed_action_required: 'attention', waiting_character_review: 'attention', waiting_storyboard_confirmation: 'attention', visual_setup: 'attention', not_started: 'new' };
  const SR_STATE = { done: 'done', running: 'running', attention: 'attention', new: '' };
  const SR_TEXT = {
    completed: [['双语视频和字幕已就绪。', 'Both videos and subtitles are ready.'], ['查看与下载', 'Watch & download']],
    generating: [['正在制作，可打开查看进度。', 'In production; open it to follow along.'], ['打开', 'Open']],
    quality_review: [['正在做最后的质量检查。', 'Running the final quality checks.'], ['打开', 'Open']],
    project_setup: [['正在规划本章故事与项目。', 'Planning the chapter.'], ['打开', 'Open']],
    planning: [['正在规划本章分镜。', 'Planning the storyboard.'], ['打开', 'Open']],
    waiting_character_review: [['有角色设定图等你审核，审核后本章会继续。', 'A character sheet is waiting for your review.'], ['审核角色', 'Review characters']],
    visual_setup: [['需要为本章准备角色设定图。', 'Character sheets need to be prepared.'], ['准备角色', 'Prepare characters']],
    waiting_storyboard_confirmation: [['分镜已生成，等你确认。', 'The storyboard is ready for your check.'], ['确认分镜', 'Check storyboard']],
    failed_action_required: [['制作停下了，需要你处理。', 'Production stopped and needs you.'], ['处理问题', 'Fix it']],
    not_started: [['可以开始制作。', 'Ready to start.'], ['开始制作', 'Start chapter']],
  };
  state.filter = 'all';
  [['[data-series-back]', '童话工作室', 'Fairy-tale studio'], ['[data-sr-crumb]', '奥德赛', 'The Odyssey'], ['[data-sr-title]', '奥德赛', 'The Odyssey'],
   ['[data-sr-desc]', '12 章，同一套画风和角色。每章是一次独立制作，可单章开始，也可让剩余章节按顺序自动制作。', '12 chapters, one look and one cast. Start any chapter, or let the remaining ones run in order.'],
   ['[data-sr-progress-k]', '系列进度', 'Series progress'], ['[data-sr-chapters-title]', '章节', 'Chapters']
  ].forEach(row => { const el = $(row[0]); if (el) el.textContent = L(row[1], row[2]); });
  function chapterNext(chapter) {
    if (chapter.missing_forms && chapter.missing_forms.length && chapter.status !== 'completed') {
      return [L('缺少 ' + chapter.missing_forms.length + ' 个角色造型，开始后会先生成设定图。', chapter.missing_forms.length + ' character look(s) missing; they are designed first.'), (SR_TEXT[chapter.status] || SR_TEXT.not_started)[1]];
    }
    const text = SR_TEXT[chapter.status] || [[chapter.status, chapter.status], ['打开', 'Open']];
    return [L(text[0][0], text[0][1]), text[1]];
  }
  function renderChapter(chapter) {
    const group = SR_GROUP[chapter.status] || 'new';
    const next = chapterNext(chapter);
    const title = window.localizedTitle(chapter.title_zh, chapter.title_en);
    const strip = { done: 'var(--success)', running: 'var(--info)', attention: 'var(--warning)', new: 'var(--border)' }[group];
    const primary = group === 'attention';
    const action = chapter.production_task_id && (group === 'done' || group === 'running' || chapter.status === 'failed_action_required')
      ? '<a class="btn sm' + (primary ? ' primary' : '') + '" href="/picturebooks/productions/' + esc(chapter.production_task_id) + '/view">' + esc(L(next[1][0], next[1][1])) + '</a>'
      : '<button type="button" class="btn sm' + (primary ? ' primary' : '') + '" data-chapter-continue data-chapter-key="' + esc(chapter.chapter_key) + '">' + esc(L(next[1][0], next[1][1])) + '</button>';
    const badge = SR_STATE[group] ? P.badge(SR_STATE[group]) : '<span class="pv-badge">' + esc(L('未开始', 'Not started')) + '</span>';
    return '<article class="pv-card" data-series-chapter="' + esc(chapter.chapter_key) + '" style="display:flex;flex-direction:column' + (primary ? ';border-color:#f0d6b4' : '') + '">' +
      '<div style="height:4px;background:' + strip + '"></div>' +
      '<div style="padding:14px 16px 16px;display:flex;flex-direction:column;gap:6px;flex:1">' +
        '<span style="display:flex;justify-content:space-between;gap:8px;align-items:center">' + badge + '</span>' +
        '<small style="color:var(--ink-subtle)">' + esc(L('第 ' + String(chapter.chapter_no).padStart(2, '0') + ' 章', 'Chapter ' + String(chapter.chapter_no).padStart(2, '0'))) + (chapter.last_activity_at ? ' · ' + esc(P.ago(chapter.last_activity_at)) : '') + '</small>' +
        '<h3 style="margin:0;font:600 15px/22px var(--font-sans)">' + esc(title) + '</h3>' +
        '<p style="margin:0;font-size:13px;line-height:20px;color:var(--ink-muted);flex:1">' + esc(next[0]) + '</p>' +
        '<span style="margin-top:6px">' + action + '</span>' +
      '</div></article>';
  }
  function renderOverview(data) {
    state.allChapters = [...(data.chapters || [])].sort((a, b) => Number(a.chapter_no || 0) - Number(b.chapter_no || 0));
    state.chapters = state.allChapters;
    const counts = { done: 0, running: 0, attention: 0, new: 0 };
    state.allChapters.forEach(c => { counts[SR_GROUP[c.status] || 'new'] += 1; });
    $('[data-sr-segments]').innerHTML = state.allChapters.map(c => '<span data-status="' + ({ done: 'done', running: 'active', attention: 'attention', new: 'waiting' }[SR_GROUP[c.status] || 'new']) + '" style="height:8px"></span>').join('');
    $('[data-sr-progress]').textContent = L('已完成 ' + counts.done + ' 章 · 制作中 ' + counts.running + ' 章 · 待处理 ' + counts.attention + ' 章 · 未开始 ' + counts.new + ' 章',
      counts.done + ' done · ' + counts.running + ' in progress · ' + counts.attention + ' need you · ' + counts.new + ' not started');
    const waiting = state.allChapters.find(c => SR_GROUP[c.status] === 'attention');
    const callout = $('[data-sr-callout]'); callout.hidden = !waiting;
    if (waiting) {
      const next = chapterNext(waiting);
      callout.innerHTML = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="var(--warning)" stroke-width="2" stroke-linecap="round" aria-hidden="true" style="flex:none;margin-top:2px"><circle cx="12" cy="12" r="9"></circle><path d="M12 7v6M12 16.5v.5"></path></svg>' +
        '<div style="display:flex;flex-direction:column;gap:6px"><span><strong>' + esc(L('第 ' + waiting.chapter_no + ' 章需要你处理。', 'Chapter ' + waiting.chapter_no + ' needs you.')) + '</strong> ' + esc(next[0]) + '</span>' +
        '<span><button type="button" class="btn sm" data-chapter-continue data-chapter-key="' + esc(waiting.chapter_key) + '">' + esc(L(next[1][0], next[1][1])) + '</button></span></div>';
    }
    const rest = counts.new + counts.attention;
    const make = $('[data-sr-make-rest]'); make.hidden = !rest || counts.running > 0;
    make.textContent = L('自动制作剩余 ' + rest + ' 章', 'Make the remaining ' + rest + ' chapters');
    const roles = {};
    state.allChapters.forEach(c => (c.required_roles || []).forEach(r => { const id = r.character_id || r; roles[id] = roles[id] || { id: id, missing: false }; }));
    state.allChapters.forEach(c => (c.missing_forms || []).forEach(m => { if (roles[m.character_id]) roles[m.character_id].missing = true; }));
    const roleList = Object.values(roles).slice(0, 14);
    const NAMES = { odysseus: '奥德修斯', penelope: '佩涅洛佩', telemachus: '忒勒马科斯', athena: '雅典娜', aeolus: '埃俄罗斯', laestrygonian: '巨人族', cyclops: '独眼巨人',
      circe: '喀耳刻', teiresias: '忒瑞西阿斯', sirens: '塞壬', scylla: '斯库拉', helios: '赫利俄斯', calypso: '卡吕普索' };
    const roleName = id => P.en ? String(id).replace(/(^|_)(\\w)/g, (m, sep, c) => (sep ? ' ' : '') + c.toUpperCase()) : (NAMES[id] || id);
    $('[data-sr-cast]').innerHTML = '<p class="pv-k">' + esc(L('共用角色', 'Shared cast')) + '</p>' + (roleList.map(r => '<span style="display:flex;flex-direction:column;font-size:13px;line-height:18px"><strong style="font-weight:500;color:var(--ink)">' + esc(roleName(r.id)) + '</strong><small style="color:' + (r.missing ? 'var(--warning)' : 'var(--success)') + '">' + esc(r.missing ? L('有造型待准备', 'Looks to prepare') : L('已就绪', 'Ready')) + '</small></span>').join('') || '<small>' + esc(L('暂无角色记录', 'No characters yet')) + '</small>');
    renderChapterGrid();
  }
  function renderChapterGrid() {
    const items = [['all', '全部', 'All'], ['attention', '待处理', 'Needs you'], ['running', '制作中', 'In progress'], ['done', '已完成', 'Done']];
    $('[data-sr-filters]').innerHTML = items.map(i => '<button type="button" class="tab" aria-selected="' + (state.filter === i[0]) + '" data-sr-filter="' + i[0] + '">' + esc(L(i[1], i[2])) + '</button>').join('');
    const visible = (state.allChapters || []).filter(c => state.filter === 'all' || (SR_GROUP[c.status] || 'new') === state.filter);
    $('[data-series-chapters]').innerHTML = visible.map(renderChapter).join('') || '<p class="pv-empty">' + esc(L('没有符合条件的章节。', 'No chapters match.')) + '</p>';
  }
  function loadSeriesOverview() {
    api(seriesBase + '/' + encodeURIComponent(state.seriesId) + '/overview').then(data => { renderOverview(data); restoreAutomaticTaskFromUrl(); }).catch(error => { $('[data-series-status]').textContent = formatApiError(error, '系列总览加载失败，请稍后重试。'); });
  }
  $('[data-series-overview]').addEventListener('click', event => {
    const filterButton = event.target.closest('[data-sr-filter]');
    if (filterButton) { state.filter = filterButton.dataset.srFilter; renderChapterGrid(); return; }
    const cont = event.target.closest('[data-chapter-continue]');
    if (cont) continueChapter(cont.dataset.chapterKey);
  });
  $('[data-sr-make-rest]').addEventListener('click', event => {
    const first = (state.allChapters || []).find(c => ['not_started', 'failed_action_required', 'waiting_character_review', 'waiting_storyboard_confirmation', 'visual_setup'].includes(c.status));
    if (!first) return;
    state.selected = first;
    submitAutomaticProduction('full_series', event.currentTarget);
    showChapterDetail(first, 'progress');
  });
  function setSeriesStatus(message, kind) {
    const node = $('[data-series-status]');
    if (!node) return;
    node.textContent = message || '';
    node.dataset.kind = kind || '';
  }
  function setChapterTab(tab) {
    document.querySelectorAll('[data-chapter-tab]').forEach(button => button.setAttribute('aria-selected', String(button.dataset.chapterTab === tab)));
    document.querySelectorAll('[data-chapter-panel]').forEach(panel => { panel.hidden = panel.dataset.chapterPanel !== tab; });
  }
  function chapterActionStatus(message, kind) {
    const node = $('[data-chapter-action-status]');
    if (!node) return;
    node.textContent = message || '';
    node.dataset.kind = kind || '';
  }
  function setActionBusy(button, busy) {
    if (!button) return;
    button.disabled = Boolean(busy);
    if (busy) button.dataset.previousLabel = button.textContent;
    button.textContent = busy ? '处理中…' : (button.dataset.previousLabel || button.textContent);
  }
  const automaticStageLabels = { validating: '校验', planning_story: '故事规划', story_quality_gate: '故事门禁', planning_storyboard: '分镜规划', storyboard_quality_gate: '分镜门禁', preparing_characters: '角色准备', character_quality_gate: '角色门禁', planning_comic_pages: '漫画页规划', comic_page_quality_gate: '漫画页门禁', generating_images: '生成图片', generating_tts: '生成配音', composing_video: '合成视频', delivering: '交付', completed: '已完成' };
  const automaticTerminalStatuses = ['succeeded', 'completed', 'failed', 'cancelled'];
  function automaticTaskDetailsUrl(taskId) { return '/picturebooks/fairy-tale-automatic-production/' + encodeURIComponent(taskId); }
  function automaticRetryTarget(task) {
    const automation = task.automation || {};
    const target = (automation.recovery_targets || task.recovery_targets || [])[0];
    if (target) return target.node_id || target.resume_target || target.node_key || '';
    const retryable = task.retryable_node_ids || (task.retries || {}).retryable_node_ids || [];
    if (retryable.length) return retryable[0];
    const failed = (task.nodes || []).find(node => ['failed', 'retryable_failed', 'blocked'].includes(node.status));
    return failed ? (failed.node_key || failed.node_id || '') : '';
  }
  function persistAutomaticTaskUrl(taskId, chapterKey) {
    const params = new URLSearchParams(window.location.search);
    params.set('series', state.seriesId); if (chapterKey) params.set('chapter', chapterKey); if (taskId) params.set('task', taskId);
    history.replaceState({}, '', window.location.pathname + '?' + params.toString());
  }
  function setAutomaticStatus(message, kind) {
    const node = $('[data-auto-status]'); if (!node) return;
    node.textContent = formatApiError(message, '自动生产任务处理失败，请稍后重试。'); node.dataset.kind = kind || '';
  }
  function submitAutomaticProduction(scope, button) {
    const chapterKey = state.selected && state.selected.chapter_key;
    if (state.automaticSubmissionInFlight || !chapterKey || (state.automaticTaskId && state.automaticTask && !automaticTerminalStatuses.includes(state.automaticTask.status))) return;
    state.automaticSubmissionInFlight = true; button.disabled = true; button.dataset.previousLabel = button.textContent; button.textContent = '正在启动…';
    const url = scope === 'full_series'
      ? seriesBase + '/' + encodeURIComponent(state.seriesId) + '/automatic-production'
      : seriesBase + '/' + encodeURIComponent(state.seriesId) + '/chapters/' + encodeURIComponent(chapterKey) + '/automatic-production';
    const body = { config: { concurrency: { image: 2, tts: 2 }, retry_limit: 3 } };
    if (scope === 'full_series') body.chapter_key = chapterKey;
    api(url, { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body) }).then(data => {
      state.automaticTaskId = data.task_id; state.automaticTask = data; persistAutomaticTaskUrl(data.task_id, chapterKey);
      setAutomaticStatus('任务已提交：' + data.task_id, 'success'); renderAutomaticTask(data); pollAutomaticTask();
    }).catch(error => {
      setAutomaticStatus(formatApiError(error, '自动生产任务提交失败，请稍后重试。'), 'error');
      button.disabled = false; button.textContent = button.dataset.previousLabel || '自动生产';
    }).finally(() => { state.automaticSubmissionInFlight = false; });
  }
  function renderAutomaticTask(task) {
    task = task || {}; state.automaticTask = task; if (task.task_id) state.automaticTaskId = task.task_id;
    const status = task.status || task.persisted_status || 'queued'; const counts = task.counts || {};
    const currentChapter = task.current_chapter || task.chapter_key || (task.automation || {}).chapter_cursor || '未开始';
    const currentStage = task.current_stage || task.stage || '等待启动'; const total = counts.total || 0; const succeeded = counts.succeeded || 0;
    const concurrency = task.concurrency || ((task.automation || {}).concurrency) || (((task.input_payload || {}).automation_snapshot || {}).concurrency) || { image: 2, tts: 2 };
    const retries = task.retries || { count: task.retry_count || 0 }; const failure = task.failure_message || task.error_message || displayValue(task.failure_details || task.error_payload || '暂无失败原因。');
    const nextAction = task.next_action || '等待任务执行。'; const artifacts = task.artifact_summary || task.artifacts || [];
    $('[data-auto-task-id]').textContent = task.task_id || state.automaticTaskId || '未启动'; $('[data-auto-current-chapter]').textContent = displayValue(currentChapter);
    $('[data-auto-current-stage]').textContent = automaticStageLabels[currentStage] || displayValue(currentStage); $('[data-auto-progress]').textContent = succeeded + ' / ' + total;
    $('[data-auto-concurrency]').textContent = '图片 ' + (concurrency.image || concurrency.images || 2) + ' · 配音 ' + (concurrency.tts || concurrency.audio || 2);
    $('[data-auto-retries]').textContent = displayValue(retries.count == null ? retries : retries.count) || '0'; $('[data-auto-failure]').textContent = formatApiError(failure, '暂无失败原因。');
    $('[data-auto-next-action]').textContent = '下一步：' + formatApiError(nextAction, '等待任务执行。');
    const stageHost = $('[data-auto-progress-stages]'); const nodes = task.node_summary || task.nodes || [];
    stageHost.innerHTML = nodes.length ? nodes.map(node => '<li data-active="' + String(node.node_type === currentStage || node.stage === currentStage) + '">' + esc(automaticStageLabels[node.node_type || node.stage] || node.node_type || node.stage || node.node_key || '') + '</li>').join('') : '<li data-active="true">' + esc(automaticStageLabels[currentStage] || currentStage) + '</li>';
    const artifactHost = $('[data-auto-artifacts]'); artifactHost.innerHTML = artifacts.length ? artifacts.map(item => '<li>' + esc(displayValue(item.path || item.url || item.artifact_id || item)) + '</li>').join('') : '<li>暂无已记录产物。</li>';
    const events = Array.isArray(task.events) ? task.events.slice(-20) : [];
    const eventMarkup = events.length ? '<h4>最近事件</h4><ol class="ft-detail-list">' + events.map(automaticEventMarkup).join('') + '</ol>' : '<p>暂无事件详情。</p>';
    const readableStatus = automaticStatusLabels[status] || '未知状态';
    const detailHost = $('[data-auto-task-details]'); detailHost.innerHTML = '<p>状态：' + esc(readableStatus) + ' · 节点 ' + nodes.length + ' · 事件 ' + events.length + '</p>' + eventMarkup + (nodes.length ? '<h4>节点详情</h4><ul class="ft-detail-list">' + nodes.map(node => '<li>' + esc(displayValue(node.node_key || node.node_id || '节点')) + ' · ' + esc(automaticStatusLabels[node.status] || '未知状态') + '</li>').join('') + '</ul>' : '');
    setAutomaticStatus('任务 ' + (task.task_id || state.automaticTaskId || '') + ' · ' + (automaticStageLabels[currentStage] || currentStage) + ' · ' + readableStatus, status === 'failed' ? 'error' : status === 'completed' || status === 'succeeded' ? 'success' : '');
    renderAutomaticIssue(task);
    renderAutomaticControls(task);
  }
  function renderAutomaticIssue(task) {
    const box = $('[data-auto-issue]'); if (!box) return;
    const issue = task.issue; box.hidden = !issue;
    if (!issue) { box.innerHTML = ''; return; }
    const P = window.PV, L = P.L;
    box.innerHTML = '<div style="padding:12px 16px;border-radius:8px;background:var(--warning-soft);border:1px solid #f0d6b4;display:flex;flex-direction:column;gap:6px">' +
      '<strong>' + esc(P.issueTitle(issue)) + '</strong><span style="color:var(--ink-muted)">' + esc(L(issue.explanation, issue.explanation_en)) + '</span>' +
      '<span style="font-size:13px">' + esc(L('怎么处理：', 'What to do: ') + P.issueSteps(issue).join(' ')) + '</span>' +
      (issue.settings_link ? '<span><a href="/settings/models/view">' + esc(L('打开模型设置', 'Open model settings')) + '</a></span>' : '') + '</div>';
  }
  function renderAutomaticControls(task) {
    const status = task.status || task.persisted_status || 'queued'; const active = Boolean(state.automaticTaskId) && !automaticTerminalStatuses.includes(status);
    const paused = ['paused', 'paused_by_user', 'paused_action_required', 'paused_quality_gate', 'paused_provider_retry_exhausted'].includes(status);
    const retryTarget = automaticRetryTarget(task);
    $('[data-auto-chapter-start]').disabled = active || state.automaticSubmissionInFlight; $('[data-auto-series-start]').disabled = active || state.automaticSubmissionInFlight;
    $('[data-auto-pause]').hidden = !active || paused; $('[data-auto-resume]').hidden = !paused; $('[data-auto-retry]').hidden = !retryTarget;
    $('[data-auto-retry]').dataset.autoRetryTarget = retryTarget; $('[data-auto-details]').disabled = !state.automaticTaskId;
  }
  function scheduleAutomaticPoll(task) {
    if (state.automaticPollTimer) clearTimeout(state.automaticPollTimer);
    const status = task.status || task.persisted_status || '';
    if (state.automaticTaskId && !automaticTerminalStatuses.includes(status) && !status.startsWith('paused')) state.automaticPollTimer = setTimeout(pollAutomaticTask, 1800);
  }
  function pollAutomaticTask() {
    if (!state.automaticTaskId) return;
    api(automaticTaskDetailsUrl(state.automaticTaskId)).then(data => { renderAutomaticTask(data); scheduleAutomaticPoll(data); }).catch(error => setAutomaticStatus(formatApiError(error, '读取自动生产任务失败，请稍后刷新。'), 'error'));
  }
  function loadAutomaticTask(taskId) {
    if (!taskId) return Promise.resolve();
    state.automaticTaskId = taskId;
    return api(automaticTaskDetailsUrl(taskId)).then(data => { renderAutomaticTask(data); scheduleAutomaticPoll(data); return data; }).catch(error => { setAutomaticStatus(formatApiError(error, '读取自动生产任务失败，请稍后刷新。'), 'error'); });
  }
  function restoreAutomaticTaskFromUrl() {
    const params = new URLSearchParams(window.location.search); const taskId = params.get('task'); const chapterKey = params.get('chapter');
    if (!taskId) return;
    state.pendingAutomaticChapterKey = chapterKey; state.automaticTaskId = taskId;
    const chapter = state.chapters.find(item => item.chapter_key === chapterKey);
    if (chapter) return showChapterDetail(chapter, 'progress');
    loadAutomaticTask(taskId);
  }
  function automaticControl(action, resumeTarget) {
    if (!state.automaticTaskId) return;
    const button = action === 'pause' ? $('[data-auto-pause]') : action === 'resume' ? $('[data-auto-resume]') : $('[data-auto-retry]'); setActionBusy(button, true);
    const controlPaths = { pause: '/pause', resume: '/resume', retry: '/retry' }; const options = { method: 'POST', headers: {'Content-Type':'application/json'} }; if (action === 'retry') options.body = JSON.stringify({ resume_target: resumeTarget || button.dataset.autoRetryTarget });
    api(automaticTaskDetailsUrl(state.automaticTaskId) + controlPaths[action], options).then(data => { renderAutomaticTask(data); scheduleAutomaticPoll(data); }).catch(error => setAutomaticStatus(formatApiError(error, '自动生产任务控制失败，请稍后重试。'), 'error')).finally(() => setActionBusy(button, false));
  }
  function toggleAutomaticDetails() {
    const panel = $('[data-auto-details-panel]'); panel.hidden = !panel.hidden;
    if (!panel.hidden && state.automaticTaskId) loadAutomaticTask(state.automaticTaskId);
  }
  function selectedTarget() { return (state.selected && state.selected.target) || {}; }
  function updateChapterActions() {
    const data = state.storyboard || {};
    const target = selectedTarget();
    const actions = $('[data-chapter-review-actions]');
    if (!actions) return;
    actions.hidden = !data.ready;
    const confirmed = data.status === 'confirmed' || target.stage === 'character_preparation' || target.stage === 'production';
    const visualId = state.visual && state.visual.visual_version_id || target.visual_version_id || '';
    const approved = state.visual && state.visual.status === 'approved';
    const missingForms = target.missing_forms || [];
    const needsSupplement = target.stage === 'character_preparation' && approved && missingForms.length > 0;
    const missingAssets = state.visual && (state.visual.character_sheets || [])
      .filter(sheet => sheet.is_recurring && !((sheet.asset_ids || {}).sheet) && !Object.keys(sheet.asset_ids || {}).some(key => ['front', 'side', 'back'].includes(key)))
      .map(sheet => sheet.character_id + '/' + sheet.form_key) || [];
    const canBindSupplement = target.stage === 'character_preparation' && approved && visualId !== target.visual_version_id && missingAssets.length === 0;
    const pagesReady = state.comicPages.length > 0;
    $('[data-chapter-confirm-plan]').disabled = confirmed;
    $('[data-chapter-create-visual]').disabled = !confirmed || (Boolean(visualId) && !needsSupplement);
    $('[data-chapter-create-visual]').textContent = needsSupplement ? '创建补充角色设定板' : '创建角色设定板';
    $('[data-chapter-generate-designs]').disabled = !visualId || approved;
    $('[data-chapter-approve-visual]').disabled = !visualId || (!canBindSupplement && (approved || missingAssets.length > 0));
    $('[data-chapter-approve-visual]').textContent = canBindSupplement ? '绑定补充角色设定' : '确认角色视觉设定';
    $('[data-chapter-create-pages]').disabled = !approved;
    $('[data-chapter-approve-pages]').disabled = !pagesReady || state.comicPages.every(item => item.status === 'confirmed');
    $('[data-chapter-produce]').disabled = !approved || !pagesReady || !state.comicPages.every(item => item.status === 'confirmed');
    // Show only the steps that can be done now: the next one, not a wall of disabled buttons.
    const buttons = Array.from(actions.querySelectorAll('button'));
    buttons.forEach(button => { button.hidden = button.disabled; });
    const none = $('[data-chapter-no-manual]'); if (none) none.hidden = buttons.some(button => !button.hidden);
  }
  function renderVisualSummary() {
    const node = $('[data-chapter-visual-summary]');
    if (!node) return;
    if (!state.visual) { node.innerHTML = '<p class="ft-muted">尚未创建角色设定板。</p>'; return; }
    const sheets = (state.visual.character_sheets || []).map(sheet => {
      const hasAsset = Boolean((sheet.asset_ids || {}).sheet) || ['front', 'side', 'back'].every(key => (sheet.asset_ids || {})[key]);
      return '<span class="status-chip">' + esc(sheet.character_id) + '/' + esc(sheet.form_key) + ' · ' + esc(sheet.status) + (hasAsset ? '' : ' · 缺少三视图资产') + '</span>';
    }).join('');
    node.innerHTML = '<p><strong>角色设定板：</strong>' + esc(state.visual.status || '未确认') + ' ' + sheets + '</p>';
  }
  function renderPageSummary() {
    const node = $('[data-chapter-page-summary]');
    if (!node) return;
    if (!state.comicPages.length) { node.innerHTML = '<p class="ft-muted">尚未生成漫画页规划。</p>'; return; }
    node.innerHTML = '<p><strong>漫画页规划：</strong>' + state.comicPages.length + ' 页，已确认 ' + state.comicPages.filter(item => item.status === 'confirmed').length + ' 页</p>';
  }
  function loadVisualAndPages() {
    const target = selectedTarget();
    if (!target.project_id) return;
    api('/picturebooks/' + encodeURIComponent(target.project_id) + '/visual-versions').then(data => {
      const versions = data.visual_versions || [];
      const missingForms = target.missing_forms || [];
      const pendingSupplement = target.stage === 'character_preparation' && versions.find(item =>
        item.visual_version_id !== target.visual_version_id && ['draft', 'approved'].includes(item.status) && missingForms.length > 0 && missingForms.every(required =>
          (item.character_sheets || []).some(sheet => sheet.character_id === required.character_id && sheet.form_key === required.form_key)
        )
      );
      state.visual = pendingSupplement || versions.find(item => item.visual_version_id === target.visual_version_id) || versions[0] || null;
      if (pendingSupplement) target.pending_visual_version_id = pendingSupplement.visual_version_id;
      renderVisualSummary();
      if (!state.visual) { updateChapterActions(); return; }
      return api('/picturebooks/' + encodeURIComponent(target.project_id) + '/comic-pages?visual_version_id=' + encodeURIComponent(state.visual.visual_version_id));
    }).then(data => {
      if (data) state.comicPages = data.comic_pages || [];
      renderPageSummary();
      updateChapterActions();
    }).catch(error => chapterActionStatus(formatApiError(error, '读取角色或漫画页状态失败。'), 'error'));
  }
  function confirmChapterPlan() {
    const target = selectedTarget();
    if (!target.project_id || !state.storyboard || !state.storyboard.adaptation_id || !state.storyboard.plan_hash) return chapterActionStatus('缺少最新计划标识，请刷新章节后重试。', 'error');
    const button = $('[data-chapter-confirm-plan]'); setActionBusy(button, true);
    api('/picturebooks/' + encodeURIComponent(target.project_id) + '/storyboard/accept', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ adaptation_id: state.storyboard.adaptation_id, plan_hash: state.storyboard.plan_hash }) }).then(() => {
      state.storyboard.status = 'confirmed';
      state.selected.target = Object.assign({}, target, { stage: 'character_preparation' });
      chapterActionStatus('本章故事与分镜计划已确认，可以创建角色设定板。', 'success');
      updateChapterActions();
    }).catch(error => chapterActionStatus(formatApiError(error, '确认计划失败。'), 'error')).finally(() => setActionBusy(button, false));
  }
  function createVisualVersion() {
    const target = selectedTarget();
    const button = $('[data-chapter-create-visual]'); setActionBusy(button, true);
    api('/picturebooks/' + encodeURIComponent(target.project_id) + '/visual-versions', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ adaptation_id: state.storyboard.adaptation_id, style_preset: 'european_fairy_tale_comic_v1', required_forms: target.missing_forms || [] }) }).then(data => {
      state.visual = data.visual_version;
      state.selected.target.visual_version_id = state.visual.visual_version_id;
      renderVisualSummary();
      chapterActionStatus('角色设定板已创建，可以生成角色三视图。', 'success');
      updateChapterActions();
    }).catch(error => chapterActionStatus(formatApiError(error, '创建角色设定板失败。'), 'error')).finally(() => setActionBusy(button, false));
  }
  function generateDesigns() {
    const target = selectedTarget();
    const button = $('[data-chapter-generate-designs]'); setActionBusy(button, true);
    api('/workbench/tasks/fairy-tale-character-designs', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ project_id: target.project_id, adaptation_id: state.storyboard.adaptation_id, visual_version_id: state.visual.visual_version_id, character_ids: (target.missing_forms || []).map(item => item.character_id), sheet_ids: [], regenerate: false }) }).then(data => chapterActionStatus('角色三视图任务已提交：' + (data.task_id || '请到任务中心查看'), 'success')).catch(error => chapterActionStatus(formatApiError(error, '生成角色三视图失败。'), 'error')).finally(() => setActionBusy(button, false));
  }
  function approveVisual() {
    const target = selectedTarget();
    const button = $('[data-chapter-approve-visual]'); setActionBusy(button, true);
    const bindVisual = () => api(seriesBase + '/' + encodeURIComponent(state.seriesId) + '/chapters/' + encodeURIComponent(state.selected.chapter_key) + '/visual-version', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ visual_version_id: state.visual.visual_version_id }) }).then(() => {
      state.selected.target.visual_version_id = state.visual.visual_version_id;
      state.selected.target.stage = 'production';
      chapterActionStatus('角色设定已确认并绑定本章，可以生成漫画页规划。', 'success');
    });
    const approval = state.visual.status === 'approved'
      ? Promise.resolve({ visual_version: state.visual })
      : api('/picturebooks/' + encodeURIComponent(target.project_id) + '/visual-versions/' + encodeURIComponent(state.visual.visual_version_id) + '/approve', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ adaptation_id: state.storyboard.adaptation_id }) });
    approval.then(data => {
      state.visual = data.visual_version;
      renderVisualSummary();
      return target.stage === 'character_preparation' ? bindVisual() : chapterActionStatus('角色视觉设定已确认，可以生成漫画页规划。', 'success');
    }).then(() => updateChapterActions()).catch(error => chapterActionStatus(formatApiError(error, '确认角色视觉设定失败。'), 'error')).finally(() => setActionBusy(button, false));
  }
  function createComicPages() {
    const target = selectedTarget();
    const button = $('[data-chapter-create-pages]'); setActionBusy(button, true);
    api('/picturebooks/' + encodeURIComponent(target.project_id) + '/comic-page-plan', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ adaptation_id: state.storyboard.adaptation_id, visual_version_id: state.visual.visual_version_id }) }).then(data => {
      state.comicPages = data.comic_pages || [];
      renderPageSummary();
      chapterActionStatus('漫画页规划已生成，请确认全部漫画页后生产。', 'success');
      updateChapterActions();
    }).catch(error => chapterActionStatus(formatApiError(error, '生成漫画页规划失败。'), 'error')).finally(() => setActionBusy(button, false));
  }
  async function approveComicPages() {
    const target = selectedTarget();
    const button = $('[data-chapter-approve-pages]'); setActionBusy(button, true);
    try {
      for (const page of state.comicPages.filter(item => item.status !== 'confirmed')) {
        await api('/picturebooks/' + encodeURIComponent(target.project_id) + '/comic-pages/' + encodeURIComponent(page.comic_page_id) + '/approve', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ adaptation_id: state.storyboard.adaptation_id, visual_version_id: state.visual.visual_version_id }) });
      }
      state.comicPages = state.comicPages.map(item => Object.assign({}, item, { status: 'confirmed' }));
      renderPageSummary();
      chapterActionStatus('全部漫画页已确认，可以生产本章。', 'success');
      updateChapterActions();
    } catch (error) { chapterActionStatus(formatApiError(error, '确认漫画页失败。'), 'error'); }
    finally { setActionBusy(button, false); }
  }
  function showChapterDetail(chapter, tab) {
    state.selected = chapter;
    if (!state.automaticTaskId || (state.pendingAutomaticChapterKey && state.pendingAutomaticChapterKey !== chapter.chapter_key)) { state.automaticTaskId = null; state.automaticTask = null; renderAutomaticTask({}); }
    state.pendingAutomaticChapterKey = chapter.chapter_key;
    $('[data-chapter-detail]').hidden = false; $('[data-series-overview]').hidden = true; $('[data-chapter-character-preparation]').hidden = true;
    $('[data-chapter-detail-title]').textContent = '第 ' + chapter.chapter_no + ' 章 · ' + chapter.title_zh;
    $('[data-chapter-detail-status]').textContent = statusLabels[chapter.status] || chapter.status;
    $('[data-chapter-progress]').textContent = chapter.recent_activity && chapter.recent_activity.status ? '当前状态：' + (statusLabels[chapter.recent_activity.status] || chapter.recent_activity.status) + (chapter.task_id ? ' · 任务中心：' + chapter.task_id : '') + (chapter.next_action ? ' · 下一步：' + chapter.next_action : '') : '尚未开始。';
    $('[data-chapter-role-chips]').innerHTML = renderRoleChips(chapter.required_roles);
    state.storyboard = null; state.visual = null; state.comicPages = [];
    renderVisualSummary(); renderPageSummary(); updateChapterActions();
    setChapterTab(tab || defaultTab(chapter));
    loadChapterStoryboard(chapter.chapter_key);
    if (state.automaticTaskId) loadAutomaticTask(state.automaticTaskId);
  }
  function loadChapterStoryboard(chapterKey) {
    const node = $('[data-chapter-storyboard]');
    node.textContent = '正在读取故事规划与分镜…';
    api(seriesBase + '/' + encodeURIComponent(state.seriesId) + '/chapters/' + encodeURIComponent(chapterKey) + '/storyboard').then(data => {
      state.storyboard = data;
      if (!data.ready) { node.textContent = data.message || '尚未生成本章故事规划。'; updateChapterActions(); return; }
      const storyMap = (data.story_map || []).map(item => '<li><strong>' + esc(item.title || item.summary || item.beat_id || '') + '</strong><span>' + esc(item.summary || item.action || '') + '</span></li>').join('');
      const episodes = (data.episodes || []).map(episode => {
        const frames = (episode.frames || []).map(frame => '<li><strong>分镜 ' + esc(frame.frame_no) + '</strong><span>' + esc(frame.narration || frame.visual_action || '') + '</span></li>').join('');
        return '<article class="ft-node"><header><strong>第 ' + esc(episode.episode_no) + ' 集 · ' + esc(episode.title) + '</strong><span>' + (episode.frames || []).length + ' 个分镜</span></header><p>' + esc(episode.summary || '') + '</p><ol class="ft-detail-list">' + (frames || '<li>暂无分镜</li>') + '</ol></article>';
      }).join('');
      node.innerHTML = '<p class="ft-status" data-kind="success">' + esc(data.message || '故事规划已生成。') + '</p>' + (data.full_synopsis ? '<p>' + esc(data.full_synopsis) + '</p>' : '') + '<h4>故事节点</h4><ol class="ft-detail-list">' + (storyMap || '<li>暂无故事节点</li>') + '</ol><h4>分集与分镜</h4>' + (episodes || '<p>暂无分集分镜。</p>');
      loadVisualAndPages(); updateChapterActions();
    }).catch(error => { node.textContent = formatApiError(error, '故事规划加载失败。'); chapterActionStatus(formatApiError(error, '故事规划加载失败。'), 'error'); });
  }
  function showCharacterPreparation(chapterKey) {
    api(seriesBase + '/' + encodeURIComponent(state.seriesId) + '/chapters/' + encodeURIComponent(chapterKey) + '/character-preparation').then(data => {
      const chapterTarget = data.target || {};
      const chapter = state.chapters.find(item => item.chapter_key === chapterKey) || { chapter_key: chapterKey, chapter_no: '', title_zh: chapterKey, status: 'waiting_character_review', required_roles: [], recent_activity: {} };
      chapter.target = chapterTarget;
      showChapterDetail(chapter, 'storyboard');
      return;
      /* Legacy standalone character-preparation rendering is kept below for old deep links. */
      $('[data-series-overview]').hidden = true; $('[data-chapter-detail]').hidden = true; $('[data-chapter-character-preparation]').hidden = false;
      $('[data-character-preparation-title]').textContent = '补齐第 ' + chapterKey + ' 章角色';
      const missing = data.missing_forms || [];
      const target = data.target || {};
      const visualVersionsUrl = target.project_id && target.visual_version_id ? '/picturebooks/' + encodeURIComponent(target.project_id) + '/visual-versions' : '';
      $('[data-character-preparation-list]').innerHTML = missing.map(item => '<article class="ft-node" data-character-form="' + esc(item.character_id) + ':' + esc(item.form_key) + '"><strong>' + esc(item.character_id) + '</strong><p>形态：' + esc(item.form_key) + '</p><p class="ft-muted">当前视觉版本已锁定，不能从此页面直接生成或审核角色设定。请打开角色设定状态，选择可编辑视觉版本后完成生成设定板并确认角色视觉设定。</p>' + (visualVersionsUrl ? '<a class="btn" data-character-form-action href="' + esc(visualVersionsUrl) + '" target="_blank" rel="noopener">查看角色设定状态</a>' : '<span class="ft-muted" data-character-form-action>角色设定状态暂不可用</span>') + '</article>').join('') || '<p>本章角色准备已完成，可继续下一关。</p>';
    }).catch(error => { $('[data-series-status]').textContent = formatApiError(error, '角色准备加载失败。'); });
  }
  function continueChapter(chapterKey) {
    api(seriesBase + '/' + encodeURIComponent(state.seriesId) + '/chapters/' + encodeURIComponent(chapterKey) + '/continue', { method: 'POST' }).then(result => {
      if (result.target && result.target.stage === 'character_preparation') return showCharacterPreparation(chapterKey);
      const chapter = state.chapters.find(item => item.chapter_key === chapterKey) || { chapter_key: chapterKey, chapter_no: '', title_zh: chapterKey, status: 'not_started', required_roles: [], recent_activity: {} };
      if (result.target) chapter.target = Object.assign({}, chapter.target || {}, result.target);
      if (result.target && ['project_setup', 'planning'].includes(result.target.stage)) {
        chapter.status = result.target.stage;
        chapter.task_id = result.task && result.task.task_id;
        chapter.next_action = result.target.next_action;
        chapter.recent_activity = { status: result.target.stage };
        setSeriesStatus('规划与项目准备任务已提交：' + (chapter.task_id || '任务中心可查看'), 'success');
      }
      showChapterDetail(chapter, result.target && result.target.stage === 'delivery' ? 'deliveries' : stageTab(result.target));
      loadSeriesOverview();
    }).catch(error => { $('[data-series-status]').textContent = formatApiError(error, '继续制作失败。'); });
  }
  document.querySelectorAll('[data-chapter-tab]').forEach(button => button.addEventListener('click', () => setChapterTab(button.dataset.chapterTab)));
  $('[data-auto-chapter-start]').addEventListener('click', event => submitAutomaticProduction('chapter', event.currentTarget));
  $('[data-auto-series-start]').addEventListener('click', event => submitAutomaticProduction('full_series', event.currentTarget));
  $('[data-auto-pause]').addEventListener('click', () => automaticControl('pause'));
  $('[data-auto-resume]').addEventListener('click', () => automaticControl('resume'));
  $('[data-auto-retry]').addEventListener('click', event => automaticControl('retry', event.currentTarget.dataset.autoRetryTarget));
  $('[data-auto-details]').addEventListener('click', toggleAutomaticDetails);
  $('[data-chapter-confirm-plan]').addEventListener('click', confirmChapterPlan);
  $('[data-chapter-create-visual]').addEventListener('click', createVisualVersion);
  $('[data-chapter-generate-designs]').addEventListener('click', generateDesigns);
  $('[data-chapter-approve-visual]').addEventListener('click', approveVisual);
  $('[data-chapter-create-pages]').addEventListener('click', createComicPages);
  $('[data-chapter-approve-pages]').addEventListener('click', approveComicPages);
  $('[data-chapter-produce]').addEventListener('click', () => continueChapter(state.selected && state.selected.chapter_key));
  $('[data-series-back]').addEventListener('click', () => { showSeries(false); const url = new URL(window.location.href); url.searchParams.delete('series'); history.replaceState({}, '', url); document.querySelector('[data-state="select-source"]').hidden = false; });
  $('[data-character-preparation-back]').addEventListener('click', () => { $('[data-chapter-character-preparation]').hidden = true; showSeries(true); loadSeriesOverview(); });
  if (new URLSearchParams(window.location.search).get('series') === 'odyssey') { showSeries(true); loadSeriesOverview(); }
})();
</script>
"""


_JS = """
<script>
(function () {
  const apiBase = '/picturebooks';
  const nodeLabels = { story_plan: '故事规划', character_design: '角色设定', comic_page_image: '漫画页', tts_segment: '片段配音', subtitle_timeline: '字幕时间线', video_compose: '视频合成', quality_check: '质量检查' };
  const state = { source: null, projectId: null, taskId: null, englishVariantId: null, chineseVariantId: null, newProductionVersion: false, submissionInFlight: false };

  function jsonResponse(response) {
    return response.json().then(data => {
      if (response.ok) return data;
      const detail = data && data.detail;
      const message = formatApiError(detail, response.status >= 500 ? '服务暂时不可用，请稍后重试。' : '请求未完成，请检查输入后重试。');
      const error = new Error(message); error.status = response.status; throw error;
    });
  }

  function escapeHtml(value) { return String(value == null ? '' : value).replace(/[&<>"']/g, char => ({ '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;' }[char])); }
  function displayValue(value) { if (value == null || value === '') return ''; if (typeof value === 'string') return value; if (Array.isArray(value)) return value.map(displayValue).filter(Boolean).join('；'); if (typeof value === 'object') { try { return JSON.stringify(value); } catch (_) { return ''; } } return String(value); }
  function formatApiError(value, fallback) {
    const message = value && value.message ? value.message : value; const text = displayValue(message).trim();
    if (!text || text === '[' + 'object Object]' || text.startsWith('<')) return fallback || '请求失败，请稍后重试。';
    try { const parsed = JSON.parse(text); const detail = parsed && parsed.detail != null ? parsed.detail : parsed; const parsedText = displayValue(detail).trim(); return /[\u3400-\u9fff]/.test(parsedText) ? parsedText : fallback || NON_JSON_ERROR_FALLBACK; }
    catch (_) { return /[\u3400-\u9fff]/.test(text) ? text : fallback || NON_JSON_ERROR_FALLBACK; }
  }
  function setStatus(message, kind) { const node = document.getElementById('ft-workflow-status'); node.textContent = message || ''; node.dataset.kind = kind || ''; }
  function showState(name) { document.querySelectorAll('[data-state]').forEach(panel => { panel.hidden = panel.dataset.state !== name; }); }

  function openCreationSettings(source) {
    state.source = source;
    state.newProductionVersion = Boolean(source.project_count);
    document.getElementById('ft-selected-source').textContent = '正在为《' + window.localizedTitle(source.title_zh, source.title_en) + '》创建双语童话漫画短片。';
    showState('settings');
    loadVoiceCatalog();
  }
  window.openCreationSettings = openCreationSettings;

  function renderSourceDetail(source) {
    const beats = (source.source_beats || []).map((beat, index) => '<li><strong>节点 ' + (beat.order || index + 1) + '</strong> · ' + escapeHtml(beat.summary || '') + '</li>').join('');
    const characters = (source.characters || []).map(character => '<li><strong>' + escapeHtml(character.name_zh || character.name || character.character_id || '') + '</strong> · ' + escapeHtml(character.role || '') + '</li>').join('');
    document.getElementById('ft-detail-body').innerHTML = '<section class="ft-detail-section"><h4>故事说明</h4><p>' + escapeHtml(source.summary || source.adaptation_policy || '') + '</p></section><section class="ft-detail-section"><h4>主要角色</h4><ul class="ft-detail-list">' + (characters || '<li>暂无角色信息</li>') + '</ul></section><section class="ft-detail-section"><h4>必须保留的剧情</h4><ul class="ft-detail-list">' + (beats || '<li>暂无剧情节点</li>') + '</ul></section>';
  }
  function openSourceDetail(source) {
    const detail = document.getElementById('ft-source-detail'); detail.hidden = false; detail.querySelector('.ft-source-drawer').focus();
    document.getElementById('ft-detail-title').textContent = window.localizedTitle(source.title_zh, source.title_en) || '故事详情'; document.getElementById('ft-detail-status').textContent = '正在读取完整来源信息…';
    fetch(apiBase + '/fairy-tale-sources/' + encodeURIComponent(source.source_id)).then(jsonResponse).then(data => { renderSourceDetail(data.source || source); document.getElementById('ft-detail-status').textContent = '已审核来源'; }).catch(error => { document.getElementById('ft-detail-status').textContent = formatApiError(error, '故事详情加载失败。'); });
  }
  function closeSourceDetail() { document.getElementById('ft-source-detail').hidden = true; }

  const stateLabels = { needs_attention: '待处理', in_progress: '制作中', completed: '已完成', unmade: '未制作' };
  function listUrlState() {
    const params = new URLSearchParams(window.location.search);
    return { query: params.get('q') || '', status: params.get('status') || 'all', page: Number(params.get('page') || 1), pageSize: Number(params.get('page_size') || 20), expanded: params.get('expanded') || '' };
  }
  function writeListUrl(next) {
    const params = new URLSearchParams();
    if (next.query) params.set('q', next.query);
    if (next.status !== 'all') params.set('status', next.status);
    if (next.page !== 1) params.set('page', String(next.page));
    if (next.pageSize !== 20) params.set('page_size', String(next.pageSize));
    if (next.expanded) params.set('expanded', next.expanded);
    history.pushState({}, '', window.location.pathname + (params.toString() ? '?' + params.toString() : ''));
  }
  function projectRow(project) {
    const progress = p => p && p.total ? escapeHtml(p.label || p.status) + ' ' + p.current + '/' + p.total : escapeHtml((p && p.label) || (p && p.status) || '未开始');
    return '<div class="ft-project-row"><div><strong>' + escapeHtml(project.title || project.project_id) + '</strong><div>英文：' + progress(project.english_progress) + ' · 中文：' + progress(project.chinese_progress) + '</div><div>最近活动：' + escapeHtml((window.formatRelativeTime && project.recent_activity ? window.formatRelativeTime(project.recent_activity) : '暂无')) + '</div></div><div><span>' + escapeHtml(stateLabels[project.status] || project.status || '') + '</span> <button type="button" class="btn" data-project-detail="' + escapeHtml(project.project_id) + '">查看详情</button></div></div>';
  }
  function loadSourceProjects(source, card, includeArchived) {
    const list = card.querySelector('.ft-project-list');
    const url = apiBase + '/fairy-tale-sources/' + encodeURIComponent(source.source_id) + '/projects?limit=5&include_archived=' + Boolean(includeArchived);
    fetch(url).then(jsonResponse).then(data => {
      list.hidden = false; list.innerHTML = (data.projects || []).map(projectRow).join('') || '<p class="ft-muted">暂无项目，可直接新建制作。</p>';
      list.querySelectorAll('[data-project-detail]').forEach(button => button.addEventListener('click', () => {
        const project = (data.projects || []).find(item => item.project_id === button.dataset.projectDetail);
        resumeLegacyProject(project || { project_id: button.dataset.projectDetail });
      }));
      const more = card.querySelector('[data-load-more-projects]'); if (more) more.hidden = !data.has_more;
    }).catch(error => { list.hidden = false; list.textContent = formatApiError(error, '项目加载失败。'); });
  }
  function renderSourceRow(source, expanded) {
    const card = document.createElement('article'); card.className = 'ft-source-card'; card.setAttribute('role', 'listitem');
    const action = source.status === 'needs_attention' || source.status === 'in_progress' ? '继续制作' : '新建制作';
    card.innerHTML = '<div class="ft-source-main"><button type="button" class="ft-disclosure" data-source-expand aria-label="' + (expanded ? '收起项目' : '展开项目') + '" title="' + (expanded ? '收起项目' : '展开项目') + '" aria-expanded="' + String(expanded) + '"><span aria-hidden="true">' + (expanded ? '⌄' : '›') + '</span></button><div><h3>' + escapeHtml(window.localizedTitle(source.title_zh, source.title_en)) + '<span lang="' + (window.UI_LANG === 'en' ? 'zh-CN' : 'en') + '" data-i18n-skip>' + escapeHtml(window.UI_LANG === 'en' ? (source.title_zh || '') : (source.title_en || '')) + '</span></h3><div class="ft-source-meta"><strong>' + escapeHtml(stateLabels[source.status] || '未制作') + '</strong><span>项目 ' + (source.project_count || 0) + '</span><span>待处理 ' + (source.pending_project_count || 0) + '</span><span>已完成 ' + (source.completed_project_count || 0) + '</span><span>最近活动 ' + escapeHtml((window.formatRelativeTime && source.recent_activity ? window.formatRelativeTime(source.recent_activity) : '暂无')) + '</span></div></div><div class="ft-source-actions"><button type="button" class="btn primary" data-source-primary>' + action + '</button></div></div><div class="ft-project-list" hidden></div>';
    card.querySelector('[data-source-primary]').addEventListener('click', () => {
      if (action === '新建制作') openCreationSettings(source);
      else fetch(apiBase + '/fairy-tale-sources/' + encodeURIComponent(source.source_id) + '/projects?limit=5').then(jsonResponse).then(data => {
        const project = (data.projects || []).find(item => item.pending || item.running); if (project) resumeLegacyProject(project); else openCreationSettings(source);
      });
    });
    card.querySelector('[data-source-expand]').addEventListener('click', () => { const next = listUrlState(); next.expanded = expanded ? '' : source.source_id; writeListUrl(next); fetchSources(); });
    if (expanded) loadSourceProjects(source, card, false);
    return card;
  }
  function fetchSources() {
    const current = listUrlState();
    document.getElementById('ft-story-search').value = current.query;
    document.getElementById('ft-story-status').value = current.status;
    document.getElementById('ft-page-size').value = String(current.pageSize);
    const suffix = '?query=' + encodeURIComponent(current.query) + '&status=' + encodeURIComponent(current.status) + '&page=' + current.page + '&page_size=' + current.pageSize;
    fetch(apiBase + '/fairy-tale-sources' + suffix).then(jsonResponse).then(data => {
      const host = document.getElementById('ft-sources'); host.innerHTML = '';
      (data.sources || []).forEach(source => host.appendChild(renderSourceRow(source, current.expanded === source.source_id)));
      if (!data.sources || !data.sources.length) host.textContent = '暂无可用审核故事，请稍后刷新。';
      document.getElementById('ft-page-summary').textContent = '第 ' + (data.page || 1) + ' / ' + (data.page_count || 0) + ' 页，共 ' + (data.total || 0) + ' 个故事源';
      document.getElementById('ft-page-previous').disabled = !data.has_previous; document.getElementById('ft-page-next').disabled = !data.has_next;
    }).catch(error => { document.getElementById('ft-sources').textContent = formatApiError(error, '故事来源加载失败。'); });
  }

  function voiceCatalogReady() {
    return ['en', 'zh'].every(language => {
      const select = document.getElementById(language === 'en' ? 'ft-english-voice' : 'ft-chinese-voice');
      return !select.disabled && Boolean(select.value);
    });
  }
  function updateVoicePreviewButton(language) {
    const select = document.getElementById(language === 'en' ? 'ft-english-voice' : 'ft-chinese-voice');
    const option = select.options[select.selectedIndex];
    document.querySelector('[data-preview-voice="' + language + '"]').disabled = select.disabled || !(option && option.dataset.previewUrl);
  }
  function setVoiceCatalogState(language, voices, message) {
    const select = document.getElementById(language === 'en' ? 'ft-english-voice' : 'ft-chinese-voice');
    const preview = document.querySelector('[data-preview-voice="' + language + '"]');
    const status = document.querySelector('[data-voice-catalog-status="' + language + '"]');
    if (!voices.length) {
      select.innerHTML = '<option value="">没有可用音色</option>';
      select.disabled = true; preview.disabled = true; status.textContent = message || '没有可用音色。'; status.dataset.kind = 'error';
      return;
    }
    select.innerHTML = voices.map(voice => '<option value="' + escapeHtml(voice.voice_id) + '" data-preview-url="' + escapeHtml(voice.preview_url || '') + '">' + escapeHtml(voice.label || voice.voice_id) + '</option>').join('');
    select.disabled = false; select.onchange = () => updateVoicePreviewButton(language);
    const cached = voices.some(voice => voice.preview_url);
    status.textContent = cached ? '' : '暂无试听样本，可直接选择。生成试听：python scripts/seed_fairy_tale_voice_previews.py（会调用配音模型）';
    status.dataset.kind = cached ? '' : 'info';
    updateVoicePreviewButton(language);
  }
  function updateVoiceCatalogSubmitAvailability() {
    document.getElementById('ft-submit-creation').disabled = !voiceCatalogReady();
  }
  function loadVoiceCatalog() {
    const submit = document.getElementById('ft-submit-creation'); submit.disabled = true;
    fetch(apiBase + '/fairy-tale-voices').then(jsonResponse).then(data => {
      const voices = data.voices || [];
      ['en', 'zh'].forEach(language => setVoiceCatalogState(language, voices.filter(voice => voice.language === language), '配音模型没有可用音色。'));
      updateVoiceCatalogSubmitAvailability();
    }).catch(error => {
      ['en', 'zh'].forEach(language => setVoiceCatalogState(language, [], formatApiError(error, '缓存试听音色加载失败。')));
      updateVoiceCatalogSubmitAvailability(); setStatus(formatApiError(error, '缓存试听音色加载失败。'), 'error');
    });
  }
  function playSelectedVoice(language) {
    const select = document.getElementById(language === 'en' ? 'ft-english-voice' : 'ft-chinese-voice');
    const previewUrl = select.options[select.selectedIndex] && select.options[select.selectedIndex].dataset.previewUrl;
    if (!previewUrl) { setStatus('该音色没有已缓存的试听样本。', 'error'); return; }
    new Audio(previewUrl).play().catch(() => setStatus('试听播放失败，请重试。', 'error'));
  }

  function creativeSettingsPayload() {
    return { pacing: document.getElementById('ft-pacing').value, adaptation_strength: document.getElementById('ft-adaptation-strength').value, visual_style_preset: document.getElementById('ft-visual-style-preset').value, visual_style: document.getElementById('ft-visual-style').value.trim(), character_visual_direction: document.getElementById('ft-character-visual-direction').value.trim(), reference_report_id: document.getElementById('ft-reference-report-id').value.trim() || null, english_voice: { voice: document.getElementById('ft-english-voice').value, speed: Number(document.getElementById('ft-english-speed').value || 1.0) }, chinese_voice: { voice: document.getElementById('ft-chinese-voice').value, speed: Number(document.getElementById('ft-chinese-speed').value || 1.05) }, shared_volume: Number(document.getElementById('ft-shared-volume').value || 1), bgm: { enabled: document.getElementById('ft-bgm-enabled').checked, asset_id: document.getElementById('ft-bgm-asset-id').value.trim() || null }, concurrency: { image: Number(document.getElementById('ft-image-concurrency').value || 3), tts: Number(document.getElementById('ft-tts-concurrency').value || 5) }, retry: { max_attempts: Number(document.getElementById('ft-retry-max-attempts').value || 2) } };
  }

  function submitAutonomousProduction() {
    if (state.submissionInFlight || !state.source || !voiceCatalogReady()) { if (!voiceCatalogReady()) setStatus('请先为英文和中文各选择一个配音音色。', 'error'); return; }
    const button = document.getElementById('ft-submit-creation'); state.submissionInFlight = true; button.disabled = true;
    const original = button.textContent; button.textContent = '正在提交创作任务…';
    const body = { source_id: state.source.source_id, settings: creativeSettingsPayload(), confirm_script: document.getElementById('ft-confirm-script').checked };
    if (state.newProductionVersion) {
      body.new_production_version = true;
      body.idempotency_key = 'fairy-tale-remake:' + state.source.source_id + ':' + crypto.randomUUID();
    }
    fetch(apiBase + '/fairy-tale-projects/autonomous-production', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then(jsonResponse).then(task => {
      window.location.href = '/picturebooks/productions/' + encodeURIComponent(task.task_id) + '/view';
    }).catch(error => setStatus(formatApiError(error, '提交创作任务失败。'), 'error')).finally(() => { state.submissionInFlight = false; button.disabled = false; button.textContent = original; });
  }

  function renderNodeProgress(task) {
    const progress = task.child_progress || {}; const byType = progress.by_type || {}; const host = document.getElementById('ft-production-list');
    host.innerHTML = Object.keys(nodeLabels).map(type => { const counts = byType[type] || {}; const total = counts.total || 0; const failed = (counts.retryable_failed || 0) + (counts.blocked || 0); return '<article class="ft-node"><header><strong>' + nodeLabels[type] + '</strong><span>' + (total ? ('成功 ' + (counts.succeeded || 0) + ' / ' + total) : '等待安排') + '</span></header><p>运行中 ' + (counts.running || 0) + ' · 待处理 ' + (counts.pending || 0) + ' · 失败 ' + failed + '</p></article>'; }).join('');
  }
  function artifactLink(assetId, label) { if (!assetId) return ''; return '<a href="' + apiBase + '/assets/' + encodeURIComponent(assetId) + '/file" target="_blank" rel="noreferrer">' + label + '</a>'; }
  function outputLinks(manifest) {
    const episodes = (manifest || {}).episodes || {}; const links = [];
    Object.keys(episodes).forEach(episodeNo => {
      const nodes = (episodes[episodeNo] || {}).nodes || {};
      const video = nodes.video_compose || {}; const subtitle = nodes.subtitle_timeline || {};
      const videoLink = artifactLink((video.artifact_ids || [])[0], '下载 MP4（第 ' + episodeNo + ' 集）');
      const subtitleLink = artifactLink((subtitle.artifact_ids || [])[0], '下载 SRT（第 ' + episodeNo + ' 集）');
      if (videoLink) links.push(videoLink); if (subtitleLink) links.push(subtitleLink);
    });
    return links.join('') || '<p>产物生成后会显示下载链接。</p>';
  }
  function renderOutputCards(variants) {
    const host = document.getElementById('ft-output-cards'); const byLanguage = {}; (variants || []).forEach(variant => { byLanguage[variant.language] = variant; });
    host.innerHTML = [['en', 'English output'], ['zh', 'Chinese output']].map(([language, title]) => { const variant = byLanguage[language]; return '<article class="ft-output-card" data-output-language="' + language + '"><header><strong>' + title + '</strong><span>' + escapeHtml(variant ? (variant.status || '处理中') : '等待生产') + '</span></header><p>' + (language === 'en' ? 'English output includes bilingual SRT.' : 'Chinese output includes Chinese SRT.') + '</p>' + outputLinks(variant && variant.output_manifest) + '</article>'; }).join('');
  }
  function taskDetailEntries(task) {
    const entries = [];
    const errorPayload = task.error_payload || {};
    const quality = task.quality_result || task.quality_gate_result || task.quality_gate;
    const payloadQuality = errorPayload.quality_result || errorPayload.quality_gate_result || errorPayload.quality_gate;
    const failure = task.failure_details || task.error_details || task.failure || errorPayload.failure_details || errorPayload.error_details || errorPayload.failure;
    const remediation = task.remediation || errorPayload.remediation || (quality && quality.remediation) || (payloadQuality && payloadQuality.remediation) || (failure && failure.remediation);
    const failureMessage = task.failure_message || errorPayload.failure_message || errorPayload.message || (failure && failure.message);
    const failureNodes = errorPayload.failure_node_ids || errorPayload.node_keys || ((task.child_progress || {}).failure_node_ids || []);
    const retryableNodes = errorPayload.retryable_node_ids || ((task.child_progress || {}).retryable_node_ids || []);
    if (quality) entries.push(['质量结果', quality]);
    else if (payloadQuality) entries.push(['质量结果', payloadQuality]);
    if (failureMessage) entries.push(['失败消息', failureMessage]);
    if (failure) entries.push(['失败详情', failure]);
    if (remediation) entries.push(['修复建议', remediation]);
    if (failureNodes.length) entries.push(['失败节点', failureNodes]);
    if (retryableNodes.length) entries.push(['可重试节点', retryableNodes]);
    return entries;
  }
  function taskDetailsMarkup(task) {
    return taskDetailEntries(task).map(([label, value]) => '<article class="ft-node"><strong>' + escapeHtml(label) + '</strong><pre>' + escapeHtml(typeof value === 'string' ? value : JSON.stringify(value, null, 2)) + '</pre></article>').join('');
  }
  function renderTaskDetails(task) {
    const host = document.getElementById('ft-production-details'); const markup = taskDetailsMarkup(task);
    host.hidden = !markup; host.innerHTML = markup;
  }
  function taskIsRecoverable(task) {
    if (!task || !task.task_id) return false;
    if (task.recoverable === true) return true;
    return Boolean(((task.child_progress || {}).retryable_node_ids || []).length);
  }
  function taskHasManualRetryTarget(task) {
    if (!task || !task.task_id) return false;
    const child = task.child_progress || {};
    const paused = task.status === 'paused' || task.persisted_status === 'paused';
    return paused && Boolean((child.failure_node_ids || []).length);
  }
  function renderRecoveryControls(task) {
    const recoverable = taskIsRecoverable(task);
    const manualRetryTarget = taskHasManualRetryTarget(task);
    document.querySelector('[data-resume-production]').hidden = !recoverable;
    document.querySelector('[data-retry-production]').hidden = !(recoverable || manualRetryTarget);
  }
  function renderProductionTask(task) {
    document.getElementById('ft-production-summary').textContent = '任务 ' + (task.task_id || state.taskId || '') + ' · 状态：' + (task.status || task.persisted_status || 'queued') + ' · ' + (task.progress_message || task.stage || '等待处理');
    renderNodeProgress(task);
    const failure = document.getElementById('ft-production-failure'); const paused = task.status === 'paused' || task.persisted_status === 'paused'; const failures = ((task.child_progress || {}).failure_node_ids || []).join('、');
    failure.hidden = !(paused || task.status === 'failed' || task.error_message); failure.textContent = (task.error_message || (failures ? '失败节点：' + failures : '生产已暂停，请恢复或重试失败节点。'));
    renderTaskDetails(task); renderRecoveryControls(task);
  }
  function renderReadableDelivery(manifest) {
    const host = document.getElementById('ft-output-cards');
    const deliverySet = manifest.delivery_set || {};
    if ((deliverySet.episodes || []).length) {
      const entries = (deliverySet.episodes || []).map(item => {
        const links = [
          ['english_video_url', '下载英文无字幕 MP4'],
          ['chinese_video_url', '下载中文无字幕 MP4'],
          ['chinese_captioned_video_url', '下载中文字幕 MP4'],
          ['english_subtitle_url', '下载英文 SRT'],
          ['chinese_subtitle_url', '下载中文 SRT'],
        ].map(([key, label]) => item[key] ? '<a data-save="video" href="' + item[key] + '">' + label + '（第 ' + item.episode_no + ' 集）</a>' : '').join('');
        const status = item.ready ? '已通过质量检查' : '部分交付件已准备';
        return '<article class="ft-output-card" data-delivery-episode="' + item.episode_no + '"><header><strong>第 ' + item.episode_no + ' 集交付件</strong><span>' + status + '</span></header><p>' + (links || '交付件仍在生成。') + '</p></article>';
      }).join('');
      host.innerHTML = entries + (deliverySet.ready ? '<p><a data-save="video" href="' + (manifest.zip_url || '#') + '">下载全部交付物 ZIP</a></p>' : '');
      return;
    }
    const languages = [['en', 'English output'], ['zh', 'Chinese output']];
    host.innerHTML = languages.map(([language, title]) => {
      const data = (manifest.languages || {})[language] || {}; const episodes = data.episodes || [];
      const links = episodes.filter(item => item.ready).map(item => '<a data-save="video" href="' + item.video_url + '">下载 MP4（第 ' + item.episode_no + ' 集）</a><a data-save="video" href="' + item.subtitle_url + '">下载 SRT（第 ' + item.episode_no + ' 集）</a>').join('') + (language === 'zh' && data.cover_url ? '<a data-save="video" href="' + data.cover_url + '">下载封面</a>' : '');
      const pageTurn = episodes.map(item => item.page_turn || {}).find(item => item.preset);
      const transitionSummary = pageTurn ? '<p>页面转场：' + escapeHtml(pageTurn.preset) + ' · 已翻页 ' + escapeHtml(pageTurn.transition_count || 0) + ' 次 · 硬切 ' + escapeHtml(pageTurn.hard_cut_count || 0) + ' 次</p>' : '';
      return '<article class="ft-output-card" data-output-language="' + language + '"><header><strong>' + title + '</strong><span>' + (data.ready ? '已通过质量检查' : '处理中或缺少产物') + '</span></header><p>' + (links || '该语言的 MP4 与 SRT 尚未同时通过质量检查。') + '</p>' + transitionSummary + '</article>';
    }).join('') + '<p><a data-save="video" href="' + (manifest.zip_url || '#') + '">下载全部交付物 ZIP</a></p>';
  }
  function loadDeliveryVariants() {
    if (!state.projectId) return;
    fetch(apiBase + '/' + encodeURIComponent(state.projectId) + '/delivery-variants').then(jsonResponse).then(data => {
      const english = (data.variants || []).filter(item => item.language === 'en' && item.status === 'succeeded').pop();
      const chinese = (data.variants || []).filter(item => item.language === 'zh' && item.status === 'succeeded').pop();
      state.englishVariantId = english ? english.delivery_variant_id : null;
      state.chineseVariantId = chinese ? chinese.delivery_variant_id : null;
      document.getElementById('ft-recompose-page-turn').disabled = !state.englishVariantId;
      document.getElementById('ft-page-turn-status').textContent = state.englishVariantId ? '' : '完成双语交付后可重新合成。';
      document.getElementById('ft-srt-revision').hidden = !state.chineseVariantId;
    }).catch(() => {});
  }
  function loadOutputVariants() { if (!state.projectId) return; fetch(apiBase + '/' + encodeURIComponent(state.projectId) + '/readable-delivery').then(jsonResponse).then(renderReadableDelivery).catch(() => {}); loadDeliveryVariants(); }
  function recomposePageTurn() {
    if (!state.projectId || !state.englishVariantId) return;
    const button = document.getElementById('ft-recompose-page-turn'); button.disabled = true;
    const pageTurn = { preset: document.getElementById('ft-page-turn-preset').value, sound_enabled: document.getElementById('ft-page-turn-sound-enabled').checked };
    fetch(apiBase + '/' + encodeURIComponent(state.projectId) + '/delivery-variants/' + encodeURIComponent(state.englishVariantId) + '/recompose', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ page_turn: pageTurn }) }).then(jsonResponse).then(task => {
      state.taskId = task.task_id; renderProductionTask(task); setStatus('翻页视频重合成任务已提交：' + task.task_id, 'success'); pollProductionTask();
    }).catch(error => { setStatus(formatApiError(error, '重新合成视频失败。'), 'error'); loadDeliveryVariants(); });
  }
  function importChineseSrtRevision() {
    const file = document.getElementById('ft-srt-revision-file').files[0];
    if (!state.projectId || !state.chineseVariantId || !file) { document.getElementById('ft-srt-revision-status').textContent = '请选择已编辑的中文 SRT。'; return; }
    const button = document.getElementById('ft-import-srt-revision'); button.disabled = true;
    const form = new FormData(); form.append('srt_file', file); form.append('speed', document.getElementById('ft-srt-revision-speed').value || '1.05');
    fetch(apiBase + '/' + encodeURIComponent(state.projectId) + '/delivery-variants/' + encodeURIComponent(state.chineseVariantId) + '/narration-revisions/import-srt', { method: 'POST', body: form }).then(jsonResponse).then(data => {
      state.taskId = data.task_id; document.getElementById('ft-srt-revision-status').textContent = '中文音频和视频正在重新生成。'; renderProductionTask({ task_id: data.task_id, status: 'queued', progress_message: '正在重建中文旁白时间线。' }); pollProductionTask();
    }).catch(error => { document.getElementById('ft-srt-revision-status').textContent = formatApiError(error, 'SRT 导入失败。'); }).finally(() => { button.disabled = false; });
  }
  function pollProductionTask() { if (!state.taskId) return; fetch('/workbench/tasks/' + encodeURIComponent(state.taskId)).then(jsonResponse).then(task => { renderProductionTask(task); loadOutputVariants(); const status = task.status || task.persisted_status; if (!['succeeded', 'failed', 'paused', 'cancelled'].includes(status)) setTimeout(pollProductionTask, 1800); }).catch(error => setStatus(formatApiError(error, '读取生产状态失败。'), 'error')); }
  function recoverProduction(action) { if (!state.projectId || !state.taskId) return; fetch(apiBase + '/' + encodeURIComponent(state.projectId) + '/production-jobs/' + encodeURIComponent(state.taskId) + '/' + action, { method: 'POST' }).then(jsonResponse).then(task => { renderProductionTask(task); pollProductionTask(); }).catch(error => setStatus(formatApiError(error, '恢复生产失败。'), 'error')); }

  function renderLegacyProductionStatus(data) {
    const episodes = data.episodes || []; const tasks = episodes.map(episode => episode.task).filter(Boolean); const recoverableTask = tasks.find(taskIsRecoverable);
    state.taskId = recoverableTask ? recoverableTask.task_id : null;
    document.getElementById('ft-production-summary').textContent = '旧项目只读状态：' + (data.status || '已恢复') + ' · 分集 ' + episodes.length;
    document.getElementById('ft-production-list').innerHTML = episodes.map(episode => {
      const task = episode.task || {}; const videos = (episode.video_paths || []).map(path => '<li><code>' + escapeHtml(path) + '</code></li>').join('') || '<li>暂无已保存视频路径</li>';
      const details = taskDetailsMarkup(task) || '<p>暂无质量或失败详情。</p>';
      return '<article class="ft-node" data-legacy-episode="' + escapeHtml(episode.episode_id || episode.episode_no || '') + '"><header><strong>第 ' + escapeHtml(episode.episode_no || '') + ' 集 · ' + escapeHtml(episode.title || '') + '</strong><span>' + escapeHtml(task.status || '尚未提交') + '</span></header><p>分镜 ' + escapeHtml(episode.frame_count || 0) + ' · 页面 ' + escapeHtml(episode.page_count || 0) + ' · 任务 ' + escapeHtml(task.task_id || '无') + '</p><p>已保存视频</p><ul>' + videos + '</ul>' + details + '</article>';
    }).join('') || '<article class="ft-node"><p>旧项目没有可恢复的分集记录。</p></article>';
    renderTaskDetails(recoverableTask || tasks[0] || {}); renderRecoveryControls(recoverableTask || {});
  }
  function resumeLegacyProject(project) {
    state.projectId = project.project_id; state.taskId = project.task_id || project.autonomous_task_id || null;
    if (state.taskId) { window.location.href = '/picturebooks/productions/' + encodeURIComponent(state.taskId) + '/view'; return; }
    showState('production');
    setStatus('正在以只读方式恢复旧项目《' + (project.title || '') + '》。', '');
    fetch(apiBase + '/fairy-tale-projects/' + encodeURIComponent(state.projectId) + '/production-status').then(jsonResponse).then(data => { renderLegacyProductionStatus(data); loadOutputVariants(); }).catch(error => setStatus(formatApiError(error, '恢复旧项目失败。'), 'error'));
  }
  document.getElementById('ft-close-source-detail').addEventListener('click', closeSourceDetail);
  document.getElementById('ft-source-detail').addEventListener('click', event => { if (event.target.id === 'ft-source-detail') closeSourceDetail(); });
  document.addEventListener('keydown', event => { if (event.key === 'Escape') closeSourceDetail(); });
  function reloadListFromControl() { const next = listUrlState(); next.query = document.getElementById('ft-story-search').value.trim(); next.status = document.getElementById('ft-story-status').value; next.pageSize = Number(document.getElementById('ft-page-size').value); next.page = 1; next.expanded = ''; writeListUrl(next); fetchSources(); }
  document.getElementById('ft-story-search').addEventListener('input', reloadListFromControl);
  document.getElementById('ft-story-status').addEventListener('change', reloadListFromControl);
  document.getElementById('ft-page-size').addEventListener('change', reloadListFromControl);
  document.getElementById('ft-page-previous').addEventListener('click', () => { const next = listUrlState(); next.page = Math.max(1, next.page - 1); writeListUrl(next); fetchSources(); });
  document.getElementById('ft-page-next').addEventListener('click', () => { const next = listUrlState(); next.page += 1; writeListUrl(next); fetchSources(); });
  document.getElementById('ft-back-to-sources').addEventListener('click', () => showState('select-source'));
  document.getElementById('ft-back-to-source-list').addEventListener('click', () => showState('select-source'));
  document.getElementById('ft-submit-creation').addEventListener('click', submitAutonomousProduction);
  document.querySelectorAll('[data-preview-voice]').forEach(button => button.addEventListener('click', () => playSelectedVoice(button.dataset.previewVoice)));
  document.querySelector('[data-resume-production]').addEventListener('click', () => recoverProduction('resume'));
  document.querySelector('[data-retry-production]').addEventListener('click', () => recoverProduction('retry-failed'));
  document.getElementById('ft-recompose-page-turn').addEventListener('click', recomposePageTurn);
  document.getElementById('ft-import-srt-revision').addEventListener('click', importChineseSrtRevision);
  fetchSources();
})();
</script>
""".replace("__ENGLISH_SPEED_DEFAULT__", "1.0").replace("__CHINESE_SPEED_DEFAULT__", "1.05")


def render_fairy_tale_comic_page(payload: dict) -> str:
    return render_app_shell(
        active="fairy_tale_comic",
        title="童话漫画短片工作台",
        subtitle="选择故事并一次配置，自动生成双语视频与外置字幕。",
        body_html=_BODY + _ODYSSEY_BODY + _JS + _ODYSSEY_JS,
        payload=payload,
    )


__all__ = ["render_fairy_tale_comic_page"]
