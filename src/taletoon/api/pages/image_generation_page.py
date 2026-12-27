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
.ig-form > label, .ig-info > label { margin-top: 0; }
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
.ig-switch { display: flex; gap: 2px; padding: 2px; border-radius: var(--radius-sm); background: var(--surface-sunken); }
.ig-switch button { flex: 1 1 auto; min-height: 36px; padding: 0 var(--space-3); border: 0; border-radius: 4px; background: transparent; color: var(--ink-muted); font: 500 14px/20px var(--font-sans); cursor: pointer; }
.ig-switch button[aria-pressed="true"] { background: var(--surface); color: var(--ink); box-shadow: 0 1px 2px rgba(23,23,26,.12); }
.ig-options.is-two { grid-template-columns: repeat(2, minmax(0, 1fr)); }
.ig-motion { display: grid; gap: var(--space-3); }
.ig-motion label > span { display: flex; justify-content: space-between; gap: var(--space-2); }
.ig-motion output { color: var(--ink); }
.ig input[type="range"], .ig-editor input[type="range"] { min-height: 24px; height: 24px; padding: 0; border: 0; background: transparent; accent-color: var(--brand); }
.ig-wide { grid-column: 1 / -1; }
.ig-player { display: flex; flex-wrap: wrap; gap: var(--space-4); }
.ig-player > .ig-frame { flex: 1 1 240px; max-width: 420px; align-self: flex-start; }
.ig-player > div:last-child { flex: 1 1 240px; min-width: 0; display: flex; flex-direction: column; gap: var(--space-3); }
.ig-strip { display: grid; grid-template-columns: repeat(auto-fill, minmax(52px, 1fr)); gap: 6px; }
.ig-strip button { padding: 0; border: 1px solid var(--border); border-radius: 4px; background: var(--surface-sunken); overflow: hidden; cursor: pointer; }
.ig-strip button[aria-current="true"] { border-color: var(--brand); box-shadow: 0 0 0 1px var(--brand); }
.ig-strip img { display: block; width: 100%; }
.ig-vector { display: flex; align-items: flex-end; justify-content: center; gap: var(--space-6); height: 240px; padding: 20px; background: repeating-conic-gradient(var(--surface-sunken) 0 25%, var(--surface) 0 50%) 0 0 / 20px 20px; }
.ig-vector img { width: auto; height: auto; }
.ig-vector img:nth-child(1) { max-width: 60%; max-height: 180px; height: 180px; }
.ig-vector img:nth-child(2) { height: 48px; }
.ig-vector img:nth-child(3) { height: 24px; }
.ig-note { padding: var(--space-2) var(--space-3); border-radius: var(--radius-sm); background: var(--warning-soft); color: var(--warning); font-size: 13px; line-height: 20px; }
.ig-tools { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-3) var(--space-6); }
.ig-tools label { display: flex; align-items: center; gap: var(--space-3); font: 400 14px/20px var(--font-sans); letter-spacing: 0; white-space: nowrap; }
.ig-tools label input { width: 140px; }
.ig-canvas { position: relative; border: 1px solid var(--border-strong); border-radius: var(--radius-md); overflow: hidden; touch-action: none; cursor: crosshair; }
.ig-canvas img { display: block; width: 100%; user-select: none; -webkit-user-drag: none; }
.ig-canvas canvas { position: absolute; inset: 0; width: 100%; height: 100%; opacity: .55; }
.ig-canvas.is-brush { cursor: none; }
.ig-ring { position: absolute; border: 2px solid #fff; border-radius: 50%; box-shadow: 0 0 0 1px var(--ink); transform: translate(-50%, -50%); pointer-events: none; }
.ig-canvas.is-busy { pointer-events: none; }
.ig-editor .ig-refs { grid-template-columns: repeat(3, minmax(0, 1fr)); }
.ig-editor .ig-ref, .ig-editor .ig-add { aspect-ratio: 16 / 9; }
.ig-editor .ig-ref.is-source { cursor: default; box-shadow: 0 0 0 2px var(--brand); border-color: transparent; }
.ig-versions { display: grid; }
.ig-versions > div { display: flex; align-items: center; gap: var(--space-3); padding: 10px 0; border-top: 1px solid var(--border); }
.ig-versions img { flex: none; width: 80px; height: 45px; object-fit: cover; border-radius: 4px; }
.ig-versions span { flex: 1; min-width: 0; overflow-wrap: anywhere; color: var(--ink-muted); }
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
  const errorBox = $("[data-ig-error]"), submit = $("[data-ig-submit]");
  const TYPES = { "image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp" };

  let current = null;   // {id, runs: [{key, model, count, settings, status, ...}]}
  let batches = [];     // finished work, from the server
  let shown = "";       // the image open in the large view

  const imageUrl = (name) => "/images/generated/" + encodeURIComponent(name);
  const referenceUrl = (name) => "/images/references/" + encodeURIComponent(name);
  const fail = (text) => { errorBox.textContent = text || ""; };
  const count = (n, zh, one, many) => en ? n + " " + (n === 1 ? one : many) : n + " " + zh;
  const seconds = (value) => duration(Math.max(1, value));
  const newId = () => Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 10);

  // Photos over the upload limit are made smaller here. Models look at references
  // far below this size, so nothing useful is lost.
  const SHRINK_EDGES = [3072, 2048, 1280];
  async function shrink(file) {
    const url = URL.createObjectURL(file), picture = new Image();
    try {
      picture.src = url;
      await picture.decode();  // an <img> applies the camera's rotation
      const longest = Math.max(picture.naturalWidth, picture.naturalHeight), sheet = document.createElement("canvas"), pen = sheet.getContext("2d");
      const save = (type, quality) => new Promise((done) => sheet.toBlob(done, type, quality));
      for (const edge of SHRINK_EDGES) {
        const scale = Math.min(1, edge / longest);
        sheet.width = Math.round(picture.naturalWidth * scale);
        sheet.height = Math.round(picture.naturalHeight * scale);
        pen.drawImage(picture, 0, 0, sheet.width, sheet.height);
        let blob = file.type === "image/jpeg" ? null : await save("image/png");  // keeps transparency when it fits
        if (!blob || blob.size > config.max_upload_bytes) {
          pen.globalCompositeOperation = "destination-over";
          pen.fillStyle = "#fff";
          pen.fillRect(0, 0, sheet.width, sheet.height);
          blob = await save("image/jpeg", 0.92);
        }
        if (blob && blob.size <= config.max_upload_bytes) return new File([blob], "image" + TYPES[blob.type], { type: blob.type });
      }
      return null;
    } catch (_) {
      return null;
    } finally { URL.revokeObjectURL(url); }
  }

  // ---- reference images: one list for the main form, one for the editor
  function referenceList(box, options) {
    const list = [];
    const add = box.querySelector("[data-ig-add]"), files = options.files;
    let dragged = null;
    function changed() {
      box.querySelectorAll(".ig-ref:not(.is-source)").forEach((node) => node.remove());
      list.forEach((ref, index) => {
        const label = L("图 ", "Image ") + (index + 1 + options.before);
        const node = document.createElement("div");
        node.className = "ig-ref";
        node.draggable = true;
        node.tabIndex = 0;
        node.setAttribute("role", "group");
        node.setAttribute("aria-label", label + L("，按左右方向键调整顺序", ", use the left and right arrow keys to reorder"));
        node.innerHTML = '<img alt="" src="' + ref.url + '"><span>' + label + '</span><button type="button" aria-label="' +
          L("移除", "Remove ") + label + '">×</button>';
        node.querySelector("button").onclick = () => { URL.revokeObjectURL(ref.url); list.splice(index, 1); changed(); };
        node.ondragstart = (event) => { dragged = index; node.classList.add("is-dragging"); event.dataTransfer.effectAllowed = "move"; event.dataTransfer.setData("text/plain", label); };
        node.ondragend = () => { dragged = null; node.classList.remove("is-dragging"); };
        node.ondragover = (event) => { if (dragged !== null) event.preventDefault(); };
        node.ondrop = (event) => { if (dragged === null) return; event.preventDefault(); event.stopPropagation(); move(dragged, index); };
        node.onkeydown = (event) => {
          if (event.target !== node) return;
          const step = event.key === "ArrowLeft" ? -1 : event.key === "ArrowRight" ? 1 : 0;
          if (!step || !list[index + step]) return;
          event.preventDefault();
          move(index, index + step);
          box.querySelectorAll(".ig-ref:not(.is-source)")[index + step].focus();
        };
        box.insertBefore(node, add);
      });
      add.hidden = list.length + options.before >= config.max_references;
      if (options.onchange) options.onchange(list.length + options.before);
    }
    function move(from, to) { list.splice(to, 0, list.splice(from, 1)[0]); dragged = null; changed(); }
    let queue = Promise.resolve();  // shrinking takes a moment; images still join in the order they were added
    function append(items) {
      const batch = Array.from(items);
      queue = queue.then(() => join(batch));
      return queue;
    }
    async function join(batch) {
      options.fail("");
      let shrunk = 0;
      for (let file of batch) {
        if (!TYPES[file.type]) { options.fail(L("参考图只支持 PNG、JPG 和 WEBP。", "Reference images must be PNG, JPG or WEBP.")); continue; }
        if (list.length + options.before >= config.max_references) { options.fail(L("参考图最多 " + config.max_references + " 张。", "You can add up to " + config.max_references + " reference images.")); break; }
        if (file.size > config.max_upload_bytes) {
          options.note(L("正在缩小大图…", "Making large images smaller…"));
          file = await shrink(file);
          if (!file) { options.fail(L("有一张图打不开，没有加入。", "One image could not be opened and was not added.")); continue; }
          shrunk += 1;
        }
        list.push({ file: file, url: URL.createObjectURL(file) });
        changed();
      }
      options.note(shrunk ? L("有 " + shrunk + " 张图超过 10 MB，已自动缩小。原图没有改动。", count(shrunk, "", "image was", "images were") + " over 10 MB and made smaller. Your files are unchanged.") : "");
    }
    function replace(items) { list.splice(0).forEach((ref) => URL.revokeObjectURL(ref.url)); changed(); return append(items); }
    add.onclick = () => files.click();
    files.onchange = () => { append(files.files); files.value = ""; };
    const zone = options.zone, hasFiles = (event) => event.dataTransfer && Array.from(event.dataTransfer.types).includes("Files");
    zone.addEventListener("dragover", (event) => { if (hasFiles(event)) { event.preventDefault(); zone.classList.add("is-dropping"); } });
    zone.addEventListener("dragleave", (event) => { if (!zone.contains(event.relatedTarget)) zone.classList.remove("is-dropping"); });
    zone.addEventListener("drop", (event) => { zone.classList.remove("is-dropping"); if (hasFiles(event)) { event.preventDefault(); append(event.dataTransfer.files); } });
    changed();
    return { add: append, replace: replace, ready: () => queue, files: () => list.map((ref) => ref.file) };
  }
  async function fileFrom(url) {
    const response = await fetch(url);
    if (!response.ok) throw new Error(L("这张图已经不在了。", "This image is no longer there."));
    const blob = await response.blob();
    return new File([blob], "image" + (TYPES[blob.type] || ".png"), { type: blob.type });
  }
  const refs = referenceList(refsBox, { files: $("[data-ig-files]"), zone: form, before: 0, fail: (text) => fail(text), note: (text) => { $("[data-ig-ref-note]").textContent = text; },
    onchange: (n) => { $("[data-ig-ref-count]").textContent = n + " / " + config.max_references; } });
  document.addEventListener("paste", (event) => {
    const files = Array.from((event.clipboardData && event.clipboardData.files) || []);
    const target = !$("[data-ig-work]").hidden ? refs : !$("[data-ig-edit]").hidden ? editRefs : null;
    if (files.length && target) { event.preventDefault(); target.add(files); }
  });

  // ---- output format: still image, GIF or SVG
  const outputNow = () => form.elements.output.value;
  const originalOptions = {};
  for (const name of ["size", "quality"]) originalOptions[name] = Array.from(form.elements[name].options);
  function setOutput(kind) {
    const switched = outputNow() !== kind;
    form.elements.output.value = kind;
    root.querySelectorAll("[data-output]").forEach((node) => node.setAttribute("aria-pressed", String(node.dataset.output === kind)));
    for (const name of ["size", "quality"]) {
      const field = form.elements[name], before = field.value;
      const fitting = originalOptions[name].filter((option) => option.dataset.for.split(" ").includes(kind));
      field.replaceChildren(...fitting);
      field.value = fitting.some((option) => option.value === before) ? before : fitting[0].value;
    }
    if (switched && kind === "svg") form.elements.size.value = "1024x1024";  // mostly icons
    $("[data-ig-motion]").hidden = kind !== "gif";
    $("[data-ig-vector-hint]").hidden = kind !== "svg";
    $("[data-ig-count]").hidden = kind !== "png";
    $(".ig-options").classList.toggle("is-two", kind !== "png");
    form.querySelectorAll('input[name="model"]').forEach((input) => {
      input.disabled = kind !== "png" && !config.gif_svg_models.includes(input.value);
      input.closest("label").hidden = input.disabled;
    });
    const usable = Array.from(form.querySelectorAll('input[name="model"]:enabled'));
    if (usable.length && !usable.some((input) => input.checked)) usable[0].checked = true;
    $("[data-ig-models-hint]").hidden = kind === "png";
    renderMotion();
    renderSubmit();
  }
  function renderMotion() {
    const frames = Number(form.elements.frame_count.value), pause = Number(form.elements.frame_duration_ms.value);
    $("[data-ig-frames]").textContent = count(frames, "帧", "frame", "frames");
    $("[data-ig-pause]").textContent = pause + L(" 毫秒", " ms");
    $("[data-ig-loop]").textContent = L("一轮播放 " + (frames * pause / 1000).toFixed(1) + " 秒", "One loop lasts " + (frames * pause / 1000).toFixed(1) + " s");
  }
  root.querySelectorAll("[data-output]").forEach((node) => { node.onclick = () => setOutput(node.dataset.output); });
  prompt.addEventListener("input", () => fail(""));
  form.addEventListener("input", (event) => { if (event.target.type === "range") renderMotion(); });

  // ---- settings
  const chosenModels = () => Array.from(form.querySelectorAll('input[name="model"]:checked:enabled')).map((input) => input.value);
  const settings = () => ({
    prompt: prompt.value.trim(), size: form.elements.size.value, quality: form.elements.quality.value,
    count: outputNow() === "png" ? Number(form.elements.count.value) : 1, timeout: form.elements.timeout.value, files: refs.files(),
    output: outputNow(), frame_count: form.elements.frame_count.value, frame_duration_ms: form.elements.frame_duration_ms.value,
  });
  const busy = () => !!current && current.runs.some((run) => run.status === "running");
  function renderSubmit() {
    const models = chosenModels().length, kind = outputNow(), each = kind === "png" ? Number(form.elements.count.value) : 1, total = models * each;
    submit.disabled = !models || busy();
    const what = kind === "gif" ? L("生成 " + total + " 个动图", "Generate " + count(total, "", "animation", "animations"))
      : kind === "svg" ? L("生成 " + total + " 个 SVG", "Generate " + count(total, "", "SVG", "SVGs"))
      : L("生成 " + total + " 张图", "Generate " + count(total, "", "image", "images"));
    submit.textContent = busy() ? L("正在画…", "Drawing…") : models ? what
      : form.querySelector('input[name="model"]:enabled') ? L("先选一个模型", "Choose a model first") : L("没有支持的模型", "No supported model");
    let sum = !models ? "" : kind === "gif" ? L("帧数越多，费用越高", "More frames cost more")
      : kind === "svg" ? L(models + " 个模型，各出 1 个", count(models, "", "model", "models") + ", 1 each")
      : L(models + " 个模型 × 每个 " + each + " 张，按 " + total + " 张计费", count(models, "", "model", "models") + " × " + each + " each, billed as " + count(total, "", "image", "images"));
    if (total && kind === "png" && config.price_image) sum += L("，约 ", ", about ") + (total * config.price_image).toFixed(2) + " " + config.currency;
    $("[data-ig-sum]").textContent = sum;
  }
  form.addEventListener("change", renderSubmit);

  // ---- running
  async function request(fields, files, extra, signal) {
    const body = new FormData();
    for (const [name, value] of Object.entries(fields)) body.append(name, value);
    files.forEach((file) => body.append("images", file));
    if (extra) body.append("mask", extra, "mask.png");
    const response = await fetch("/images/generate", { method: "POST", body: body, signal: signal });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw data.detail || L("服务没有回应，请看一下终端里的报错。", "The server did not answer. Check the terminal for errors.");
    return data.run;
  }
  function explain(problem) {
    if (typeof problem === "string") return { title: L("没有画成", "Not drawn"), message: window.T(problem) };
    if (problem instanceof Error) return { title: L("连不上 TaleToon", "Could not reach TaleToon"), message: L("确认服务还在运行，然后重试。", "Check that the server is still running, then try again.") };
    return { title: L(problem.title, problem.title_en), message: L(problem.message, problem.message_en), fix: L(problem.fix, problem.fix_en) };
  }
  async function send(run) {
    const batch = current, wanted = run.settings;
    run.status = "running";
    run.started = Date.now();
    run.abort = new AbortController();
    render();
    try {
      run.result = await request({ batch_id: batch.id, model: run.model, prompt: wanted.prompt, size: wanted.size, quality: wanted.quality, count: wanted.count,
        timeout: wanted.timeout, output: wanted.output, frame_count: wanted.frame_count, frame_duration_ms: wanted.frame_duration_ms }, wanted.files, null, run.abort.signal);
      run.status = "done";
    } catch (problem) {
      run.status = run.abort.signal.aborted ? "left" : "failed";
      if (run.status === "failed") run.problem = explain(problem);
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
  form.addEventListener("submit", async (event) => { event.preventDefault(); await refs.ready(); if (!busy()) start(chosenModels(), settings()); });

  // ---- rendering
  const ratio = (size) => /^\d+x\d+$/.test(size) ? size.replace("x", " / ") : "16 / 9";
  const button = (action, text, extra) => '<button type="button" class="btn" data-do="' + action + '" ' + (extra || "") + '>' + text + '</button>';
  const download = (name, text, kind) => '<a class="btn' + (kind || "") + '" data-save="image" href="' + imageUrl(name) + '?download=1">' + text + '</a>';
  const vector = (name, alt) => '<button type="button" class="ig-frame ig-vector" data-open="' + esc(name) + '" aria-label="' + L("放大查看", "View large") + '"><img alt="' + esc(alt) + '" src="' + imageUrl(name) + '"><img alt="" src="' + imageUrl(name) + '"><img alt="" src="' + imageUrl(name) + '"></button>';
  const vectorButtons = (name) => download(name, L("下载 SVG", "Download SVG")) + button("code", L("复制代码", "Copy code"), 'data-image="' + esc(name) + '"') + button("png", L("另存 PNG", "Save as PNG"), 'data-image="' + esc(name) + '"');

  // ---- animation player: shows the GIF frame by frame, so it can stop on any of them
  const frameUrl = (name, index) => "/images/frames/" + encodeURIComponent(name) + "/" + index;
  const timings = {};
  const player = (name) => '<div class="ig-player" data-player="' + esc(name) + '"><div class="ig-frame"><img alt="' + L("动图", "Animation") + '" src="' + imageUrl(name) + '"></div><div><div class="ig-meta" data-length></div><div class="ig-strip"></div>' +
    '<div class="ig-actions">' + button("play", L("暂停", "Pause")) + download(name, L("下载 GIF", "Download GIF")) + button("frame", L("当前帧当参考图", "Use this frame as reference")) + '</div></div></div>';
  async function startPlayers(scope) {
    for (const node of scope.querySelectorAll("[data-player]:not([data-ready])")) {
      const name = node.dataset.player;
      node.dataset.ready = "1";
      try {
        if (!timings[name]) {
          const response = await fetch("/images/frames/" + encodeURIComponent(name));
          if (!response.ok) throw new Error();
          timings[name] = (await response.json()).durations;
        }
      } catch (_) { node.querySelector(".ig-actions [data-do=play]").hidden = node.querySelector(".ig-actions [data-do=frame]").hidden = true; continue; }
      const times = timings[name], picture = node.querySelector(".ig-frame img"), strip = node.querySelector(".ig-strip");
      const total = times.reduce((sum, value) => sum + value, 0) / 1000;
      node.querySelector("[data-length]").textContent = count(times.length, "帧", "frame", "frames") + L("，一轮 ", ", one loop ") + total.toFixed(1) + L(" 秒", " s");
      strip.innerHTML = times.map((_, index) => '<button type="button" data-do="stop" data-index="' + index + '" aria-label="' + L("第 " + (index + 1) + " 帧", "Frame " + (index + 1)) + '"><img alt="" src="' + frameUrl(name, index) + '"></button>').join("");
      const show = (index) => {
        node.dataset.index = index;
        picture.src = frameUrl(name, index);
        strip.querySelectorAll("button").forEach((item, n) => item.setAttribute("aria-current", String(n === index)));
      };
      const next = () => {
        if (!node.isConnected || node.dataset.playing !== "1") return;
        const index = (Number(node.dataset.index) + 1) % times.length;
        show(index);
        node.timer = setTimeout(next, times[index]);
      };
      node.play = (on) => {
        clearTimeout(node.timer);
        node.dataset.playing = on ? "1" : "0";
        node.querySelector("[data-do=play]").textContent = on ? L("暂停", "Pause") : L("播放", "Play");
        if (on) node.timer = setTimeout(next, times[Number(node.dataset.index)]);
      };
      node.stopAt = (index) => { show(index); node.play(false); };
      show(0);
      node.play(!matchMedia("(prefers-reduced-motion: reduce)").matches);
    }
  }
  async function svgToPng(name, size) {
    const [width, height] = (/^\d+x\d+$/.test(size) ? size : "1024x1024").split("x").map(Number);
    const picture = new Image();
    picture.src = imageUrl(name);
    await picture.decode();
    const sheet = document.createElement("canvas");
    sheet.width = width; sheet.height = height;
    const scale = Math.min(width / (picture.naturalWidth || width), height / (picture.naturalHeight || height));
    const w = (picture.naturalWidth || width) * scale, h = (picture.naturalHeight || height) * scale;
    sheet.getContext("2d").drawImage(picture, (width - w) / 2, (height - h) / 2, w, h);
    return new Promise((done) => sheet.toBlob(done, "image/png"));
  }
  // An image as a file the model accepts as a reference.
  async function asReference(name) {
    const hit = find(name);
    if (hit && hit.run.output === "svg") return new File([await svgToPng(name, hit.run.size)], "image.png", { type: "image/png" });
    if (hit && hit.run.output === "gif") return fileFrom(frameUrl(name, 0));
    return fileFrom(imageUrl(name));
  }

  function runCards(run) {
    const frame = 'style="aspect-ratio: ' + ratio(run.settings.size) + '"', key = 'data-run="' + run.key + '"';
    const head = (note) => '<div class="ig-row"><span class="name">' + esc(run.model) + '</span><span class="ig-meta">' + note + '</span></div>';
    if (run.status === "done") {
      const took = L("用时 ", "Took ") + seconds(run.result.seconds), made = run.result.output, asked = run.settings.output;
      const note = made === asked ? "" : '<div class="ig-note">' + L("你要的是" + (asked === "gif" ? "动图" : asked === "svg" ? " SVG" : "静态图片") + "，但网关返回了别的格式。这个网关可能还不支持。", "You asked for " + (asked === "gif" ? "an animation" : asked === "svg" ? "an SVG" : "a still image") + ", but the gateway returned another format. It may not support it yet.") + '</div>';
      return run.result.images.map((name) => made === "gif"
        ? '<article class="ig-card ig-wide">' + note + head(took) + player(name) + '</article>'
        : '<article class="ig-card">' + (made === "svg" ? vector(name, run.model) : '<button type="button" class="ig-frame" ' + frame + ' data-open="' + esc(name) + '" aria-label="' + L("放大查看", "View large") + '"><img alt="' + esc(run.model) + '" src="' + imageUrl(name) + '"></button>') + note +
          head(took) + '<div class="ig-actions">' + (made === "svg" ? vectorButtons(name) : download(name, L("下载", "Download")) + button("reference", L("当作参考图", "Use as reference"), 'data-image="' + esc(name) + '"')) + '</div></article>').join("");
    }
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
      startPlayers($("[data-ig-results]"));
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
        '</div><div class="text"><div>' + esc(promptText(run)) + '</div><div class="ig-meta">' + esc([ago(run.created_at), models.map(shortModel).join(L("、", ", ")), run.edited_from ? L("局部修改", "Partial edit") : refsText(run)].concat(run.output === "gif" ? L("动图", "Animation") : run.output === "svg" ? "SVG" : []).join(" · ")) + '</div></div>' +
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
    route();
  }
  setInterval(() => root.querySelectorAll("[data-since]").forEach((node) => { node.textContent = seconds((Date.now() - Number(node.dataset.since)) / 1000); }), 1000);

  // ---- large view, addressed by #image=<file>
  function find(name) {
    for (const runs of batches) for (const run of runs) if (run.images.includes(name)) return { runs: runs, run: run };
    return null;
  }
  const opened = (kind) => decodeURIComponent((location.hash.match(new RegExp("^#" + kind + "=(.+)$")) || [])[1] || "");
  function route() {
    const editing = opened("edit"), source = editing && find(editing), viewing = !source && opened("image"), hit = viewing && find(viewing);
    $("[data-ig-edit]").hidden = !source;
    $("[data-ig-view]").hidden = !hit;
    $("[data-ig-work]").hidden = !!(source || hit);
    if (source) openEditor(editing, source.run);
    if (hit) renderView(viewing, hit);
    const now = source ? "edit " + editing : hit ? "image " + viewing : "";
    if (now && shown !== now) window.scrollTo(0, 0);
    shown = now;
  }
  function renderView(name, hit) {
    if (shown === "image " + name && $("[data-ig-view-body]").childElementCount) return;  // already open; do not restart an animation
    const run = hit.run, line = (key, value) => '<div><dt>' + key + '</dt><dd>' + value + '</dd></div>';
    const quality = form.querySelector('select[name="quality"] option[value="' + run.quality + '"]');
    const all = hit.runs.flatMap((item) => item.images.map((image) => ({ image: image, model: item.model })));
    const envLine = "IMAGE_MODEL=" + run.model;
    $("[data-ig-view-body]").innerHTML = '<div class="ig-view-main">' + (run.output === "gif" ? player(name) : run.output === "svg" ? '<div class="ig-frame ig-vector">' + vector(name, promptText(run)).replace(/^<button[^>]*>|<\/button>$/g, "") + '</div>' : '<div class="ig-frame"><img alt="' + esc(promptText(run)) + '" src="' + imageUrl(name) + '"></div>') +
      (all.length > 1 ? '<div class="ig-thumbs">' + all.map((item) => '<figure><button type="button" data-open="' + esc(item.image) + '" aria-pressed="' + (item.image === name) + '" aria-label="' + esc(item.model) + '"><img alt="" src="' + imageUrl(item.image) + '"></button>' + esc(shortModel(item.model)) + '</figure>').join("") + '</div>' : "") + '</div>' +
      '<section class="panel ig-info"><h2>' + esc(run.model) + '</h2><div class="stack">' + download(name, L("下载原图", "Download"), " primary") + (run.output === "svg" ? button("code", L("复制代码", "Copy code"), 'data-image="' + esc(name) + '"') + button("png", L("另存 PNG", "Save as PNG"), 'data-image="' + esc(name) + '"') : "") +
      (run.output === "gif" ? "" : button("reference", L("当作参考图", "Use as reference"), 'data-image="' + esc(name) + '"')) + (run.output === "png" ? button("edit", L("局部修改", "Edit part of it"), 'data-image="' + esc(name) + '"') : "") + button("reuse", L("用同样的设置再画", "Use these settings again"), 'data-only="' + esc(run.run_id) + '"') + '</div><dl>' +
      line(L("提示词", "Prompt"), esc(promptText(run))) +
      (run.references.length ? line(L("参考图", "References"), '<div class="ig-thumbs">' + run.references.map((ref, index) => '<img alt="' + L("图 ", "Image ") + (index + 1) + '" src="' + referenceUrl(ref) + '">').join("") + '</div>') : "") +
      line(L("尺寸", "Size"), '<span data-ig-pixels>' + esc(run.size) + '</span>') + line(L("画质", "Quality"), esc(quality ? quality.textContent : run.quality)) +
      (run.output === "gif" && run.frame_count ? line(L("动图", "Animation"), count(run.frame_count, "帧", "frame", "frames") + L("，每帧 ", ", ") + run.frame_duration_ms + L(" 毫秒", " ms each")) : "") +
      line(L("用时", "Took"), seconds(run.seconds)) + line(L("时间", "Made"), esc(new Date(run.created_at).toLocaleString(en ? "en-NZ" : "zh-CN", { dateStyle: "medium", timeStyle: "short" }))) + '</dl>' +
      '<div class="ig-tip"><strong>' + L("想用这个模型做童话？", "Want productions to use this model?") + '</strong><span class="muted">' + L("把下面这行写进 .env，新的制作就会用它。", "Put this line in .env. New productions will use it.") + '</span><code>' + esc(envLine) + '</code>' + button("copy", L("复制这一行", "Copy this line"), 'data-text="' + esc(envLine) + '"') + '</div></section>';
    if (run.output === "png") {
      const picture = $(".ig-view-main > .ig-frame img");  // the real size: a gateway may return another one
      const showPixels = () => { if (picture.naturalWidth) $("[data-ig-pixels]").textContent = picture.naturalWidth + " × " + picture.naturalHeight; };
      if (picture.complete) showPixels(); else picture.onload = showPixels;
    }
    startPlayers($("[data-ig-view-body]"));
  }
  window.addEventListener("hashchange", route);
  const back = () => { if (location.hash) history.pushState(null, "", location.pathname); route(); };
  root.querySelectorAll("[data-ig-back]").forEach((node) => { node.onclick = back; });

  // ---- editor: paint over a part of an image and say what it should become
  const editForm = $("[data-ig-edit-form]"), stage = $("[data-ig-stage]"), photo = stage.querySelector("img"), paint = stage.querySelector("canvas"), ring = stage.querySelector(".ig-ring");
  const editFail = (text) => { $("[data-ig-edit-error]").textContent = text || ""; };
  const editRefs = referenceList($("[data-ig-edit-refs]"), { files: $("[data-ig-edit-files]"), zone: editForm, before: 1, fail: editFail, note: (text) => { $("[data-ig-edit-note]").textContent = text; } });
  editForm.elements.prompt.addEventListener("input", () => editFail(""));
  let editing = null;   // {name, strokes, tool, busy}
  const brush = () => Number($("[data-ig-brush]").value) / 1000 * paint.width;
  function openEditor(name, run) {
    if (!editing || editing.name !== name) {
      const same = editing && lineage(editing.name) === lineage(name);
      editing = { name: name, strokes: [], tool: editing ? editing.tool : "brush", busy: false };
      photo.onload = () => { paint.width = photo.naturalWidth; paint.height = photo.naturalHeight; repaint(); };
      photo.src = imageUrl(name);
      $("[data-ig-edit-source]").src = imageUrl(name);
      const field = editForm.elements.model;
      if (!same) {
        if (Array.from(field.options).some((option) => option.value === run.model)) field.value = run.model;
        editForm.elements.prompt.value = "";
        editRefs.replace([]);
      }
      editFail("");
    }
    renderEditor();
  }
  function lineage(name) {  // the image this one was first edited from
    for (let hit = find(name); hit && hit.run.edited_from && find(hit.run.edited_from); hit = find(name)) name = hit.run.edited_from;
    return name;
  }
  function renderEditor() {
    root.querySelectorAll("[data-tool]").forEach((node) => node.setAttribute("aria-pressed", String(node.dataset.tool === editing.tool)));
    stage.classList.toggle("is-brush", editing.tool !== "box");
    stage.classList.toggle("is-busy", editing.busy);
    if (editing.tool === "box") ring.hidden = true;
    const go = $("[data-ig-edit-submit]");
    go.disabled = editing.busy;
    if (!editing.busy) go.textContent = L("修改这一处", "Change this part");
    $("[data-ig-edit-wait]").hidden = !editing.busy;
    const first = lineage(editing.name);
    const versions = batches.flat().filter((run) => run.edited_from && lineage(run.images[0]) === first).sort((a, b) => a.created_at < b.created_at ? -1 : 1);
    const rows = [{ image: first, text: L("原图", "Original") }].concat(versions.map((run) => ({ image: run.images[0], text: run.prompt })));
    $("[data-ig-versions]").innerHTML = rows.map((row) => '<div><img alt="" src="' + imageUrl(row.image) + '"><span>' + esc(row.text) + '</span>' +
      (row.image === editing.name ? '<b class="ig-meta">' + L("正在改这一版", "Editing this one") + '</b>' : button("edit", L("改这一版", "Edit this one"), 'data-image="' + esc(row.image) + '"')) + '</div>').join("");
  }
  function repaint() {
    const pen = paint.getContext("2d");
    pen.globalCompositeOperation = "source-over";
    pen.clearRect(0, 0, paint.width, paint.height);
    pen.lineCap = pen.lineJoin = "round";
    pen.fillStyle = pen.strokeStyle = "#2347b8";
    for (const stroke of editing.strokes) {
      pen.globalCompositeOperation = stroke.tool === "erase" ? "destination-out" : "source-over";
      const from = stroke.points[0], to = stroke.points[stroke.points.length - 1];
      if (stroke.tool === "box") { pen.fillRect(Math.min(from.x, to.x), Math.min(from.y, to.y), Math.abs(to.x - from.x), Math.abs(to.y - from.y)); continue; }
      pen.lineWidth = stroke.width;
      pen.beginPath();
      pen.moveTo(from.x, from.y);
      stroke.points.forEach((point) => pen.lineTo(point.x, point.y));
      if (stroke.points.length === 1) pen.lineTo(from.x + 0.01, from.y);
      pen.stroke();
    }
  }
  const spot = (event) => { const box = paint.getBoundingClientRect(); return { x: (event.clientX - box.left) / box.width * paint.width, y: (event.clientY - box.top) / box.height * paint.height }; };
  function moveRing(event) {
    if (!editing || editing.tool === "box") return;
    const box = stage.getBoundingClientRect(), size = brush() / paint.width * box.width;
    ring.hidden = false;
    ring.style.cssText = "left:" + (event.clientX - box.left) + "px;top:" + (event.clientY - box.top) + "px;width:" + size + "px;height:" + size + "px";
  }
  let drawing = null;
  stage.addEventListener("pointerdown", (event) => {
    if (event.button || editing.busy) return;
    event.preventDefault();
    stage.setPointerCapture(event.pointerId);
    drawing = { tool: editing.tool, width: brush(), points: [spot(event)] };
    editing.strokes.push(drawing);
    editFail("");
    repaint();
  });
  stage.addEventListener("pointermove", (event) => { moveRing(event); if (drawing) { drawing.points.push(spot(event)); repaint(); } });
  for (const kind of ["pointerup", "pointercancel"]) stage.addEventListener(kind, () => { drawing = null; });
  stage.addEventListener("pointerleave", () => { ring.hidden = true; });
  root.querySelectorAll("[data-tool]").forEach((node) => { node.onclick = () => { editing.tool = node.dataset.tool; renderEditor(); }; });
  $("[data-ig-undo]").onclick = () => { editing.strokes.pop(); repaint(); };
  $("[data-ig-clear]").onclick = () => { editing.strokes = []; repaint(); };
  function painted() {
    const data = paint.getContext("2d").getImageData(0, 0, paint.width, paint.height).data;
    for (let i = 3; i < data.length; i += 4) if (data[i] === 255) return true;
    return false;
  }
  function maskFile() {  // opaque everywhere except where it was painted: transparent means "redraw here"
    const sheet = document.createElement("canvas");
    sheet.width = paint.width; sheet.height = paint.height;
    const pen = sheet.getContext("2d");
    pen.fillRect(0, 0, sheet.width, sheet.height);
    pen.globalCompositeOperation = "destination-out";
    pen.drawImage(paint, 0, 0);
    return new Promise((done) => sheet.toBlob(done, "image/png"));
  }
  editForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    await editRefs.ready();
    const here = editing, wish = editForm.elements.prompt.value.trim();
    if (here.busy) return;
    if (!painted()) { editFail(L("先涂出要改的地方。", "Paint over the part to change first.")); return; }
    if (!wish) { editFail(L("先写想改成什么样。", "Say what it should become first.")); editForm.elements.prompt.focus(); return; }
    editFail("");
    here.busy = true;
    $("[data-ig-edit-since]").dataset.since = Date.now();
    $("[data-ig-edit-since]").textContent = seconds(0);
    $("[data-ig-edit-submit]").textContent = L("正在改…", "Changing…");
    renderEditor();
    try {
      const run = await request({ batch_id: newId(), model: editForm.elements.model.value, prompt: wish, edit_of: here.name }, editRefs.files(), await maskFile());
      here.busy = false;
      const stay = editing === here && opened("edit") === here.name;
      await loadHistory();
      if (stay) { editForm.elements.prompt.value = ""; location.hash = "edit=" + encodeURIComponent(run.images[0]); }
    } catch (problem) {
      here.busy = false;
      const why = explain(problem);
      if (editing === here) { editFail([why.title + L("。", "."), why.message, why.fix || ""].join(" ")); renderEditor(); }
    }
  });

  // ---- actions
  async function reuse(runs) {
    const run = runs[0];
    const files = await Promise.all(run.references.map((name) => fileFrom(referenceUrl(name))));
    setOutput(run.output);
    await refs.replace(files);
    prompt.value = run.prompt;
    for (const [name, value] of [["size", run.size], ["quality", run.quality], ["count", String(run.count)], ["frame_count", run.frame_count], ["frame_duration_ms", run.frame_duration_ms]]) {
      const field = form.elements[name];
      if (field.options ? Array.from(field.options).some((option) => option.value === value) : value) field.value = value;
    }
    const wanted = runs.map((item) => item.model);
    form.querySelectorAll('input[name="model"]').forEach((input) => { input.checked = wanted.includes(input.value); });
    fail("");
    setOutput(run.output);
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
      if (target.dataset.do === "reference") { const file = await asReference(target.dataset.image); back(); refs.add([file]); refsBox.scrollIntoView({ block: "nearest" }); }
      if (target.dataset.do === "reuse") {
        const runs = target.dataset.batch ? batches.find((items) => items[0].batch_id === target.dataset.batch) : batches.flat().filter((item) => item.run_id === target.dataset.only);
        if (runs[0].edited_from && find(runs[0].edited_from)) {  // a partial edit is repeated in the editor
          const files = await Promise.all(runs[0].references.slice(1).map((name) => fileFrom(referenceUrl(name))));
          location.hash = "edit=" + encodeURIComponent(runs[0].edited_from);
          route();
          editForm.elements.prompt.value = runs[0].prompt;
          editRefs.replace(files);
        } else await reuse(runs);
      }
      if (target.dataset.do === "edit") location.hash = "edit=" + encodeURIComponent(target.dataset.image);
      const screen = target.closest("[data-player]");
      if (target.dataset.do === "play") screen.play(screen.dataset.playing !== "1");
      if (target.dataset.do === "stop") screen.stopAt(Number(target.dataset.index));
      if (target.dataset.do === "frame") { const file = await fileFrom(frameUrl(screen.dataset.player, screen.dataset.index)); back(); await refs.add([file]); refsBox.scrollIntoView({ block: "nearest" }); }
      if (target.dataset.do === "code") { await navigator.clipboard.writeText(await (await fetch(imageUrl(target.dataset.image))).text()); target.textContent = L("已复制", "Copied"); }
      if (target.dataset.do === "png") {
        const hit = find(target.dataset.image), png = await svgToPng(target.dataset.image, hit ? hit.run.size : "");
        if (window.__DOWNLOADS__.image) {
          const body = new FormData();
          body.append("image", png, "image.png");
          await window.TaleToonSave(imageUrl(target.dataset.image) + "/png", { body: body });
        } else {
          const link = document.createElement("a");
          link.href = URL.createObjectURL(png);
          link.download = target.dataset.image.replace(/\.svg$/, ".png");
          link.click();
          setTimeout(() => URL.revokeObjectURL(link.href), 10000);
        }
      }
      if (target.dataset.do === "copy") { await navigator.clipboard.writeText(target.dataset.text); target.textContent = L("已复制", "Copied"); }
      if (target.dataset.do === "example") {
        prompt.value = L("黄昏的山坡上，一只穿蓝色背带裤的小猪站在草房子前，远处有一只大灰狼。手绘绘本风格，暖色调，画面里没有文字。", "At dusk on a hillside, a little pig in blue overalls stands in front of a straw house while a big grey wolf watches from afar. Hand-drawn picture-book style, warm colours, no text in the picture.");
        prompt.focus();
      }
    } catch (problem) { back(); fail(problem.message || String(problem)); }
  });

  setOutput("png");
  render();
  loadHistory();
})();
"""

# (value, label, the output formats it is offered for)
_SIZES = [
    ("2048x1152", "横版 16:9", "png svg"),
    ("1152x2048", "竖版 9:16", "png svg"),
    ("1024x1024", "方形 1:1", "png svg"),
    ("640x640", "方形 1:1", "gif"),
    ("768x576", "横版 4:3", "gif"),
    ("576x768", "竖版 3:4", "gif"),
]
_QUALITIES = [
    ("auto", "自动", "png gif svg"),
    ("low", "低", "png gif svg"),
    ("medium", "中", "png gif svg"),
    ("high", "高", "png gif svg"),
    ("xhigh", "很高", "png svg"),
    ("max", "最高", "png svg"),
]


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


def _options(items: list[tuple[str, str, str]]) -> str:
    return "".join(f'<option value="{value}" data-for="{outputs}">{label}</option>' for value, label, outputs in items)


def render_image_generation_page(payload: dict) -> str:
    edit_models = "".join(f'<option value="{escape(name)}">{escape(name)}</option>' for name in payload["models"])
    body = f"""
    <style>{_CSS}</style>
    <div class="ig" data-ig>
      <div class="ig-layout" data-ig-work>
        <form class="panel ig-form" data-ig-form aria-label="生成设置">
          <div class="ig-switch" role="group" aria-label="输出格式">
            <button type="button" data-output="png" aria-pressed="true">静态图片</button>
            <button type="button" data-output="gif" aria-pressed="false">动图 GIF</button>
            <button type="button" data-output="svg" aria-pressed="false">矢量 SVG</button>
          </div>
          <input type="hidden" name="output" value="png" />
          <label>提示词
            <textarea name="prompt" rows="6" data-ig-prompt placeholder="描述画面、风格、构图和细节"></textarea>
          </label>
          <div>
            <div class="ig-row"><span class="ig-label">参考图（可选）</span><span class="ig-meta" data-ig-ref-count></span></div>
            <div class="ig-refs" data-ig-refs>
              <button type="button" class="ig-add" data-ig-add><b aria-hidden="true">+</b><span>添加</span></button>
            </div>
            <input type="file" data-ig-files accept="image/png,image/jpeg,image/webp" multiple hidden aria-label="添加参考图" />
            <div class="ig-meta" data-ig-ref-note role="status" data-i18n-skip style="color: var(--brand)"></div>
            <div class="ig-meta">可以拖进来或直接粘贴，拖动能调整顺序。在提示词里写「图 1」就能指定某一张。</div>
          </div>
          <fieldset class="ig-models">
            <legend class="ig-label">模型（可多选，各画一份）</legend>
            <div>{_models(payload["models"])}</div>
            <div class="ig-meta" data-ig-models-hint hidden style="margin-top: 8px; border: 0">动图和 SVG 只支持 gpt-image-2.6 及以后的模型。</div>
          </fieldset>
          <div class="ig-motion" data-ig-motion hidden>
            <label><span>帧数<output data-ig-frames data-i18n-skip></output></span>
              <input type="range" name="frame_count" min="2" max="16" value="9" /></label>
            <label><span>每帧停留<output data-ig-pause data-i18n-skip></output></span>
              <input type="range" name="frame_duration_ms" min="20" max="2000" step="10" value="200" /></label>
            <div class="ig-meta" data-ig-loop data-i18n-skip></div>
          </div>
          <div class="ig-options">
            <label>尺寸<select name="size">{_options(_SIZES)}</select></label>
            <label>画质<select name="quality">{_options(_QUALITIES)}</select></label>
            <label data-ig-count>每个模型<select name="count">{_options([(n, f"{n} 张", "png") for n in "124"])}</select></label>
          </div>
          <div class="ig-meta" data-ig-vector-hint hidden>每个模型一次只能出 1 个 SVG。</div>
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
      <div class="ig-editor" data-ig-edit hidden>
        <button type="button" class="btn" data-ig-back style="margin-bottom: 16px">返回图片生成</button>
        <div class="ig-layout">
          <div class="ig-view-main">
            <div><h2 style="margin: 0">局部修改</h2><div class="muted">涂出要改的地方，再写想改成什么样。</div></div>
            <div class="ig-tools">
              <div class="ig-switch" role="group" aria-label="工具">
                <button type="button" data-tool="brush">涂抹</button>
                <button type="button" data-tool="erase">擦掉</button>
                <button type="button" data-tool="box">框选</button>
              </div>
              <label>笔刷大小<input type="range" min="10" max="200" value="70" data-ig-brush /></label>
              <div class="ig-actions">
                <button type="button" class="btn" data-ig-undo>撤销</button>
                <button type="button" class="btn" data-ig-clear>清空</button>
              </div>
            </div>
            <div class="ig-canvas" data-ig-stage><img alt="正在修改的图" draggable="false" /><canvas></canvas><div class="ig-ring" hidden></div></div>
            <div class="ig-meta">蓝色部分会重画，其余部分尽量不动。模型不会严格沿着边缘画，建议涂得比目标稍大一点。</div>
          </div>
          <form class="panel ig-info" data-ig-edit-form aria-label="修改设置">
            <label>想改成什么样
              <textarea name="prompt" rows="4" placeholder="例如：大灰狼的毛色和眼睛改成和图 2 一样，姿势不变"></textarea>
            </label>
            <div>
              <span class="ig-label">图片</span>
              <div class="ig-refs" data-ig-edit-refs>
                <div class="ig-ref is-source"><img alt="正在修改的图" data-ig-edit-source /><span>图 1，正在改</span></div>
                <button type="button" class="ig-add" data-ig-add><b aria-hidden="true">+</b><span>添加参考</span></button>
              </div>
              <div class="ig-meta" data-ig-edit-note role="status" data-i18n-skip style="color: var(--brand)"></div>
              <input type="file" data-ig-edit-files accept="image/png,image/jpeg,image/webp" multiple hidden aria-label="添加参考图" />
            </div>
            <label>图片模型<select name="model">{edit_models}</select></label>
            <div>
              <div class="field-error" data-ig-edit-error role="alert" data-i18n-skip></div>
              <button type="submit" class="btn primary ig-submit" data-ig-edit-submit>修改这一处</button>
              <p class="ig-sum" data-ig-edit-wait hidden><span>已等待</span> <span data-ig-edit-since data-i18n-skip></span></p>
            </div>
            <div><strong>修改记录</strong><div class="ig-versions" data-ig-versions data-i18n-skip style="margin-top: 8px"></div></div>
          </form>
        </div>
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
