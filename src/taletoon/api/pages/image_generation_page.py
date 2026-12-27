"""The image tool: ``/images/generate/view``.

One prompt, up to 16 reference images, several models side by side. The page
sends one request per chosen model; the server records every finished run, so
the history and the large view read from ``/images/history``.
"""

from html import escape
import re

from taletoon.api.ui.layout import render_app_shell
from taletoon.image_generation.schemas import DEFAULT_TIMEOUT_SECONDS

_CSS = """
.ig-layout { display: flex; flex-wrap: wrap; align-items: flex-start; gap: var(--space-6); }
.ig-form { flex: 1 1 360px; max-width: 420px; display: flex; flex-direction: column; gap: 20px; }
.ig-form > label { margin-top: 0; }
.ig-form.is-dropping { border-color: var(--brand); box-shadow: 0 0 0 2px var(--brand); }
.ig-side { flex: 2 1 480px; min-width: 0; display: flex; flex-direction: column; gap: var(--space-6); }
.ig-side h2, .ig-info h2 { margin: 0; font: 600 18px/24px var(--font-sans); }
.ig-row { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: var(--space-2); }
.ig-label { font: 500 12px/16px var(--font-sans); letter-spacing: .02em; color: var(--ink-muted); }
.ig-refs { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: var(--space-2); margin: var(--space-2) 0; }
.ig-ref { position: relative; aspect-ratio: 1 / 1; border: 1px solid var(--border); border-radius: var(--radius-sm); overflow: hidden; cursor: grab; }
.ig-ref img { display: block; width: 100%; height: 100%; object-fit: cover; pointer-events: none; }
.ig-ref.is-dragging { opacity: .4; }
.ig-ref > span { position: absolute; left: 4px; bottom: 4px; padding: 0 6px; border-radius: 4px; background: var(--nav); color: var(--on-nav); font-size: 12px; line-height: 18px; }
.ig-ref > button { position: absolute; top: 2px; right: 2px; width: 24px; height: 24px; padding: 0; border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--surface); color: var(--ink); font-size: 14px; line-height: 1; cursor: pointer; }
.ig-add { aspect-ratio: 1 / 1; display: grid; place-content: center; justify-items: center; gap: 2px; padding: 0; border: 1px dashed var(--control-border); border-radius: var(--radius-sm); background: var(--canvas); color: var(--ink-muted); font: 500 12px/16px var(--font-sans); cursor: pointer; }
.ig-add b { font: 400 20px/20px var(--font-sans); }
.ig-models { margin: 0; padding: 0; border: 0; min-width: 0; }
.ig-models legend { padding: 0 0 var(--space-2); }
.ig-models > div { border: 1px solid var(--border); border-radius: var(--radius-sm); overflow: hidden; }
.ig-model { display: flex; align-items: center; gap: 10px; min-height: 44px; padding: 4px var(--space-3); color: var(--ink); font: 500 14px/20px var(--font-sans); letter-spacing: 0; cursor: pointer; }
.ig-model + .ig-model { border-top: 1px solid var(--border); }
.ig-model:has(input:checked) { background: var(--brand-soft); }
.ig-model input { flex: none; margin: 0; }
.ig-model .name { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.ig-model .note { font-weight: 400; font-size: 12px; color: var(--ink-muted); }
.ig-model .note.warn { color: var(--warning); }
.ig-options { display: grid; grid-template-columns: minmax(0, 1.5fr) minmax(0, 1fr) minmax(0, 1fr); gap: var(--space-3); }
.ig-options select { padding: 0 var(--space-2); }
.ig-form details label { margin-top: var(--space-3); }
.ig-submit { width: 100%; min-height: 44px; }
.ig-sum { margin: var(--space-2) 0 0; text-align: center; font-size: 12px; line-height: 16px; color: var(--ink-subtle); }
.ig-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(280px, 100%), 1fr)); gap: var(--space-4); margin-top: var(--space-4); }
.ig-card { min-width: 0; display: flex; flex-direction: column; gap: 10px; }
.ig-frame { width: 100%; padding: 0; border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--surface-sunken); overflow: hidden; }
button.ig-frame { cursor: zoom-in; }
.ig-frame img { display: block; width: 100%; height: 100%; object-fit: contain; }
.ig-wait { display: grid; place-content: center; justify-items: center; gap: 4px; padding: var(--space-4); text-align: center; font-size: 12px; line-height: 18px; color: var(--ink-muted); }
.ig-wait strong { font: 500 14px/20px var(--font-sans); color: var(--ink); }
.ig-failed { min-height: 180px; display: grid; align-content: center; gap: 4px; padding: var(--space-4); border-color: transparent; background: var(--danger-soft); color: var(--ink-muted); overflow-wrap: anywhere; }
.ig-failed strong { color: var(--danger); font-weight: 600; }
.ig-card .name { font-weight: 600; overflow-wrap: anywhere; }
.ig-meta { font-size: 12px; line-height: 18px; color: var(--ink-subtle); }
.ig-actions { display: flex; flex-wrap: wrap; gap: var(--space-2); }
.ig-past { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-3) var(--space-4); padding: 14px 0; border-top: 1px solid var(--border); }
.ig-past:first-child { margin-top: var(--space-2); }
.ig-thumbs { display: flex; flex-wrap: wrap; gap: 6px; }
.ig-thumbs button { width: 96px; height: 54px; padding: 0; border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--surface-sunken); overflow: hidden; cursor: zoom-in; }
.ig-thumbs img { display: block; width: 100%; height: 100%; object-fit: cover; }
.ig-past .text { flex: 1 1 200px; min-width: 0; }
.ig-past .text > div:first-child { font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ig-start { min-height: 320px; display: grid; place-content: center; justify-items: center; gap: var(--space-3); }
.ig-start p { margin: 0; }
.ig-view-main { flex: 3 1 480px; min-width: 0; display: flex; flex-direction: column; gap: var(--space-4); }
.ig-view-main > .ig-frame img { max-height: 76vh; }
.ig-view-main .ig-thumbs button { width: 168px; height: auto; aspect-ratio: 16 / 9; cursor: pointer; }
.ig-view-main .ig-thumbs button[aria-pressed="true"] { border-color: var(--brand); box-shadow: 0 0 0 1px var(--brand); }
.ig-view-main figure { margin: 0; max-width: 168px; font-size: 12px; line-height: 18px; overflow-wrap: anywhere; }
.ig-info { flex: 1 1 320px; display: flex; flex-direction: column; gap: var(--space-4); }
.ig-info h2 { overflow-wrap: anywhere; }
.ig-info > .stack { display: grid; gap: var(--space-2); }
.ig-info dl { margin: 0; }
.ig-info dl > div { display: grid; grid-template-columns: 72px minmax(0, 1fr); gap: var(--space-3); padding: 10px 0; border-top: 1px solid var(--border); }
.ig-info dt { color: var(--ink-subtle); }
.ig-info dd { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; }
.ig-info dd .ig-thumbs button { width: 64px; height: 36px; cursor: default; }
.ig-info dd .ig-thumbs img { border-radius: 4px; width: 64px; height: 36px; border: 1px solid var(--border); }
.ig-tip { display: grid; justify-items: start; gap: var(--space-2); padding: var(--space-3); border-radius: var(--radius-sm); background: var(--canvas); }
.ig-tip code { padding: 0; background: none; overflow-wrap: anywhere; }
@media (max-width: 900px) { .ig-form { max-width: none; } }
"""

_JS = r"""
(function () {
  const root = document.querySelector("[data-ig]");
  if (!root) return;
  const { L, esc, duration, ago, en } = window.PV;
  const config = window.__WORKBENCH__;
  const $ = (selector) => root.querySelector(selector);
  const form = $("[data-ig-form]"), prompt = $("[data-ig-prompt]"), refsBox = $("[data-ig-refs]");
  const picker = $("[data-ig-files]"), errorBox = $("[data-ig-error]"), submit = $("[data-ig-submit]");
  const TYPES = { "image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp" };

  let refs = [];        // [{file, url}] in the order the model sees them
  let current = null;   // {id, runs: [{key, model, count, settings, status, ...}]}
  let batches = [];     // finished work, from the server
  let dragged = null;
  let shown = "";       // the image open in the large view

  const imageUrl = (name) => "/images/generated/" + encodeURIComponent(name);
  const referenceUrl = (name) => "/images/references/" + encodeURIComponent(name);
  const fail = (text) => { errorBox.textContent = text || ""; };
  const count = (n, zh, one, many) => en ? n + " " + (n === 1 ? one : many) : n + " " + zh;
  const seconds = (value) => duration(Math.max(1, value));
  const newId = () => Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 10);

  // ---- reference images
  function renderRefs() {
    refsBox.querySelectorAll(".ig-ref").forEach((node) => node.remove());
    const add = $("[data-ig-add]");
    refs.forEach((ref, index) => {
      const label = L("图 ", "Image ") + (index + 1);
      const node = document.createElement("div");
      node.className = "ig-ref";
      node.draggable = true;
      node.tabIndex = 0;
      node.setAttribute("role", "group");
      node.setAttribute("aria-label", label + L("，按左右方向键调整顺序", ", use the left and right arrow keys to reorder"));
      node.innerHTML = '<img alt="" src="' + ref.url + '"><span>' + label + '</span><button type="button" aria-label="' +
        L("移除", "Remove ") + label + '">×</button>';
      node.querySelector("button").onclick = () => { URL.revokeObjectURL(ref.url); refs.splice(index, 1); renderRefs(); };
      node.ondragstart = (event) => { dragged = index; node.classList.add("is-dragging"); event.dataTransfer.effectAllowed = "move"; event.dataTransfer.setData("text/plain", label); };
      node.ondragend = () => { dragged = null; node.classList.remove("is-dragging"); };
      node.ondragover = (event) => { if (dragged !== null) event.preventDefault(); };
      node.ondrop = (event) => { if (dragged === null) return; event.preventDefault(); event.stopPropagation(); move(dragged, index); };
      node.onkeydown = (event) => {
        if (event.target !== node) return;
        const step = event.key === "ArrowLeft" ? -1 : event.key === "ArrowRight" ? 1 : 0;
        if (!step || !refs[index + step]) return;
        event.preventDefault();
        move(index, index + step);
        refsBox.querySelectorAll(".ig-ref")[index + step].focus();
      };
      refsBox.insertBefore(node, add);
    });
    add.hidden = refs.length >= config.max_references;
    $("[data-ig-ref-count]").textContent = refs.length + " / " + config.max_references;
  }
  function move(from, to) { refs.splice(to, 0, refs.splice(from, 1)[0]); dragged = null; renderRefs(); }
  function addFiles(files) {
    fail("");
    for (const file of files) {
      if (!TYPES[file.type]) { fail(L("参考图只支持 PNG、JPG 和 WEBP。", "Reference images must be PNG, JPG or WEBP.")); continue; }
      if (file.size > config.max_upload_bytes) { fail(L("有图片超过 10 MB，没有加入。", "An image over 10 MB was not added.")); continue; }
      if (refs.length >= config.max_references) { fail(L("参考图最多 " + config.max_references + " 张。", "You can add up to " + config.max_references + " reference images.")); break; }
      refs.push({ file: file, url: URL.createObjectURL(file) });
    }
    renderRefs();
  }
  async function fileFrom(url) {
    const response = await fetch(url);
    if (!response.ok) throw new Error(L("这张图已经不在了。", "This image is no longer there."));
    const blob = await response.blob();
    return new File([blob], "image" + (TYPES[blob.type] || ".png"), { type: blob.type });
  }
  $("[data-ig-add]").onclick = () => picker.click();
  picker.onchange = () => { addFiles(picker.files); picker.value = ""; };
  const hasFiles = (event) => event.dataTransfer && Array.from(event.dataTransfer.types).includes("Files");
  form.addEventListener("dragover", (event) => { if (hasFiles(event)) { event.preventDefault(); form.classList.add("is-dropping"); } });
  form.addEventListener("dragleave", (event) => { if (!form.contains(event.relatedTarget)) form.classList.remove("is-dropping"); });
  form.addEventListener("drop", (event) => { form.classList.remove("is-dropping"); if (hasFiles(event)) { event.preventDefault(); addFiles(event.dataTransfer.files); } });
  document.addEventListener("paste", (event) => {
    const files = Array.from((event.clipboardData && event.clipboardData.files) || []);
    if (files.length && !$("[data-ig-work]").hidden) { event.preventDefault(); addFiles(files); }
  });

  // ---- settings
  const chosenModels = () => Array.from(form.querySelectorAll('input[name="model"]:checked')).map((input) => input.value);
  const settings = () => ({
    prompt: prompt.value.trim(), size: form.elements.size.value, quality: form.elements.quality.value,
    count: Number(form.elements.count.value), timeout: form.elements.timeout.value, files: refs.map((ref) => ref.file),
  });
  const busy = () => !!current && current.runs.some((run) => run.status === "running");
  function renderSubmit() {
    const models = chosenModels().length, each = Number(form.elements.count.value), total = models * each;
    submit.disabled = !models || busy();
    submit.textContent = busy() ? L("正在画…", "Drawing…") : models ? L("生成 " + total + " 张图", "Generate " + count(total, "", "image", "images")) : L("先选一个模型", "Choose a model first");
    let sum = models ? L(models + " 个模型 × 每个 " + each + " 张，按 " + total + " 张计费", count(models, "", "model", "models") + " × " + each + " each, billed as " + count(total, "", "image", "images")) : "";
    if (total && config.price_image) sum += L("，约 ", ", about ") + (total * config.price_image).toFixed(2) + " " + config.currency;
    $("[data-ig-sum]").textContent = sum;
  }
  form.addEventListener("change", renderSubmit);

  // ---- running
  async function send(run) {
    const batch = current;
    run.status = "running";
    run.started = Date.now();
    run.abort = new AbortController();
    render();
    const body = new FormData();
    body.append("batch_id", batch.id);
    body.append("model", run.model);
    for (const name of ["prompt", "size", "quality", "count", "timeout"]) body.append(name, run.settings[name]);
    run.settings.files.forEach((file) => body.append("images", file));
    try {
      const response = await fetch("/images/generate", { method: "POST", body: body, signal: run.abort.signal });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw data.detail || L("服务没有回应，请看一下终端里的报错。", "The server did not answer. Check the terminal for errors.");
      run.status = "done";
      run.result = data.run;
    } catch (problem) {
      if (run.abort.signal.aborted) run.status = "left";
      else {
        run.status = "failed";
        run.problem = typeof problem === "string" ? { title: L("没有画成", "Not drawn"), message: window.T(problem) }
          : problem instanceof Error ? { title: L("连不上 TaleToon", "Could not reach TaleToon"), message: L("确认服务还在运行，然后重试。", "Check that the server is still running, then try again.") }
          : { title: L(problem.title, problem.title_en), message: L(problem.message, problem.message_en), fix: L(problem.fix, problem.fix_en) };
      }
    }
    if (run.status === "done") await loadHistory();
    render();
  }
  function start(models, chosen) {
    fail("");
    if (!chosen.prompt && !chosen.files.length) { fail(L("先写一段提示词。", "Write a prompt first.")); prompt.focus(); return; }
    current = { id: newId(), runs: models.map((model, index) => ({ key: String(index), model: model, settings: chosen, status: "running", started: Date.now() })) };
    current.runs.forEach(send);
    renderHistory();
  }
  form.addEventListener("submit", (event) => { event.preventDefault(); if (!busy()) start(chosenModels(), settings()); });

  // ---- rendering
  const ratio = (size) => /^\d+x\d+$/.test(size) ? size.replace("x", " / ") : "16 / 9";
  const button = (action, text, extra) => '<button type="button" class="btn" data-do="' + action + '" ' + (extra || "") + '>' + text + '</button>';
  function runCards(run) {
    const frame = 'style="aspect-ratio: ' + ratio(run.settings.size) + '"', key = 'data-run="' + run.key + '"';
    const head = (note) => '<div class="ig-row"><span class="name">' + esc(run.model) + '</span><span class="ig-meta">' + note + '</span></div>';
    if (run.status === "done") return run.result.images.map((name) =>
      '<article class="ig-card"><button type="button" class="ig-frame" ' + frame + ' data-open="' + esc(name) + '" aria-label="' + L("放大查看", "View large") + '"><img alt="' + esc(run.model) + '" src="' + imageUrl(name) + '"></button>' +
      head(L("用时 ", "Took ") + seconds(run.result.seconds)) + '<div class="ig-actions"><a class="btn" href="' + imageUrl(name) + '?download=1">' + L("下载", "Download") + '</a>' +
      button("reference", L("当作参考图", "Use as reference"), 'data-image="' + esc(name) + '"') + '</div></article>').join("");
    if (run.status === "running") return '<article class="ig-card"><div class="ig-frame ig-wait" ' + frame + '><strong>' + L("正在画", "Drawing") + '</strong><span>' + L("已等待 ", "Waited ") + '<span data-since="' + run.started + '">' + seconds((Date.now() - run.started) / 1000) + '</span></span><span>' + L("复杂画面可能要几分钟", "Detailed pictures can take a few minutes") + '</span></div>' +
      head(run.settings.count > 1 ? count(run.settings.count, "张", "image", "images") : "") + '<div class="ig-actions">' + button("leave", L("不等了", "Stop waiting"), key) + '</div></article>';
    if (run.status === "left") return '<article class="ig-card"><div class="ig-frame ig-wait" ' + frame + '><strong>' + L("已经不等这张了", "No longer waiting") + '</strong><span>' + L("请求已经发出，仍可能计费。画好后刷新页面，会出现在历史记录里。", "The request was already sent and may still be billed. If it finishes, it appears in the history after a refresh.") + '</span></div>' + head("") + '</article>';
    return '<article class="ig-card"><div class="ig-frame ig-failed" role="alert"><strong>' + esc(run.problem.title) + '</strong><span>' + esc(run.problem.message) + '</span>' + (run.problem.fix ? '<span>' + esc(run.problem.fix) + '</span>' : '') + '</div>' +
      head(L("没有出图", "No image")) + '<div class="ig-actions">' + button("retry", L("只重试这一个", "Retry this one"), key) + '</div></article>';
  }
  function render() {
    const panel = $("[data-ig-current]");
    panel.hidden = !current;
    if (current) {
      const by = (status) => current.runs.filter((run) => run.status === status).length;
      const done = by("done"), failed = by("failed"), all = current.runs.length, badge = $("[data-ig-badge]");
      badge.dataset.state = busy() ? "running" : failed ? "attention" : done ? "done" : "paused";
      badge.textContent = busy() ? L("生成中，已完成 " + (all - by("running")) + " / " + all, "Drawing, " + (all - by("running")) + " of " + all + " finished")
        : failed ? L("完成 " + done + " 个，失败 " + failed + " 个", done + " done, " + failed + " failed") : done ? L("已完成", "Done") : L("已停止等待", "Stopped waiting");
      $("[data-ig-results]").innerHTML = current.runs.map(runCards).join("");
    }
    renderSubmit();
    renderStart();
  }
  function renderStart() { $("[data-ig-start]").hidden = !!current || batches.length > 0; }
  const shortModel = (name) => name.replace(/^gpt-image-/, "");
  const promptText = (run) => run.prompt || L("（没有提示词，按参考图画）", "(no prompt, drawn from the references)");
  const refsText = (run) => run.references.length ? count(run.references.length, "张参考图", "reference", "references") : L("没有参考图", "no references");
  function renderHistory() {
    const past = batches.filter((runs) => !current || runs[0].batch_id !== current.id);
    $("[data-ig-history]").hidden = !past.length;
    $("[data-ig-past]").innerHTML = past.map((runs) => {
      const run = runs[0], models = Array.from(new Set(runs.map((item) => item.model)));
      return '<article class="ig-past"><div class="ig-thumbs">' + runs.flatMap((item) => item.images.map((name) => '<button type="button" data-open="' + esc(name) + '" aria-label="' + L("放大查看", "View large") + '"><img loading="lazy" alt="' + esc(item.model) + '" src="' + imageUrl(name) + '"></button>')).slice(0, 4).join("") +
        '</div><div class="text"><div>' + esc(promptText(run)) + '</div><div class="ig-meta">' + esc([ago(run.created_at), models.map(shortModel).join(L("、", ", ")), refsText(run)].join(" · ")) + '</div></div>' +
        button("reuse", L("再用一次", "Use again"), 'data-batch="' + esc(run.batch_id) + '"') + '</article>';
    }).join("");
    renderStart();
  }
  async function loadHistory() {
    try {
      const response = await fetch("/images/history");
      if (response.ok) batches = (await response.json()).batches;
    } catch (_) { /* the page still works without the history */ }
    renderHistory();
    renderView();
  }
  setInterval(() => root.querySelectorAll("[data-since]").forEach((node) => { node.textContent = seconds((Date.now() - Number(node.dataset.since)) / 1000); }), 1000);

  // ---- large view, addressed by #image=<file>
  function find(name) {
    for (const runs of batches) for (const run of runs) if (run.images.includes(name)) return { runs: runs, run: run };
    return null;
  }
  const opened = () => decodeURIComponent((location.hash.match(/^#image=(.+)$/) || [])[1] || "");
  function renderView() {
    const name = opened(), hit = name && find(name);
    $("[data-ig-view]").hidden = !hit;
    $("[data-ig-work]").hidden = !!hit;
    if (!hit) { shown = ""; return; }
    const run = hit.run, line = (key, value) => '<div><dt>' + key + '</dt><dd>' + value + '</dd></div>';
    const quality = form.querySelector('select[name="quality"] option[value="' + run.quality + '"]');
    const all = hit.runs.flatMap((item) => item.images.map((image) => ({ image: image, model: item.model })));
    const envLine = "IMAGE_MODEL=" + run.model;
    $("[data-ig-view-body]").innerHTML = '<div class="ig-view-main"><div class="ig-frame"><img alt="' + esc(promptText(run)) + '" src="' + imageUrl(name) + '"></div>' +
      (all.length > 1 ? '<div class="ig-thumbs">' + all.map((item) => '<figure><button type="button" data-open="' + esc(item.image) + '" aria-pressed="' + (item.image === name) + '" aria-label="' + esc(item.model) + '"><img alt="" src="' + imageUrl(item.image) + '"></button>' + esc(shortModel(item.model)) + '</figure>').join("") + '</div>' : "") + '</div>' +
      '<section class="panel ig-info"><h2>' + esc(run.model) + '</h2><div class="stack"><a class="btn primary" href="' + imageUrl(name) + '?download=1">' + L("下载原图", "Download") + '</a>' +
      button("reference", L("当作参考图", "Use as reference"), 'data-image="' + esc(name) + '"') + button("reuse", L("用同样的设置再画", "Use these settings again"), 'data-only="' + esc(run.run_id) + '"') + '</div><dl>' +
      line(L("提示词", "Prompt"), esc(promptText(run))) +
      (run.references.length ? line(L("参考图", "References"), '<div class="ig-thumbs">' + run.references.map((ref, index) => '<img alt="' + L("图 ", "Image ") + (index + 1) + '" src="' + referenceUrl(ref) + '">').join("") + '</div>') : "") +
      line(L("尺寸", "Size"), '<span data-ig-pixels>' + esc(run.size) + '</span>') + line(L("画质", "Quality"), esc(quality ? quality.textContent : run.quality)) +
      line(L("用时", "Took"), seconds(run.seconds)) + line(L("时间", "Made"), esc(new Date(run.created_at).toLocaleString(en ? "en-NZ" : "zh-CN", { dateStyle: "medium", timeStyle: "short" }))) + '</dl>' +
      '<div class="ig-tip"><strong>' + L("想用这个模型做童话？", "Want productions to use this model?") + '</strong><span class="muted">' + L("把下面这行写进 .env，新的制作就会用它。", "Put this line in .env. New productions will use it.") + '</span><code>' + esc(envLine) + '</code>' + button("copy", L("复制这一行", "Copy this line"), 'data-text="' + esc(envLine) + '"') + '</div></section>';
    const picture = $(".ig-view-main > .ig-frame img");  // the real size: a gateway may return another one
    const showPixels = () => { if (picture.naturalWidth) $("[data-ig-pixels]").textContent = picture.naturalWidth + " × " + picture.naturalHeight; };
    if (picture.complete) showPixels(); else picture.onload = showPixels;
    if (shown !== name) window.scrollTo(0, 0);
    shown = name;
  }
  window.addEventListener("hashchange", renderView);
  const back = () => { if (location.hash) history.pushState(null, "", location.pathname); renderView(); };
  $("[data-ig-back]").onclick = back;

  // ---- actions
  async function reuse(runs) {
    const run = runs[0];
    const files = await Promise.all(run.references.map((name) => fileFrom(referenceUrl(name))));
    refs.forEach((ref) => URL.revokeObjectURL(ref.url));
    refs = files.map((file) => ({ file: file, url: URL.createObjectURL(file) }));
    prompt.value = run.prompt;
    for (const [name, value] of [["size", run.size], ["quality", run.quality], ["count", String(run.count)]]) {
      const field = form.elements[name];
      if (Array.from(field.options).some((option) => option.value === value)) field.value = value;
    }
    const wanted = runs.map((item) => item.model);
    form.querySelectorAll('input[name="model"]').forEach((input) => { input.checked = wanted.includes(input.value); });
    fail("");
    renderRefs();
    renderSubmit();
    back();
    form.scrollIntoView({ block: "nearest" });
    prompt.focus();
  }
  root.addEventListener("click", async (event) => {
    const open = event.target.closest("[data-open]");
    if (open) { location.hash = "image=" + encodeURIComponent(open.dataset.open); return; }
    const target = event.target.closest("[data-do]");
    if (!target) return;
    const run = current && current.runs.find((item) => item.key === target.dataset.run);
    try {
      if (target.dataset.do === "leave") run.abort.abort();
      if (target.dataset.do === "retry") send(run);
      if (target.dataset.do === "reference") { const file = await fileFrom(imageUrl(target.dataset.image)); back(); addFiles([file]); refsBox.scrollIntoView({ block: "nearest" }); }
      if (target.dataset.do === "reuse") {
        const runs = target.dataset.batch ? batches.find((items) => items[0].batch_id === target.dataset.batch) : batches.flat().filter((item) => item.run_id === target.dataset.only);
        await reuse(runs);
      }
      if (target.dataset.do === "copy") { await navigator.clipboard.writeText(target.dataset.text); target.textContent = L("已复制", "Copied"); }
      if (target.dataset.do === "example") {
        prompt.value = L("黄昏的山坡上，一只穿蓝色背带裤的小猪站在草房子前，远处有一只大灰狼。手绘绘本风格，暖色调，画面里没有文字。", "At dusk on a hillside, a little pig in blue overalls stands in front of a straw house while a big grey wolf watches from afar. Hand-drawn picture-book style, warm colours, no text in the picture.");
        prompt.focus();
      }
    } catch (problem) { back(); fail(problem.message || String(problem)); }
  });

  renderRefs();
  render();
  loadHistory();
})();
"""

_SIZES = [("2048x1152", "横版 16:9"), ("1152x2048", "竖版 9:16"), ("1024x1024", "方形 1:1")]
_QUALITIES = [("auto", "自动"), ("low", "低"), ("medium", "中"), ("high", "高"), ("xhigh", "很高"), ("max", "最高")]


def _model_note(name: str) -> tuple[str, bool]:
    """A few words on what a known model is for; (text, is a warning)."""
    if re.search(r"gpt-image-2(?![.\d])", name):
        return "2027-02-10 停用", True
    strength = "出图快" if "flare" in name else "细节好" if "sunburst" in name else ""
    if strength and "2.5" in name:
        return f"上一代，{strength}", False
    return strength, False


def _models(names: list[str]) -> str:
    rows = []
    for index, name in enumerate(names):
        note, warn = _model_note(name)
        rows.append(
            f'<label class="ig-model"><input type="checkbox" name="model" value="{escape(name)}"'
            f'{" checked" if index == 0 else ""} /><span class="name">{escape(name)}</span>'
            f'<span class="note{" warn" if warn else ""}">{note}</span></label>'
        )
    return "".join(rows)


def _options(items: list[tuple[str, str]]) -> str:
    return "".join(f'<option value="{value}">{label}</option>' for value, label in items)


def render_image_generation_page(payload: dict) -> str:
    body = f"""
    <style>{_CSS}</style>
    <div data-ig>
      <div class="ig-layout" data-ig-work>
        <form class="panel ig-form" data-ig-form aria-label="生成设置">
          <label>提示词
            <textarea name="prompt" rows="6" data-ig-prompt placeholder="描述画面、风格、构图和细节"></textarea>
          </label>
          <div>
            <div class="ig-row"><span class="ig-label">参考图（可选）</span><span class="ig-meta" data-ig-ref-count></span></div>
            <div class="ig-refs" data-ig-refs>
              <button type="button" class="ig-add" data-ig-add><b aria-hidden="true">+</b><span>添加</span></button>
            </div>
            <input type="file" data-ig-files accept="image/png,image/jpeg,image/webp" multiple hidden aria-label="添加参考图" />
            <div class="ig-meta">可以拖进来或直接粘贴，拖动能调整顺序。在提示词里写「图 1」就能指定某一张。</div>
          </div>
          <fieldset class="ig-models">
            <legend class="ig-label">模型（可多选，各画一份）</legend>
            <div>{_models(payload["models"])}</div>
          </fieldset>
          <div class="ig-options">
            <label>尺寸<select name="size">{_options(_SIZES)}</select></label>
            <label>画质<select name="quality">{_options(_QUALITIES)}</select></label>
            <label>每个模型<select name="count">{_options([("1", "1 张"), ("2", "2 张"), ("4", "4 张")])}</select></label>
          </div>
          <details>
            <summary>高级设置</summary>
            <label>最长等待（秒）
              <input type="number" name="timeout" min="1" max="600" value="{DEFAULT_TIMEOUT_SECONDS}" />
            </label>
          </details>
          <div>
            <div class="field-error" data-ig-error role="alert"></div>
            <button type="submit" class="btn primary ig-submit" data-ig-submit></button>
            <p class="ig-sum" data-ig-sum></p>
          </div>
        </form>
        <div class="ig-side">
          <section class="panel" data-ig-current hidden>
            <div class="ig-row"><h2>本次结果</h2><span class="pv-badge" data-ig-badge data-i18n-skip></span></div>
            <div class="ig-grid" data-ig-results data-i18n-skip></div>
          </section>
          <section class="empty-state ig-start" data-ig-start hidden>
            <h2>写一段提示词，画第一张图</h2>
            <p>想让角色保持一致，就加上角色设定图。画好的图会一直留在这里。</p>
            <button type="button" class="btn" data-do="example">填入示例提示词</button>
          </section>
          <section class="panel" data-ig-history hidden>
            <h2>历史记录</h2>
            <div data-ig-past data-i18n-skip></div>
          </section>
        </div>
      </div>
      <div data-ig-view hidden>
        <button type="button" class="btn" data-ig-back style="margin-bottom: 16px">返回图片生成</button>
        <div class="ig-layout" data-ig-view-body data-i18n-skip></div>
      </div>
    </div>
    """
    return render_app_shell(
        active="image_generation",
        title="图片生成",
        subtitle="同一段提示词，让几个模型各画一张，挑出最合适的。",
        body_html=body,
        payload=payload,
        extra_js=_JS,
    )
