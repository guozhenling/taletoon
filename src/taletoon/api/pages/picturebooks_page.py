"""Server-rendered picturebook workbench page."""

import json

from taletoon.api.ui.layout import render_app_shell
from taletoon.picturebook.configuration import get_mode_display_config

_PICTUREBOOK_JS = r"""
(function(){
  const q = (sel, root) => (root || document).querySelector(sel);
  const qa = (sel, root) => Array.from((root || document).querySelectorAll(sel));
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const ACTIVE_TASKS = new Set(["submitting", "accepted", "running"]);
  const TERMINAL_TASKS = new Set(["succeeded", "failed", "stale"]);
  const PICTUREBOOK_TASK_TYPES = new Set([
    "picturebook_images",
    "picturebook_tts",
    "picturebook_video",
    "picturebook_full_pipeline",
  ]);
  const DEFAULT_MODE_META = {
    story_narrative_v1: {
      title: "连续故事",
      help: "从一个完整故事开始。先写清故事 brief，再按需补充教学目标。",
      pageCount: 8,
    },
    simple_theme_v1: {
      title: "简单主题",
      help: "围绕一个简单主题词展开，适合做日常认知或词汇主题练习。建议 4-6 页。",
      pageCount: 5,
    },
    legacy: {
      title: "旧版单词卡",
      help: "保留旧版逐页单词卡流程，适合对象介绍和最简单的快速回归验证。",
      pageCount: 4,
    },
  };
  const MODE_META = window.__picturebookModeMeta || DEFAULT_MODE_META;
  function modeMetaFor(mode){
    return MODE_META[mode] || {
      title: "未知创作类型",
      help: "该项目不属于当前绘本工作台，请前往对应工作台继续操作。",
      pageCount: 4,
      supported: false,
    };
  }
  function isSupportedMode(mode){ return Boolean(MODE_META[mode]); }
  const SUBTITLE_META = {
    bilingual_integrated: "双语融入画面左上角（推荐）",
    storybook_yellow_top_v1: "故事绘本黄色顶部字幕",
    legacy_bottom_bar: "旧版底部英文字幕",
  };
  const STAGE_LABELS = {
    plan: "规划",
    images: "图片",
    tts: "配音",
    video: "合成",
    full: "一键生成",
  };
  const TASK_STAGE_MAP = {
    picturebook_images: "images",
    picturebook_tts: "tts",
    picturebook_video: "video",
    picturebook_full_pipeline: "full",
  };

  let currentProjectId = "";
  let currentProject = null;
  let currentTaskId = "";
  let currentTaskType = "";
  let currentTaskState = "idle";
  let pollTimer = null;
  let availableSources = [];
  let selectedSourceIds = [];
  let failedRetryContext = null;
  let lastReportPath = "";
  let storyTemplates = [];
  const draftsByMode = {};

  async function api(path, options){
    const res = await fetch(path, options || {});
    const data = await res.json().catch(() => ({}));
    if(!res.ok) throw new Error(data.detail || ("请求失败：" + res.status));
    return data;
  }

  function parseList(value){
    return String(value || "")
      .split(/[\n,，、]/)
      .map((item) => item.trim())
      .filter(Boolean);
  }

  function setStatus(text, kind){
    const el = q("[data-picturebook-status]");
    if(!el) return;
    el.textContent = text;
    el.className = "status-badge";
    if(kind === "running") el.classList.add("is-running");
    else if(kind === "success") el.classList.add("is-succeeded");
    else if(kind === "error") el.classList.add("is-failed");
    else if(kind === "stale") el.classList.add("is-stale");
  }

  function selectedSubtitleStyle(){
    const mode = q("[name=subtitle_style_mode]")?.value || "bilingual_integrated";
    if(mode === "bilingual_integrated") return {mode, position: "top_left"};
    if(mode === "storybook_yellow_top_v1") return {mode, position: "top_center"};
    return {mode: "legacy_bottom_bar", position: "bottom"};
  }

  function saveModeDraft(mode){
    const form = q("[data-mode-form]");
    if(!form) return;
    draftsByMode[mode] = Object.fromEntries(qa("input, textarea, select", form).map((field) => [field.name, field.value]));
  }

  function fieldValue(mode, name, fallback=""){
    return (draftsByMode[mode] || {})[name] || fallback;
  }

  function templateOptions(mode){
    const allowed = mode === "story_narrative_v1" ? ["story_narrative_v1"] : mode === "simple_theme_v1" ? ["simple_theme_v1", "crayon_object_learning_v1", "object_intro_4_shots"] : ["object_intro_4_shots", "crayon_object_learning_v1"];
    const labels = {story_narrative_v1:"连续故事模板", simple_theme_v1:"简单主题绘本", crayon_object_learning_v1:"手绘蜡笔绘本", object_intro_4_shots:"旧版 3D 物体介绍"};
    return allowed.map((id) => `<option value="${id}">${labels[id]}</option>`).join("");
  }

  function renderModeForm(mode){
    const host = q("[data-mode-form-host]");
    if(!host) return;
    const title = esc(fieldValue(mode, "title", mode === "legacy" ? "幼儿英语单词卡" : "我的幼儿英语绘本"));
    const age = esc(fieldValue(mode, "age_range", "3-5"));
    const pages = esc(fieldValue(mode, "page_count", String(modeMetaFor(mode).pageCount)));
    const template = fieldValue(mode, "template_id", mode === "story_narrative_v1" ? "story_narrative_v1" : mode === "simple_theme_v1" ? "simple_theme_v1" : "object_intro_4_shots");
    const templateSelect = `<label class="pb-field-label">画面模板<select name="template_id">${templateOptions(mode)}</select></label>`;
    const common = `<label class="pb-field-label">项目标题 <span class="pb-required">*</span><input name="title" value="${title}" /></label><label class="pb-field-label">适龄范围 <small>影响句长与画面信息量</small><input name="age_range" value="${age}" /></label>`;
    let html = "";
    if(mode === "story_narrative_v1"){
      html = `${common}<label class="pb-field-label">故事 brief <span class="pb-required">*</span><textarea name="topic_brief" rows="5" placeholder="用中文写清楚角色想做什么，遇到什么困难，最后如何解决。">${esc(fieldValue(mode, "topic_brief"))}</textarea></label>${templateSelect}<details class="pb-advanced"><summary>教学扩展与来源参考（可选）</summary><div class="pb-field-group"><label>故事主题名 <input name="topic_name" value="${esc(fieldValue(mode, "topic_name"))}" /></label><label>童话故事模板 <select name="story_template_id"><option value="">不使用内置童话</option></select></label><div class="grid-2"><label>主学习词 <input name="primary_learning_word" value="${esc(fieldValue(mode, "primary_learning_word"))}" /></label><label>目标时长（秒） <input type="number" name="target_duration_seconds" min="15" max="90" value="${esc(fieldValue(mode, "target_duration_seconds"))}" /></label></div><label>学习句式 <input name="learning_pattern" value="${esc(fieldValue(mode, "learning_pattern"))}" /></label><label>故事词（最多 3 个） <input name="learning_vocabulary" value="${esc(fieldValue(mode, "learning_vocabulary"))}" /></label><label>主题词编辑器 <textarea name="target_vocabulary" rows="3">${esc(fieldValue(mode, "target_vocabulary"))}</textarea></label></div></details>`;
    } else if(mode === "simple_theme_v1"){
      html = `${common}<div class="grid-2"><label class="pb-field-label">目标英文词 <input name="target_word" value="${esc(fieldValue(mode, "target_word", "potato"))}" /></label><label class="pb-field-label">中文释义 <input name="target_word_cn" value="${esc(fieldValue(mode, "target_word_cn", "土豆"))}" /></label></div><label class="pb-field-label">页数 <input type="number" name="page_count" min="3" max="8" value="${pages}" /></label>${templateSelect}<fieldset class="pb-learning-choice"><legend>教学目标 <span class="pb-required">*</span></legend><label>主学习词 <input name="primary_learning_word" value="${esc(fieldValue(mode, "primary_learning_word"))}" placeholder="例如：potato" /></label><p class="hint">或填写多词主题：</p><label>主题词编辑器 <textarea name="target_vocabulary" rows="3">${esc(fieldValue(mode, "target_vocabulary"))}</textarea></label></fieldset><details class="pb-advanced"><summary>教学扩展与来源参考（可选）</summary><div class="pb-field-group"><label>主题名称 <input name="topic_name" value="${esc(fieldValue(mode, "topic_name"))}" /></label><label>目标时长（秒） <input type="number" name="target_duration_seconds" min="15" max="90" value="${esc(fieldValue(mode, "target_duration_seconds"))}" /></label></div></details>`;
    } else {
      html = `${common}<div class="grid-2"><label class="pb-field-label">目标英文词 <span class="pb-required">*</span><input name="target_word" value="${esc(fieldValue(mode, "target_word", "potato"))}" /></label><label class="pb-field-label">中文释义 <input name="target_word_cn" value="${esc(fieldValue(mode, "target_word_cn", "土豆"))}" /></label></div><label class="pb-field-label">页数 <input type="number" name="page_count" min="3" max="8" value="${pages}" /></label>${templateSelect}`;
    }
    host.innerHTML = `<div data-mode-form data-mode="${mode}" class="pb-field-group">${html}<details class="pb-advanced"><summary>字幕样式（可选）</summary><label>字幕样式<select name="subtitle_style_mode"><option value="bilingual_integrated">双语融入画面左上角（推荐）</option><option value="storybook_yellow_top_v1">故事绘本黄色顶部字幕</option><option value="legacy_bottom_bar">旧版底部英文字幕</option></select></label></details></div>`;
    const selectedTemplate = q("[name=template_id]", host);
    if(selectedTemplate) selectedTemplate.value = template;
    const storySelect = q("[name=story_template_id]", host);
    if(storySelect){ storySelect.innerHTML = '<option value="">不使用内置童话</option>' + storyTemplates.map((item) => `<option value="${esc(item.story_id)}">${esc(item.title_zh)} · ${esc(item.title_en)}</option>`).join(""); storySelect.value = fieldValue(mode, "story_template_id"); }
    const sourcePanel = q("[data-source-reference]");
    if(sourcePanel) sourcePanel.hidden = mode === "legacy";
  }

  function setModeFieldsVisibility(mode){
    const meta = modeMetaFor(mode);
    const help = q("[data-mode-help]");
    if(help) help.textContent = meta.help;
    const badge = q("[data-mode-badge]");
    if(badge) badge.textContent = meta.title;
    qa("[data-mode-choice]").forEach((choice) => {
      const selected = choice.dataset.modeChoice === mode;
      choice.setAttribute("aria-selected", selected ? "true" : "false");
      choice.setAttribute("aria-checked", selected ? "true" : "false");
    });
    const modeNote = q("[data-mode-note]");
    if(modeNote) modeNote.textContent = meta.help;
  }

  function chooseMode(mode){
    const previous = q("[name=generation_mode]")?.value;
    if(previous) saveModeDraft(previous);
    const select = q("[name=generation_mode]");
    if(select) select.value = mode;
    renderModeForm(mode);
    setModeFieldsVisibility(mode);
    const firstField = q("[data-mode-form] input, [data-mode-form] textarea, [data-mode-form] select");
    if(firstField) window.setTimeout(() => firstField.focus(), 0);
  }

  function normalizeSourceLabel(source){
    const title = source.display_name || source.title || source.run_id || "未命名报告";
    const filename = source.filename || "未提供文件名";
    const status = source.status || "unknown";
    return {
      value: source.run_id,
      title,
      subtitle: `${filename} · 状态：${status}`,
      filename,
      status,
    };
  }

  function syncSourceInputs(){
    const primary = q("[name=primary_source_local_video_run_id]");
    if(primary){
      primary.innerHTML = selectedSourceIds.length
        ? selectedSourceIds.map((runId) => {
            const source = availableSources.find((item) => item.run_id === runId) || {};
            const label = normalizeSourceLabel(source);
            return `<option value="${esc(runId)}">${esc(label.title)} · ${esc(label.filename)}</option>`;
          }).join("")
        : '<option value="">先选择来源报告</option>';
      if(selectedSourceIds.includes(primary.value)){
        primary.value = primary.value;
      } else {
        primary.value = selectedSourceIds[0] || "";
      }
    }
    const chips = q("[data-selected-sources]");
    if(chips){
      chips.innerHTML = selectedSourceIds.length
        ? selectedSourceIds.map((runId) => {
            const source = availableSources.find((item) => item.run_id === runId) || {};
            const label = normalizeSourceLabel(source);
            return `<span class="chip">${esc(label.title)}<button type="button" data-remove-source="${esc(runId)}">×</button></span>`;
          }).join("")
        : '<span class="muted">还没有选择来源报告。</span>';
    }
  }

  function renderSourceOptions(){
    const box = q("[data-source-options]");
    if(!box) return;
    if(!availableSources.length){
      box.innerHTML = '<p class="muted">还没有可复用的本地视频报告。先去“本地视频拆解”跑一次，再回来选择。</p>';
      return;
    }
    box.innerHTML = availableSources.map((source) => {
      const label = normalizeSourceLabel(source);
      const checked = selectedSourceIds.includes(source.run_id) ? ' checked' : "";
      return `
        <label class="choice-chip">
          <input type="checkbox" data-source-id="${esc(source.run_id)}"${checked} />
          <span>
            <strong>${esc(label.title)}</strong><br />
            <span class="muted">标题 / 文件名 / 状态：${esc(label.title)} / ${esc(label.filename)} / ${esc(label.status)}</span>
          </span>
        </label>
      `;
    }).join("");
    qa("[data-source-id]", box).forEach((input) => {
      input.addEventListener("change", () => {
        if(input.checked){
          if(!selectedSourceIds.includes(input.dataset.sourceId) && selectedSourceIds.length < 5){
            selectedSourceIds.push(input.dataset.sourceId);
          } else if(selectedSourceIds.length >= 5){
            input.checked = false;
            setStatus("最多只能选择 5 个本地视频报告。", "error");
          }
        } else {
          selectedSourceIds = selectedSourceIds.filter((item) => item !== input.dataset.sourceId);
        }
        syncSourceInputs();
      });
    });
    syncSourceInputs();
  }

  async function loadAvailableSources(){
    const btn = q("[data-refresh-sources]");
    if(btn) btn.disabled = true;
    try {
      const payload = await api("/picturebooks/sources/local-video?limit=20&offset=0");
      availableSources = payload.sources || [];
      renderSourceOptions();
      setStatus("已刷新本地视频报告列表。", "success");
    } catch(err) {
      setStatus(err.message || String(err), "error");
    } finally {
      if(btn) btn.disabled = false;
    }
  }

  async function loadStoryTemplates(){
    const payload = await api("/picturebooks/story-templates");
    storyTemplates = payload.templates || [];
    const mode = q("[name=generation_mode]")?.value || "story_narrative_v1";
    if(mode === "story_narrative_v1") { saveModeDraft(mode); renderModeForm(mode); }
  }

  async function previewStory(){
    const payload = buildPlanPayload();
    if(!payload.story_template_id) return setStatus("请先选择内置童话模板。", "error");
    setStatus("正在预览童话故事因果链...", "running");
    try {
      const data = await api(currentProjectId ? ("/picturebooks/" + currentProjectId + "/story-preview") : "/picturebooks/story-preview", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(payload)});
      const quality = data.quality || {};
      setStatus(quality.blocking ? "故事预览发现阻塞问题。" : `故事预览通过：${data.pages.length} 页，因果链完整。`, quality.blocking ? "error" : "success");
      const list = q("[data-story-preview]");
      if(list) list.innerHTML = data.pages.map((page) => `<li>第 ${page.page_no} 页 · ${esc(page.data?.story_beat_id || "")}：${esc(page.english_sentence)}</li>`).join("");
    } catch(err) { setStatus(err.message || String(err), "error"); }
  }

  function buildPayloadForMode(){
    const mode = q("[name=generation_mode]")?.value || "legacy";
    const get = (name) => q(`[data-mode-form] [name="${name}"]`)?.value.trim() || "";
    const payload = {
      title: get("title"),
      target_word: get("target_word"),
      target_word_cn: get("target_word_cn"),
      age_range: get("age_range"),
      template_id: get("template_id") || "object_intro_4_shots",
      generation_mode: q("[name=generation_mode]")?.value || "legacy",
      page_count: Number(get("page_count") || modeMetaFor(mode).pageCount),
      subtitle_style: selectedSubtitleStyle(),
    };
    if(mode === "story_narrative_v1") Object.assign(payload, {
      topic_name: get("topic_name"), topic_brief: get("topic_brief"), primary_learning_word: get("primary_learning_word"),
      target_vocabulary: parseList(get("target_vocabulary")), target_duration_seconds: get("target_duration_seconds") ? Number(get("target_duration_seconds")) : null,
      story_template_id: get("story_template_id") || null, learning_pattern: get("learning_pattern") || null,
      learning_vocabulary: parseList(get("learning_vocabulary")).slice(0, 3), source_local_video_run_ids: selectedSourceIds.slice(),
      primary_source_local_video_run_id: q("[name=primary_source_local_video_run_id]")?.value || null,
    });
    if(mode === "simple_theme_v1") Object.assign(payload, {
      topic_name: get("topic_name"), primary_learning_word: get("primary_learning_word"), target_vocabulary: parseList(get("target_vocabulary")),
      target_duration_seconds: get("target_duration_seconds") ? Number(get("target_duration_seconds")) : null,
      source_local_video_run_ids: selectedSourceIds.slice(), primary_source_local_video_run_id: q("[name=primary_source_local_video_run_id]")?.value || null,
    });
    return payload;
  }

  function buildGenerationPayload(){ return buildPayloadForMode(); }

  function buildPlanPayload(){
    return buildGenerationPayload();
  }

  function renderPromptDetails(page){
    const sections = page.data?.prompt_sections || {};
    const prompt = Object.keys(sections).length ? JSON.stringify(sections, null, 2) : [
      page.visual_prompt,
      page.camera_prompt,
      page.action_prompt,
      "Important: do not render any text, letters, captions, logos, watermarks, UI, or subtitles inside the image.",
      "Negative prompt: " + (page.negative_prompt || ""),
    ].filter(Boolean).join("\n");
    return `
      <details class="prompt-block">
        <summary>查看完整图片 Prompt</summary>
        <div class="grid-3" style="margin-top:8px">
          <span class="hint">角色一致性：${esc(JSON.stringify(sections.character_consistency || {}))}</span>
          <span class="hint">场景主体：${esc(JSON.stringify(sections.scene || {}))}</span>
          <span class="hint">文字策略：${esc(JSON.stringify(sections.text_policy || {}))}</span>
        </div>
        <button class="btn ghost" type="button" data-copy-prompt="${esc(prompt)}">复制完整 Prompt</button>
        <pre>${esc(prompt)}</pre>
      </details>
    `;
  }

  function inferStageSummary(project, assets){
    const counts = { image: 0, audio: 0, video: 0, report: 0, zip: 0 };
    (assets || []).forEach((asset) => {
      if(asset.asset_type === "image_with_text") counts.image += 1;
      if(asset.asset_type === "audio") counts.audio += 1;
      if(asset.asset_type === "video") counts.video += 1;
      if(asset.asset_type === "report") counts.report += 1;
      if(asset.asset_type === "zip") counts.zip += 1;
    });
    return {
      plan: (project && project.status !== "draft") ? "已规划" : "待规划",
      images: counts.image ? `已出图 ${counts.image} 页` : "待生成",
      tts: counts.audio ? `已配音 ${counts.audio} 页` : "待生成",
      video: counts.video ? "已合成" : "待合成",
      qa: counts.report || counts.zip ? "可下载报告" : "待产出报告",
    };
  }

  function renderProject(data){
    const project = data.project || {};
    const pages = data.pages || [];
    const assets = data.assets || [];
    currentProject = project;
    currentProjectId = project.project_id || "";
    lastReportPath = project.report_path || lastReportPath || "";
    const outputDir = currentProjectId ? `outputs/picturebooks/${currentProjectId}/` : "outputs/picturebooks/{project_id}/";
    q("[data-current-project]").innerHTML = currentProjectId
      ? `<strong>${esc(project.title)}</strong><span class="muted">项目编号：${esc(currentProjectId)} · 当前模式：${esc(modeMetaFor(project.generation_mode || "legacy").title)} · 状态：${esc(project.status || "draft")}</span><p class="muted">产物目录：<code>${esc(outputDir)}</code></p>`
      : '<span class="muted">还没有选择项目。</span>';
    const stageSummary = inferStageSummary(project, assets);
    q("[data-stage-summary]").innerHTML = `
      <article class="storyboard-shot"><h3>1. 规划</h3><p class="muted">${esc(stageSummary.plan)}</p></article>
      <article class="storyboard-shot"><h3>2. 图片</h3><p class="muted">${esc(stageSummary.images)}</p></article>
      <article class="storyboard-shot"><h3>3. 配音</h3><p class="muted">${esc(stageSummary.tts)}</p></article>
      <article class="storyboard-shot"><h3>4. 合成</h3><p class="muted">${esc(stageSummary.video)}</p></article>
      <article class="storyboard-shot"><h3>5. 质量检查 / 来源查看 / 报告下载</h3><p class="muted">${esc(stageSummary.qa)}</p></article>
    `;
    q("[data-page-list]").innerHTML = pages.length ? pages.map((page) => `
      <article class="storyboard-shot">
        <h3>第 ${page.page_no} 页 · ${esc(page.learning_goal || "")}</h3>
        <label>英文句子
          <textarea data-page-field="english_sentence" data-page-id="${esc(page.page_id)}" rows="2">${esc(page.english_sentence || "")}</textarea>
        </label>
        <label>中文释义
          <textarea data-page-field="chinese_gloss" data-page-id="${esc(page.page_id)}" rows="2">${esc(page.chinese_gloss || "")}</textarea>
        </label>
        <label>配音文本
          <textarea data-page-field="tts_text" data-page-id="${esc(page.page_id)}" rows="2">${esc(page.tts_text || page.english_sentence || "")}</textarea>
        </label>
        <label>画面 Prompt
          <textarea data-page-field="visual_prompt" data-page-id="${esc(page.page_id)}" rows="3">${esc(page.visual_prompt || "")}</textarea>
        </label>
        <button class="btn ghost" type="button" data-save-page="${esc(page.page_id)}">保存第 ${page.page_no} 页</button>
        <p class="muted">状态：${esc(page.status || "planned")} · 字幕样式：${esc((page.data?.subtitle_style || {}).mode || (project.settings?.subtitle_style || {}).mode || "legacy_bottom_bar")}</p>
        ${renderPromptDetails(page)}
      </article>
    `).join("") : '<p class="muted">创建或选择项目后，先点「1. 规划」。</p>';
    q("[data-asset-list]").innerHTML = assets.length ? assets.map((asset) => `
      <li>${esc(asset.asset_type)} · ${esc((asset.path || "").split("/").pop() || "")}</li>
    `).join("") : '<li class="muted">暂无资产</li>';

    const brief = project.story_brief || {};
    const settings = project.settings || {};
    if(currentProjectId){
      const mode = project.generation_mode || "legacy";
      if(!isSupportedMode(mode)){
        q("[data-inspector]").innerHTML = `<article class="panel"><h3>请在专用工作台继续</h3><p class="muted">该项目属于童话漫画短片，不使用当前绘本短视频表单。</p><a class="btn" href="/picturebooks/fairy-tale-comic/view">前往童话漫画短片工作台</a></article>`;
        updateUtilityLinks();
        return;
      }
      draftsByMode[mode] = {
        title: project.title || "", target_word: project.target_word || "", target_word_cn: project.target_word_cn || "",
        age_range: project.age_range || "3-5", template_id: project.template_id || "object_intro_4_shots",
        story_template_id: project.story_template_id || "", learning_pattern: brief.learning_pattern || "",
        learning_vocabulary: (brief.learning_vocabulary || []).join(", "), page_count: String(settings.page_count || pages.length || modeMetaFor(mode).pageCount),
        topic_name: brief.topic_name || "", topic_brief: brief.topic_brief || "", primary_learning_word: brief.primary_learning_word || "",
        target_vocabulary: (brief.target_vocabulary || []).join("\n"), target_duration_seconds: brief.target_duration_seconds || "",
      };
      q("[name=generation_mode]").value = mode;
      renderModeForm(mode);
      q("[name=subtitle_style_mode]").value = ((project.style_bible || {}).subtitle_style || settings.subtitle_style || {}).mode || "bilingual_integrated";
      selectedSourceIds = (project.source_report_ids || []).slice();
      syncSourceInputs();
      renderSourceOptions();
      setModeFieldsVisibility(project.generation_mode || "legacy");
    }
    updateUtilityLinks();
  }

  async function loadProjects(){
    const data = await api("/picturebooks?limit=20&generation_mode=story_narrative_v1,simple_theme_v1,legacy");
    q("[data-project-list]").innerHTML = (data.projects || []).map((project) => `
      <button class="ghost btn" type="button" data-project-id="${esc(project.project_id)}">${esc(project.title)} · ${esc(modeMetaFor(project.generation_mode || "legacy").title)} · ${esc(project.target_word || "")}</button>
    `).join("") || '<p class="muted">暂无项目</p>';
    qa("[data-project-id]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        renderProject(await api("/picturebooks/" + btn.dataset.projectId));
        setStatus("已加载项目，可继续规划或重跑单个阶段。", "success");
      });
    });
  }

  function setTaskButtonsDisabled(disabled){
    qa("[data-picturebook-action]").forEach((btn) => { btn.disabled = disabled; });
  }

  function renderFailureRetry(task){
    const box = q("[data-failure-retry]");
    if(!box) return;
    const warnings = task.warnings || [];
    const failedPages = [];
    warnings.forEach((warning) => {
      (warning.failed_pages || []).forEach((pageNo) => {
        if(!failedPages.includes(pageNo)) failedPages.push(pageNo);
      });
    });
    if(task.status === "failed"){
      box.innerHTML = `<p class="muted">错误码：<code>${esc(task.error_code || "unknown")}</code>。失败页重试只对图片/配音阶段的局部失败生效。</p>`;
      return;
    }
    if(!failedPages.length || !currentProjectId){
      box.innerHTML = '<p class="muted">当前没有可直接重试的失败页。</p>';
      failedRetryContext = null;
      return;
    }
    failedRetryContext = {
      taskType: task.task_type,
      failedPages,
      pageIds: (currentProject?.pages || []).filter(Boolean),
    };
    box.innerHTML = `
      <p class="muted">失败页重试：第 ${esc(failedPages.join("、"))} 页。再次点击后只重跑失败页。</p>
      <button class="btn ghost" type="button" data-retry-failed-pages>失败页重试</button>
    `;
    const retry = q("[data-retry-failed-pages]");
    if(retry){
      retry.addEventListener("click", () => retryFailedPages(task));
    }
  }

  function pageIdsForFailedPages(detail, failedPages){
    const pages = detail.pages || [];
    return pages
      .filter((page) => failedPages.includes(page.page_no))
      .map((page) => page.page_id)
      .filter(Boolean);
  }

  function renderTaskCard(task, detail){
    currentTaskState = task.status || "idle";
    currentTaskType = task.task_type || "";
    const stage = TASK_STAGE_MAP[task.task_type] || task.stage || "plan";
    const code = task.error_code ? `<p class="hint">错误码：<code>${esc(task.error_code)}</code></p>` : "";
    const progress = task.progress_message || (task.status === "succeeded" ? "阶段完成，可继续下一步。" : "等待任务更新。");
    const endpoint = stage === "images"
      ? "/workbench/tasks/picturebook-images"
      : stage === "tts"
        ? "/workbench/tasks/picturebook-tts"
        : stage === "video"
          ? "/workbench/tasks/picturebook-video"
          : "/workbench/tasks/picturebook-full-pipeline";
    q("[data-task-progress]").innerHTML = `
      <article class="panel">
        <h3>运行进度</h3>
        <p class="status-badge ${task.status === "running" || task.status === "accepted" ? "is-running" : task.status === "failed" ? "is-failed" : task.status === "succeeded" ? "is-succeeded" : ""}">${esc(task.status || "idle")}</p>
        <p>${esc(progress)}</p>
        <p class="hint">阶段：${esc(STAGE_LABELS[stage] || stage)} · 任务类型：${esc(task.task_type || "")}</p>
        ${code}
        <p class="hint">任务运行时会禁用重复点击；失败后可根据错误码定位配置或素材问题。</p>
      </article>
    `;
    setTaskButtonsDisabled(ACTIVE_TASKS.has(task.status));
    if(detail && detail.project){
      renderProject(detail);
    }
    renderFailureRetry(task);
    updateUtilityLinks();
    if(TERMINAL_TASKS.has(task.status)){
      stopPolling();
      if(task.status === "failed") setStatus(`阶段失败：${task.error_message || "请查看错误码后重试。"}`, "error");
      else if(task.status === "succeeded") setStatus("阶段执行完成。", "success");
      else setStatus("任务状态已过期，请刷新项目状态。", "stale");
    }
  }

  async function pollTask(taskId){
    if(!taskId) return;
    try {
      const task = await api("/workbench/tasks/" + taskId);
      if(!PICTUREBOOK_TASK_TYPES.has(task.task_type || "")) return;
      let detail = null;
      if(currentProjectId){
        detail = await api("/picturebooks/" + currentProjectId);
      }
      renderTaskCard(task, detail);
    } catch(err) {
      setStatus(err.message || String(err), "error");
      stopPolling();
    }
  }

  function startPolling(taskId){
    stopPolling();
    currentTaskId = taskId;
    pollTask(taskId);
    pollTimer = setInterval(() => pollTask(taskId), 1800);
  }

  function stopPolling(){
    if(pollTimer){
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  async function createProject(event){
    event.preventDefault();
    const btn = event.submitter || q("[data-create-submit]");
    if(btn) btn.disabled = true;
    setStatus("正在创建绘本项目...", "running");
    try {
      const data = await api("/picturebooks", {
        method: "POST",
        headers: {"Content-Type":"application/json"},
        body: JSON.stringify(buildGenerationPayload()),
      });
      renderProject(data);
      await loadProjects();
      setStatus("项目已创建。接下来请先做 1. 规划。", "success");
    } catch(err) {
      setStatus(err.message || String(err), "error");
    } finally {
      if(btn) btn.disabled = false;
    }
  }

  async function planProject(){
    if(!currentProjectId) return setStatus("请先创建或选择项目。", "error");
    setTaskButtonsDisabled(true);
    setStatus("正在规划故事脚本、主题词和图片 Prompt...", "running");
    try {
      const data = await api(`/picturebooks/${currentProjectId}/plan`, {
        method: "POST",
        headers: {"Content-Type":"application/json"},
        body: JSON.stringify(buildPlanPayload()),
      });
      renderProject(data);
      setStatus("规划完成。可以继续执行图片、配音或一键生成。", "success");
    } catch(err) {
      setStatus(err.message || String(err), "error");
    } finally {
      if(!ACTIVE_TASKS.has(currentTaskState)) setTaskButtonsDisabled(false);
    }
  }

  function picturebookTaskPayload(stage){
    const payload = {
      project_id: currentProjectId,
      subtitle_mode: selectedSubtitleStyle().mode,
      regenerate: true,
      voice: "alloy",
      speed: 1.15,
      bgm_asset_path: q("[name=bgm_asset_path]")?.value.trim() || null,
      voice_volume: Number(q("[name=voice_volume]")?.value || 1.0),
      bgm_volume: Number(q("[name=bgm_volume]")?.value || 0.18),
      story_template_id: currentProject?.story_template_id || null,
      story_plan_version: currentProject?.story_plan_version || null,
      plan_hash: currentProject?.story_plan_hash || null,
    };
    if(stage === "video"){
      delete payload.regenerate;
      delete payload.voice;
      delete payload.speed;
    }
    return payload;
  }

  async function runStage(stage){
    if(!currentProjectId) return setStatus("请先创建或选择项目。", "error");
    if(ACTIVE_TASKS.has(currentTaskState)) return;
    const endpoint = stage === "images"
      ? "/workbench/tasks/picturebook-images"
      : stage === "tts"
        ? "/workbench/tasks/picturebook-tts"
        : stage === "video"
          ? "/workbench/tasks/picturebook-video"
          : "/workbench/tasks/picturebook-full-pipeline";
    setTaskButtonsDisabled(true);
    currentTaskState = "submitting";
    setStatus(`正在提交 ${STAGE_LABELS[stage]} 阶段任务...`, "running");
    try {
      const task = await api(endpoint, {
        method: "POST",
        headers: {"Content-Type":"application/json"},
        body: JSON.stringify(picturebookTaskPayload(stage)),
      });
      renderTaskCard(task);
      if(!TERMINAL_TASKS.has(task.status || "")) startPolling(task.task_id);
    } catch(err) {
      currentTaskState = "failed";
      setTaskButtonsDisabled(false);
      setStatus(err.message || String(err), "error");
    }
  }

  async function retryFailedPages(task){
    const failedPages = [];
    (task.warnings || []).forEach((warning) => {
      (warning.failed_pages || []).forEach((pageNo) => {
        if(!failedPages.includes(pageNo)) failedPages.push(pageNo);
      });
    });
    if(!failedPages.length || !currentProjectId){
      return setStatus("当前没有失败页可重试。", "error");
    }
    const detail = await api("/picturebooks/" + currentProjectId);
    const pageIds = pageIdsForFailedPages(detail, failedPages);
    if(!pageIds.length){
      return setStatus("没有找到对应的失败页 ID，请重新规划后再试。", "error");
    }
    const endpoint = task.task_type === "picturebook_tts"
      ? "/workbench/tasks/picturebook-tts"
      : "/workbench/tasks/picturebook-images";
    const payload = picturebookTaskPayload(task.task_type === "picturebook_tts" ? "tts" : "images");
    payload.page_ids = pageIds;
    setTaskButtonsDisabled(true);
    setStatus(`正在重试失败页：第 ${failedPages.join("、")} 页。`, "running");
    const nextTask = await api(endpoint, {
      method: "POST",
      headers: {"Content-Type":"application/json"},
      body: JSON.stringify(payload),
    });
    renderTaskCard(nextTask, detail);
    if(!TERMINAL_TASKS.has(nextTask.status || "")) startPolling(nextTask.task_id);
  }

  async function showQuality(){
    if(!currentProjectId) return setStatus("请先创建或选择项目。", "error");
    const report = await api(`/picturebooks/${currentProjectId}/quality`);
    const blocking = report.has_blocking_issues ? "存在阻塞问题" : "未发现阻塞问题";
    q("[data-inspector]").innerHTML = `
      <article class="panel">
        <h3>质量检查</h3>
        <p class="status-badge ${report.has_blocking_issues ? "is-failed" : "is-succeeded"}">${esc(blocking)}</p>
        <p class="hint">continuity：${esc(String((report.continuity_issues || []).length))} · script：${esc(String((report.script_issues || []).length))} · prompt：${esc(String((report.prompt_issues || []).length))}</p>
        <details class="diag"><summary>查看诊断详情</summary><pre>${esc(JSON.stringify(report, null, 2))}</pre></details>
      </article>
    `;
  }

  async function showSources(){
    if(!currentProjectId) return setStatus("请先创建或选择项目。", "error");
    const payload = await api(`/picturebooks/${currentProjectId}/sources`);
    const reports = payload.reports || [];
    q("[data-inspector]").innerHTML = `
      <article class="panel">
        <h3>来源查看</h3>
        <p class="muted">本地视频报告多选下拉默认展示标题 / 文件名 / 状态，不展示内部 ID 作为主文案。</p>
        ${reports.length ? reports.map((report) => `
          <div class="storyboard-shot">
            <strong>${esc(report.title || report.run_id)}</strong>
            <p class="muted">文件名：${esc(report.original_filename || report.title || "")}</p>
            <p class="muted">状态：${esc(report.analysis_status || "")}</p>
          </div>
        `).join("") : '<p class="muted">当前项目没有绑定来源报告。</p>'}
      </article>
    `;
  }

  async function savePage(pageId){
    if(!currentProjectId || !pageId) return setStatus("请先选择项目和分页。", "error");
    const fields = {};
    qa(`[data-page-id="${CSS.escape(pageId)}"]`).forEach((field) => {
      if(field.dataset.pageField) fields[field.dataset.pageField] = field.value;
    });
    const button = q(`[data-save-page="${CSS.escape(pageId)}"]`);
    if(button) button.disabled = true;
    try {
      setStatus("正在保存分页脚本…", "running");
      const payload = await api(`/picturebooks/${currentProjectId}/pages/${encodeURIComponent(pageId)}`, {
        method: "PATCH",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(fields),
      });
      renderProject(payload);
      setStatus("分页脚本已保存。重新生成图片/配音后才会应用到新资产。", "success");
    } catch(err) {
      setStatus(err.message || String(err), "error");
    } finally {
      if(button) button.disabled = false;
    }
  }

  function reportDownloadHref(){
    return currentProjectId && lastReportPath ? `/picturebooks/${encodeURIComponent(currentProjectId)}/report` : "";
  }

  function updateUtilityLinks(){
    const reportLink = q("[data-download-report]");
    if(reportLink){
      const href = reportDownloadHref();
      if(href){
        reportLink.href = href;
        reportLink.removeAttribute("aria-disabled");
      } else {
        reportLink.href = "#";
        reportLink.setAttribute("aria-disabled", "true");
      }
    }
  }

  document.addEventListener("click", async (event) => {
    const savePageButton = event.target.closest("[data-save-page]");
    if(savePageButton){
      await savePage(savePageButton.dataset.savePage || "");
      return;
    }
    const promptBtn = event.target.closest("[data-copy-prompt]");
    if(promptBtn){
      try {
        await navigator.clipboard.writeText(promptBtn.dataset.copyPrompt || "");
        setStatus("完整 Prompt 已复制。", "success");
      } catch(_err) {
        setStatus("复制失败，请手动选择 Prompt 文本。", "error");
      }
      return;
    }
    const removeSource = event.target.closest("[data-remove-source]");
    if(removeSource){
      selectedSourceIds = selectedSourceIds.filter((item) => item !== removeSource.dataset.removeSource);
      renderSourceOptions();
    }
  });

  document.addEventListener("DOMContentLoaded", function(){
    q("[data-create-picturebook]").addEventListener("submit", createProject);
    q("[name=generation_mode]").addEventListener("change", (event) => chooseMode(event.target.value));
    qa("[data-mode-choice]").forEach((choice) => choice.addEventListener("click", () => chooseMode(choice.dataset.modeChoice)));
    qa("[data-mode-choice]").forEach((choice) => choice.addEventListener("keydown", (event) => {
      const cards = qa("[data-mode-choice]");
      const index = cards.indexOf(choice);
      if(event.key === "ArrowRight" || event.key === "ArrowDown") { event.preventDefault(); const next = cards[index + 1] || cards[0]; next.focus(); chooseMode(next.dataset.modeChoice); }
      if(event.key === "ArrowLeft" || event.key === "ArrowUp") { event.preventDefault(); const previous = cards[index - 1] || cards[cards.length - 1]; previous.focus(); chooseMode(previous.dataset.modeChoice); }
    }));
    q("[data-plan]").addEventListener("click", planProject);
    q("[data-story-preview-action]")?.addEventListener("click", previewStory);
    q("[data-stage-images]").addEventListener("click", () => runStage("images"));
    q("[data-stage-tts]").addEventListener("click", () => runStage("tts"));
    q("[data-stage-video]").addEventListener("click", () => runStage("video"));
    q("[data-stage-full]").addEventListener("click", () => runStage("full"));
    q("[data-quality]").addEventListener("click", showQuality);
    q("[data-sources]").addEventListener("click", showSources);
    q("[data-refresh-sources]").addEventListener("click", loadAvailableSources);
    chooseMode(q("[name=generation_mode]").value || "story_narrative_v1");
    loadProjects().catch((err) => setStatus(err.message || String(err), "error"));
    loadAvailableSources().catch((err) => setStatus(err.message || String(err), "error"));
    loadStoryTemplates().catch((err) => setStatus(err.message || String(err), "error"));
    api("/workbench/tasks/latest").then((payload) => {
      const task = payload.task;
      if(!task || !PICTUREBOOK_TASK_TYPES.has(task.task_type || "")) return;
      currentTaskId = task.task_id;
      currentTaskType = task.task_type;
      currentTaskState = task.status || "idle";
      renderTaskCard(task);
      if(!TERMINAL_TASKS.has(task.status || "")) startPolling(task.task_id);
    }).catch(() => {});
  });
})();
"""


def render_picturebooks_page(payload: dict) -> str:
    mode_meta = {}
    for mode in ("story_narrative_v1", "simple_theme_v1", "legacy"):
        config = get_mode_display_config(mode)
        mode_meta[mode] = {
            "title": config["display_name"],
            "help": config["description"],
            "pageCount": config["default_page_count"],
        }
    body = """
    <style>
      .pb-workbench { --pb-ink: #172033; --pb-muted: #667085; --pb-line: #e5ded2; --pb-paper: #fffdf8; --pb-coral: #e56d4e; --pb-sage: #6b8f71; --pb-blue: #5574b8; }
      .pb-hero { position: relative; overflow: hidden; padding: 28px 30px; background: linear-gradient(115deg, #172033 0%, #263a52 58%, #466a68 100%); color: #fffaf2; }
      .pb-hero:after { content: "✦"; position: absolute; right: 34px; top: 12px; color: #ffbd77; font-size: 92px; opacity: .72; transform: rotate(12deg); }
      .pb-hero h2 { margin: 0 0 7px; font-size: clamp(23px, 3vw, 34px); letter-spacing: -.045em; }
      .pb-hero p { max-width: 660px; margin: 0; color: rgba(255,250,242,.75); line-height: 1.65; }
      .pb-kicker { margin: 0 0 10px; color: #ffbd77; text-transform: uppercase; letter-spacing: .16em; font-size: 10px; font-weight: 900; }
      .pb-config { display: grid; gap: 14px; }
      .pb-section { padding: 22px; border: 1px solid var(--pb-line); background: var(--pb-paper); border-radius: 24px; box-shadow: 0 15px 35px rgba(41, 34, 25, .07); }
      .pb-section-head { display: flex; align-items: baseline; justify-content: space-between; gap: 15px; margin-bottom: 15px; }
      .pb-section-head h3 { margin: 0; color: var(--pb-ink); font-size: 18px; letter-spacing: -.03em; }
      .pb-section-head p { margin: 0; color: var(--pb-muted); font-size: 12px; }
      .pb-mode-select { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); }
      .pb-mode-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }
      .pb-mode-card { position: relative; min-height: 145px; padding: 18px; text-align: left; border: 1px solid var(--pb-line); border-radius: 18px; background: #fff; color: var(--pb-ink); cursor: pointer; transition: transform .18s ease, border-color .18s ease, box-shadow .18s ease; }
      .pb-mode-card:before { content: ""; position: absolute; inset: 0 0 auto; height: 5px; border-radius: 18px 18px 0 0; background: var(--pb-coral); }
      .pb-mode-card[data-mode-choice="simple_theme_v1"]:before { background: var(--pb-sage); }
      .pb-mode-card[data-mode-choice="legacy"]:before { background: var(--pb-blue); }
      .pb-mode-card:hover { transform: translateY(-2px); box-shadow: 0 10px 22px rgba(32, 41, 59, .1); }
      .pb-mode-card[aria-selected="true"] { border-color: var(--pb-ink); box-shadow: 0 0 0 3px rgba(229,109,78,.18), 0 14px 25px rgba(32,41,59,.12); }
      .pb-mode-card .pb-mode-icon { display: block; margin-bottom: 18px; color: var(--pb-coral); font-size: 24px; }
      .pb-mode-card[data-mode-choice="simple_theme_v1"] .pb-mode-icon { color: var(--pb-sage); }
      .pb-mode-card[data-mode-choice="legacy"] .pb-mode-icon { color: var(--pb-blue); }
      .pb-mode-card strong { display: block; margin-bottom: 5px; font-size: 16px; }
      .pb-mode-card span:last-child { color: var(--pb-muted); font-size: 12px; line-height: 1.5; }
      .pb-mode-note { margin: 12px 0 0; padding: 11px 13px; border-radius: 11px; background: #f7f0e6; color: var(--pb-muted); font-size: 12px; line-height: 1.55; }
      .pb-field-group { display: grid; gap: 13px; padding-top: 3px; }
      .pb-field-group[hidden] { display: none; }
      .pb-advanced { padding: 13px; border: 1px solid var(--pb-line); border-radius: 14px; background: #fbf7ef; }
      .pb-advanced summary { cursor: pointer; color: var(--pb-ink); font-size: 13px; font-weight: 800; }
      .pb-advanced .pb-field-group { margin-top: 13px; }
      .pb-learning-choice { display: grid; gap: 10px; margin: 0; padding: 14px; border: 1px solid var(--pb-line); border-radius: 14px; }
      .pb-learning-choice legend { padding: 0 5px; color: var(--pb-ink); font-size: 13px; font-weight: 800; }
      .pb-mode-card:focus-visible { outline: 3px solid rgba(229,109,78,.45); outline-offset: 3px; }
      .pb-field-label { color: var(--pb-ink); }
      .pb-field-label small { color: var(--pb-muted); font-weight: 500; }
      .pb-required { color: var(--pb-coral); }
      .pb-divider { height: 1px; margin: 3px 0; background: var(--pb-line); }
      .pb-actions { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
      .pb-actions .submit-row { margin: 0; }
      .pb-preview-box { margin-top: 0; background: #f8f4ec; border: 1px dashed #cdbfae; }
      @media (max-width: 760px) { .pb-mode-grid { grid-template-columns: 1fr; } .pb-hero { padding: 22px; } .pb-section { padding: 17px; } }
      @media (prefers-reduced-motion: reduce) { .pb-mode-card { transition: none; } }
    </style>
    <section class="panel pb-hero">
      <p class="pb-kicker">Picturebook atelier · 创作配方</p>
      <h2>先选故事的骨架，再决定它怎么长出来</h2>
      <p>不同绘本类型不是同一张表单换个名字。选择一种创作配方，页面只会展示真正影响这类绘本的配置；你可以先预览，再规划和生成。</p>
      <p class="muted" style="margin-top:14px">需要完整童话漫画短片（完整故事 -> 自动分集 -> 漫画分镜）？前往 <a href="/picturebooks/fairy-tale-comic/view">童话漫画短片独立工作台</a>。</p>
    </section>
    <div class="pb-workbench">
    <section class="grid-2">
      <section class="panel">
        <div class="pb-section-head"><h3>01 · 选择创作配方</h3><p>配置会随类型切换</p></div>
        <form data-create-picturebook class="task-form">
          <select class="pb-mode-select" name="generation_mode" aria-label="创作模式">
            <option value="story_narrative_v1">连续故事</option><option value="simple_theme_v1">简单主题</option><option value="legacy">旧版单词卡</option>
          </select>
          <div class="pb-mode-grid" role="tablist" aria-label="绘本创作类型">
            <button class="pb-mode-card" data-mode-choice="story_narrative_v1" aria-selected="true" aria-checked="true" role="radio" type="button"><span class="pb-mode-icon">✦</span><strong>连续故事</strong><span>有角色、冲突和结尾，适合童话与连续英文绘本。</span></button>
            <button class="pb-mode-card" data-mode-choice="simple_theme_v1" aria-selected="false" aria-checked="false" role="radio" type="button"><span class="pb-mode-icon">◒</span><strong>简单主题</strong><span>围绕一个词或生活主题，快速做认知与跟读内容。</span></button>
            <button class="pb-mode-card" data-mode-choice="legacy" aria-selected="false" aria-checked="false" role="radio" type="button"><span class="pb-mode-icon">▦</span><strong>旧版单词卡</strong><span>保留旧流程，用于快速回归和单词卡生成。</span></button>
          </div>
          <p class="pb-mode-note" data-mode-note>适合复刻本地视频报告的连续叙事。建议 7-10 页，填写故事 brief、主学习词和目标时长。</p>
          <div class="pb-divider"></div>
          <div class="pb-section-head"><h3>02 · 创作内容</h3><p>只显示当前类型需要的内容</p></div>
          <div data-mode-form-host aria-live="polite"></div>
          <div class="pb-actions">
          <p class="hint"><span data-mode-badge>连续故事</span> · 先保存项目，再预览或规划。</p>
          <div class="submit-row">
            <button class="btn primary" data-create-submit type="submit">新建项目</button>
            <button class="btn ghost" data-story-preview-action type="button">故事预览</button>
            <button class="btn ghost" data-plan data-picturebook-action type="button">1. 规划</button>
          </div>
          </div>
        </form>
      </section>

      <section class="panel" data-source-reference>
        <h2>来源报告与回归入口</h2>
        <p class="muted">本地视频报告多选下拉显示标题 / 文件名 / 状态，不展示内部 ID 作为主文案；需要时仍可在诊断区追到具体来源。</p>
        <div class="submit-row">
          <button class="btn ghost" type="button" data-refresh-sources>刷新本地视频报告</button>
        </div>
        <div class="field-stack" data-source-options>
          <p class="muted">加载中...</p>
        </div>
        <label>主参考报告
          <select name="primary_source_local_video_run_id">
            <option value="">先选择来源报告</option>
          </select>
        </label>
        <div data-selected-sources><span class="muted">还没有选择来源报告。</span></div>
        <p class="hint">旧版回归：不选来源报告也可以直接走旧版单词卡或简单主题流程。</p>
      </section>
    </section>

    <section class="panel pb-preview-box">
      <h2>故事结构预览</h2>
      <p class="muted">先预览再规划，确认故事有起因、行动、障碍、转折、结果和复习，不会直接生成图片。</p>
      <ol data-story-preview><li class="muted">尚未预览</li></ol>
    </section>

    <section class="grid-2">
      <section class="panel">
        <h2>当前项目与阶段推进</h2>
        <div data-current-project><span class="muted">还没有选择项目。</span></div>
        <p class="muted">默认产物目录：<code>outputs/picturebooks/{project_id}/</code></p>
        <div class="grid-3" data-stage-summary>
          <article class="storyboard-shot"><h3>1. 规划</h3><p class="muted">待规划</p></article>
          <article class="storyboard-shot"><h3>2. 图片</h3><p class="muted">待生成</p></article>
          <article class="storyboard-shot"><h3>3. 配音</h3><p class="muted">待生成</p></article>
          <article class="storyboard-shot"><h3>4. 合成</h3><p class="muted">待合成</p></article>
          <article class="storyboard-shot"><h3>5. 质量检查 / 来源查看 / 报告下载</h3><p class="muted">待产出报告</p></article>
        </div>
        <div class="stacked-form">
          <label>本地 BGM 路径（可选）<input name="bgm_asset_path" placeholder="~/Music/bgm.wav" /></label>
          <div class="grid-2">
            <label>人声音量 <input type="number" name="voice_volume" value="1.0" min="0" max="2" step="0.05" /></label>
            <label>BGM 音量 <input type="number" name="bgm_volume" value="0.18" min="0" max="1" step="0.01" /></label>
          </div>
        </div>
        <div class="submit-row">
          <button class="btn ghost" type="button" data-stage-images data-picturebook-action>2. 图片</button>
          <button class="btn ghost" type="button" data-stage-tts data-picturebook-action>3. 配音</button>
          <button class="btn ghost" type="button" data-stage-video data-picturebook-action>4. 合成</button>
          <button class="btn primary" type="button" data-stage-full data-picturebook-action>一键生成</button>
        </div>
        <div class="submit-row">
          <button class="btn ghost" type="button" data-quality>质量检查</button>
          <button class="btn ghost" type="button" data-sources>查看来源</button>
          <a class="btn ghost" href="#" data-download-report aria-disabled="true">下载报告</a>
        </div>
        <p data-picturebook-status class="status-badge">等待操作</p>
      </section>

      <section class="panel">
        <h2>进度、错误码与失败页重试</h2>
        <div data-task-progress>
          <article class="panel">
            <h3>运行进度</h3>
            <p class="muted">任务运行时会禁用重复点击，进度与错误码会显示在这里。</p>
          </article>
        </div>
        <div data-failure-retry><p class="muted">当前没有可直接重试的失败页。</p></div>
        <div data-inspector>
          <article class="panel">
            <h3>检查区</h3>
            <p class="muted">这里会显示质量检查、来源查看和失败页诊断内容。</p>
          </article>
        </div>
      </section>
    </section>

    <section class="grid-2">
      <section class="panel">
        <h2>项目列表</h2>
        <div class="stacked-form" data-project-list><p class="muted">加载中...</p></div>
      </section>
      <section class="panel">
        <h2>分页脚本</h2>
        <div data-page-list><p class="muted">创建或选择项目后，先点「1. 规划」。</p></div>
      </section>
    </section>

    <section class="panel">
      <h2>资产清单</h2>
      <ul data-asset-list><li class="muted">暂无资产</li></ul>
      <p class="muted">保持旧页面回归：仍然支持目标英文词、中文释义、页数、手绘蜡笔模板、旧版字幕样式，以及每页展开“查看完整图片 Prompt / 复制完整 Prompt”。</p>
    </section>
    </div>
    """
    return render_app_shell(
        active="picturebooks",
        title="绘本工作台",
        subtitle="用中文、模式化、可理解流程把绘本短视频从 brief 推到图片、配音、合成与质量检查。",
        body_html=f"<script>window.__picturebookModeMeta = {json.dumps(mode_meta, ensure_ascii=False)};</script>"
        + body,
        payload=payload,
        extra_js=_PICTUREBOOK_JS,
    )
