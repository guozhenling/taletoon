"""Shared client-side JS for the workbench App Shell.

``WORKBENCH_JS`` carries the full task state machine + poller (migrated from
the legacy homepage so daily-job / manual-collect / content-decision /
multimodal-analysis flows keep working), plus the shared helpers every page
uses: ``submitTask``, ``startTaskPolling``, ``copyText``, ``showToast``, and a
DOM-ready interceptor that binds any ``<form data-task-form data-endpoint>``
to ``submitTask`` using a per-endpoint payload builder + validator registry.

The script targets elements by data-attribute (``[data-task-drawer]``,
``[data-event-log]``, ``[data-result-box]``, ``[data-status-badge]``) so the
same state renders in the global drawer on every page and (optionally) again
on the task-center page without id collisions.
"""

WORKBENCH_JS = r"""
(function () {
  const POLL_INTERVAL_MS = 1800;
  const ACTIVE_STATES = new Set(["submitting", "accepted", "running"]);
  const TERMINAL_STATES = new Set(["succeeded", "failed"]);

  const state = { status: "idle", taskId: null, taskType: null, lastEventId: 0, pollTimer: null };

  const LABELS = window.__LABELS__ || { status: {}, type: {}, stage: {} };
  const STATUS_LABELS = LABELS.status;
  const TYPE_LABELS = LABELS.type;
  const STAGE_LABELS = LABELS.stage;
  const BUTTON_LABELS = {
    idle: null, submitting: "正在提交...", accepted: "任务运行中", running: "任务运行中",
    succeeded: "再次执行", failed: "重新执行", stale: "刷新状态",
  };
  const STATUS_CLASS = { running: "running", accepted: "running", submitting: "running", succeeded: "succeeded", failed: "failed", paused: "paused", stale: "stale" };
  function stageLabel(stage){ return stage ? (STAGE_LABELS[stage] || stage) : "—"; }

  function qs(sel, root){ return (root || document).querySelector(sel); }
  function qsa(sel, root){ return Array.from((root || document).querySelectorAll(sel)); }
  function setText(sel, text){ const el = qs(sel); if(el) el.textContent = text == null ? "" : String(text); }
  function escapeHtml(s){
    return String(s == null ? "" : s).replace(/[&<>"']/g, function(c){
      return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c];
    });
  }
  function parseCsv(value){ return String(value || "").split(",").map(function(s){return s.trim();}).filter(Boolean); }
  function enc(s){ return encodeURIComponent(String(s == null ? "" : s)); }

  function showToast(message, kind, milliseconds){
    const toast = qs("[data-toast]");
    if(!toast) { window.console && console.warn(message); return; }
    toast.textContent = message;
    toast.dataset.kind = kind || "info";
    toast.hidden = false;
    clearTimeout(toast.timer);
    toast.timer = setTimeout(function(){ toast.hidden = true; }, milliseconds || 2600);
  }

  // Download links carry data-save="image" or "video". When .env names a folder
  // for that kind, the file is saved there instead of going through the browser.
  function saidWhere(saved){
    showToast((window.UI_LANG === "en" ? "Saved: " : "已保存：") + saved.folder + "/" + saved.name, "success", 7000);
  }
  function saveTo(url, options){
    showToast(window.UI_LANG === "en" ? "Saving…" : "正在保存…", "info", 600000);
    return fetch(url, Object.assign({ method: "POST" }, options || {})).then(function(r){
      return r.json().catch(function(){ return {}; }).then(function(body){
        if(!r.ok) throw new Error(typeof body.detail === "string" ? body.detail : "HTTP " + r.status);
        saidWhere(body);
      });
    }).catch(function(problem){ showToast((window.UI_LANG === "en" ? "Not saved: " : "没有保存：") + problem.message, "error", 10000); });
  }
  window.TaleToonSave = saveTo;
  document.addEventListener("click", function(event){
    const link = event.target.closest && event.target.closest("a[data-save]");
    if(!link || !(window.__DOWNLOADS__ || {})[link.dataset.save] || event.defaultPrevented || event.metaKey || event.ctrlKey) return;
    event.preventDefault();
    if(link.dataset.saving) return;
    link.dataset.saving = "1";
    saveTo(link.href).finally(function(){ delete link.dataset.saving; });
  });
  function copyText(text, button){
    navigator.clipboard.writeText(String(text || "")).then(function(){
      if(button){ const old = button.textContent; button.textContent = "已复制"; setTimeout(function(){ button.textContent = old; }, 1200); }
    });
  }
  window.copyText = copyText;
  window.escapeHtml = escapeHtml;

  // ---- per-endpoint payload builders + validators ----
  // Forms declare <form data-task-form data-endpoint="...">. The interceptor
  // builds the JSON body via the matching builder and runs the validator; a
  // non-null validator string is shown in the form's [data-field-error] and
  // aborts submission. This is where csv->list / checkbox->bool conversions live.
  // No TaleToon page currently needs a custom builder: form fields are sent as-is.
  const PAYLOAD_BUILDERS = {};
  const VALIDATORS = {};

  function setFieldError(form, message){
    const el = form.querySelector("[data-field-error]");
    if(el) el.textContent = message || "";
  }

  function setControlsLocked(locked){
    // Disable every task-form submit button on the page while a task is active
    // (single-active-task guard is server-side; this avoids confusing double-submits).
    qsa("[data-task-form] [data-submit]").forEach(function(btn){ btn.disabled = locked; });
  }

  function applyState(){
    const label = BUTTON_LABELS[state.status];
    qsa("[data-task-form]").forEach(function(form){
      const btn = form.querySelector("[data-submit]");
      const badge = form.querySelector("[data-status-badge]");
      if(btn && label && form.dataset.activeTask === "1") btn.textContent = label;
      if(badge){
        // Only the form that started the current task mirrors its status;
        // the others stay idle instead of echoing an unrelated task.
        const status = form.dataset.activeTask === "1" ? state.status : "idle";
        badge.textContent = STATUS_LABELS[status] || status;
        badge.className = "status-badge";
        if(["running","accepted","submitting"].includes(status)) badge.classList.add("is-running");
        else if(status === "succeeded") badge.classList.add("is-succeeded");
        else if(status === "failed") badge.classList.add("is-failed");
        else if(status === "stale") badge.classList.add("is-stale");
        else if(status === "paused") badge.classList.add("is-paused");
      }
    });
    setText("[data-task-title]", state.taskType ? (TYPE_LABELS[state.taskType] || state.taskType) : "暂无任务");
    setText("[data-task-status]", STATUS_LABELS[state.status] || state.status || "-");
    qsa("[data-task-status]").forEach(function(chip){ chip.className = "status-chip " + (STATUS_CLASS[state.status] || ""); });
    const drawer = qs("[data-task-drawer]");
    if(drawer) drawer.dataset.status = state.status || "";
    // Not data-task-status: that selector belongs to the drawer's status chip.
    document.body.dataset.activeTaskStatus = state.status || "";
    setControlsLocked(ACTIVE_STATES.has(state.status));
  }

  // The API's timestamps are UTC; SQLite drops the offset, so a bare
  // "2026-12-11T08:28:27" must be read as UTC, not as browser-local time.
  function parseTime(iso){
    const s = String(iso || "");
    return new Date(/^\d{4}-\d{2}-\d{2}T[\d:.]+$/.test(s) ? s + "Z" : s);
  }
  window.parseServerTime = parseTime;
  function exactTime(iso){
    try { const d = parseTime(iso); if(isNaN(d)) return String(iso); return d.toLocaleString(document.documentElement.lang || "en", { hour12: false }); }
    catch(_e){ return String(iso); }
  }
  // Relative time for people ("3 分钟前" / "3 min ago" after translation); exact time goes in a title attribute.
  function formatTime(iso){
    const d = parseTime(iso);
    if(isNaN(d)) return String(iso || "");
    const secs = Math.round((Date.now() - d.getTime()) / 1000);
    if(secs < 45) return "刚刚";
    if(secs < 3600) return Math.round(secs / 60) + " 分钟前";
    if(secs < 86400) return Math.round(secs / 3600) + " 小时前";
    if(secs < 172800) return "昨天";
    if(secs < 7 * 86400) return Math.round(secs / 86400) + " 天前";
    return d.toLocaleDateString(document.documentElement.lang || "en");
  }
  function clockTime(iso){
    const d = parseTime(iso);
    if(isNaN(d)) return "";
    return d.toLocaleTimeString(document.documentElement.lang || "en", { hour12: false });
  }
  window.formatRelativeTime = formatTime;

  function renderStatusCard(task){
    if(!task) return;
    qsa("[data-task-status-card]").forEach(function(card){
      const setK = function(k, v){ const el = card.querySelector('[data-k="' + k + '"]'); if(el) el.textContent = v == null ? "—" : v; };
      setK("task_type", TYPE_LABELS[task.task_type] || task.task_type || "—");
      setK("status", STATUS_LABELS[task.status] || task.status);
      setK("stage", stageLabel(task.stage || task.current_stage));
      setK("updated_at", task.updated_at ? formatTime(task.updated_at) : "—");
      const upd = card.querySelector('[data-k="updated_at"]');
      if(upd && task.updated_at) upd.title = exactTime(task.updated_at);
      setK("progress_message", task.progress_message || (task.status === "succeeded" ? "任务已完成" : "—"));
      setK("warnings", String((task.warnings || []).length));
    });
    qsa("[data-production-node-summary]").forEach(function(summary){
      const child = task.child_progress;
      if(!child){ summary.textContent = "当前任务没有生产节点。"; return; }
      summary.innerHTML = renderNodeProgress(child, task);
    });
  }

  // Production progress as one stacked bar + counts, with failing targets
  // grouped by node kind; the raw identifiers stay in a disclosure.
  function renderNodeProgress(child, task){
    const c = child.counts || {};
    const total = c.total || 0;
    const parts = [
      ["succeeded", "成功", "var(--success)"], ["running", "运行中", "var(--info)"],
      ["pending", "待处理", "var(--border-strong)"], ["blocked", "阻塞", "var(--warning)"], ["failed", "失败", "var(--danger)"],
    ];
    const bar = parts.map(function(p){
      const n = c[p[0]] || 0;
      return n ? '<span title="' + p[1] + " " + n + '" style="flex:' + n + ";background:" + p[2] + '"></span>' : "";
    }).join("");
    const legend = parts.filter(function(p){ return (c[p[0]] || 0) > 0; }).map(function(p){
      return '<span style="display:inline-flex;align-items:center;gap:6px"><span aria-hidden="true" style="width:8px;height:8px;border-radius:2px;background:' + p[2] + '"></span><span>' + p[1] + " " + (c[p[0]] || 0) + "</span></span>";
    }).join("");
    const failures = child.failure_node_ids || [];
    const groups = {};
    failures.forEach(function(id){ const kind = String(id).split(":")[0]; groups[kind] = (groups[kind] || 0) + 1; });
    const groupHtml = Object.keys(groups).map(function(kind){
      return '<li><span class="status-chip failed">' + escapeHtml(stageLabel(kind)) + "</span> <span>" + groups[kind] + " 个节点</span></li>";
    }).join("");
    return '<p class="hint" style="margin:0 0 8px">总节点 ' + total + "</p>" +
      '<div style="display:flex;height:8px;border-radius:4px;overflow:hidden;background:var(--surface-sunken);gap:1px">' + bar + "</div>" +
      '<div style="display:flex;flex-wrap:wrap;gap:16px;margin-top:10px;font-size:12px;color:var(--ink-muted)">' + legend + "</div>" +
      (failures.length
        ? '<h3 style="margin:16px 0 8px">需要处理的节点</h3><ul style="list-style:none;margin:0;padding:0;display:grid;gap:6px">' + groupHtml + "</ul>" +
          '<details class="diag"><summary>查看节点标识</summary><pre>' + escapeHtml(failures.join("\n")) + "</pre></details>"
        : '<p class="hint" style="margin-top:12px">没有失败或阻塞的节点。</p>') +
      (task.delivery_variant_id ? '<p class="hint" style="margin-top:8px">交付版本：' + escapeHtml(task.delivery_variant_id) + "</p>" : "");
  }

  function durationText(task){
    const start = task.started_at || task.submitted_at;
    if(!start) return "—";
    const end = task.finished_at ? parseTime(task.finished_at) : (ACTIVE_STATES.has(task.status) ? new Date() : (task.updated_at ? parseTime(task.updated_at) : null));
    if(!end) return "—";
    let secs = Math.max(0, Math.round((end - parseTime(start)) / 1000));
    const h = Math.floor(secs / 3600); secs -= h * 3600;
    const m = Math.floor(secs / 60); const s = secs - m * 60;
    const pad = function(n){ return String(n).padStart(2, "0"); };
    return (h ? h + ":" + pad(m) : m) + ":" + pad(s);
  }

  function loadRecentTasks(){
    const body = qs("[data-recent-rows]");
    if(!body) return;
    fetch("/workbench/tasks?limit=20").then(function(r){ return r.json(); }).then(function(data){
      const tasks = data.tasks || [];
      if(!tasks.length){ body.innerHTML = '<tr><td colspan="5" class="hint">还没有任务。</td></tr>'; return; }
      body.innerHTML = tasks.map(function(t){
        const cls = STATUS_CLASS[t.status] || "";
        return '<tr data-task-row="' + escapeHtml(t.task_id) + '" style="cursor:pointer">' +
          '<td><a href="#" class="row-link" data-inspect-task="' + escapeHtml(t.task_id) + '">' + escapeHtml(TYPE_LABELS[t.task_type] || t.task_type) + "</a>" +
          (t.error_message ? '<div class="hint" style="color:var(--danger)">' + escapeHtml(String(t.error_message).slice(0, 120)) + "</div>" : "") + "</td>" +
          '<td style="white-space:nowrap">' + escapeHtml(stageLabel(t.stage)) + "</td>" +
          '<td><span class="status-chip ' + cls + '">' + escapeHtml(STATUS_LABELS[t.status] || t.status) + "</span></td>" +
          '<td title="' + escapeHtml(t.submitted_at ? exactTime(t.submitted_at) : "") + '">' + escapeHtml(t.submitted_at ? formatTime(t.submitted_at) : "—") + "</td>" +
          '<td class="num">' + durationText(t) + "</td></tr>";
      }).join("");
    }).catch(function(){ body.innerHTML = '<tr><td colspan="5" class="hint">任务列表读取失败。</td></tr>'; });
  }

  function inspectTask(taskId){
    stopPolling();
    state.taskId = taskId;
    state.lastEventId = 0;
    qsa("[data-event-log]").forEach(function(log){ log.innerHTML = '<div class="empty">还没有事件。提交任务后执行过程会实时显示。</div>'; });
    qsa("[data-task-row]").forEach(function(row){ row.setAttribute("aria-selected", row.dataset.taskRow === taskId ? "true" : "false"); });
    fetch("/workbench/tasks/" + enc(taskId)).then(function(r){ return r.json(); }).then(function(task){
      state.taskType = task.task_type;
      state.status = task.status;
      renderStatusCard(task);
      appendEvents(task.events || []);
      applyState();
      renderResult(task);
      if(ACTIVE_STATES.has(task.status)) startTaskPolling(taskId);
    });
  }
  window.inspectTask = inspectTask;

  function appendEvents(events){
    if(!events.length) return;
    qsa("[data-event-log]").forEach(function(log){
      if(log.querySelector(".empty")) log.innerHTML = "";
      const atBottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 24;
      for(let i=0;i<events.length;i++){
        const ev = events[i];
        const row = document.createElement("div");
        row.className = "event-row";
        row.innerHTML =
          '<span title="' + escapeHtml(ev.timestamp ? exactTime(ev.timestamp) : "") + '">' + (ev.timestamp ? clockTime(ev.timestamp) : "") + "</span>" +
          "<span>" + escapeHtml(ev.stage ? stageLabel(ev.stage) : "") + "</span>" +
          '<span class="lvl lvl-' + escapeHtml(ev.level || "") + '">' + escapeHtml(ev.level || "") + "</span>" +
          "<span>" + escapeHtml(ev.message || "") + "</span>";
        log.appendChild(row);
      }
      if(atBottom) log.scrollTop = log.scrollHeight;
    });
    state.lastEventId = events.reduce(function(m, ev){ return Math.max(m, ev.event_id || 0); }, state.lastEventId);
  }

  function downloadBtn(reportPath){
    if(!reportPath) return "";
    const parts = String(reportPath).split("/").filter(Boolean);
    const name = parts[parts.length - 1];
    if(!name) return "";
    return '<div style="margin-top:6px"><a class="btn primary" href="/reports/' + enc(name) + '/download">下载报告</a></div>';
  }

  function renderResult(task){
    qsa("[data-result-box]").forEach(function(box){
      if(state.status === "succeeded"){
        const art = task.artifacts || {};
        const rs = task.result_summary || {};
        const warnings = task.warnings || [];
        const warnHtml = warnings.length
          ? '<div class="hint" style="color:var(--warn);margin-top:8px">警告（' + warnings.length + "）：" + escapeHtml(warnings.join("； ")) + "</div>"
          : "";
        let statsHtml;
        if(task.task_type === "content_decision"){
          const enhancedBadge = rs.enhanced ? '<span style="color:var(--accent);margin-left:6px">[LLM打磨]</span>' : "";
          statsHtml = '<div class="hint" style="margin-top:8px">证据 ' + (rs.evidence_count ?? 0) + " 条 · 选题 " + (rs.opportunities_count ?? 0) + " 个 · 日历 " + (rs.calendar_items_count ?? 0) + " 天" + enhancedBadge + "</div>" +
            (rs.positioning_summary ? '<div class="hint" style="margin-top:4px">定位：' + escapeHtml(rs.positioning_summary) + "</div>" : "");
        } else if(task.task_type === "multimodal_analysis"){
          statsHtml = '<div class="hint" style="margin-top:8px">多模态分析：成功 ' + (rs.created ?? 0) + " · 失败 " + (rs.failed ?? 0) + " · 跳过 " + (rs.skipped ?? 0) + " · 共 " + (rs.total ?? 0) + "</div>";
        } else if(task.task_type === "cover_paradigm_analysis"){
          statsHtml = '<div class="hint" style="margin-top:8px">封面范式分析：已分析 ' + (rs.analyzed ?? 0) + " · 失败 " + (rs.failed ?? 0) + " · 跳过 " + (rs.skipped ?? 0) + " · 账号范式 " + (rs.account_paradigms ?? 0) + " · 垂类范式 " + (rs.vertical_paradigms ?? 0) + "</div>";
        } else {
          const persisted = rs.persisted || {};
          statsHtml = '<div class="hint" style="margin-top:8px">入库：创作者 ' + (persisted.creators ?? 0) + " · 内容 " + (persisted.content_items ?? 0) + " · 信号 " + (persisted.signal_events ?? 0) + " · 任务 " + (persisted.job_runs ?? 0) + "</div>";
        }
        const reportPath = art.report_path || rs.report_artifact;
        const reportLine = reportPath
          ? '<p class="artifact-path"><span>报告：</span>' + escapeHtml(reportPath) + "</p>" + downloadBtn(reportPath)
          : '<p class="artifact-path">该任务无报告产物，结果见相关详情页。</p>';
        box.innerHTML = reportLine + statsHtml + warnHtml;
      } else if(state.status === "failed"){
        const raw = escapeHtml(JSON.stringify(task.error_payload || task, null, 2));
        box.innerHTML =
          '<p style="color:var(--err);font-weight:600;margin:0 0 6px">' + escapeHtml(task.error_message || "任务执行失败。") + "</p>" +
          '<p class="hint">建议：检查输入参数与 .env 配置后，点击「重新执行」重试。</p>' +
          '<details class="diag"><summary>查看诊断详情</summary><pre>' + raw + "</pre></details>";
      }
    });
  }

  async function pollOnce(){
    if(!state.taskId) return;
    try {
      const [taskRes, evRes] = await Promise.all([
        fetch("/workbench/tasks/" + enc(state.taskId)),
        fetch("/workbench/tasks/" + enc(state.taskId) + "/events?after_event_id=" + state.lastEventId),
      ]);
      if(!taskRes.ok) return;
      const task = await taskRes.json();
      const evData = evRes.ok ? await evRes.json() : { events: [] };
      appendEvents(evData.events || []);
      const prev = state.status;
      state.status = task.status;
      renderStatusCard(task);
      setText("[data-task-stage]", stageLabel(task.stage || task.current_stage));
      applyState();
      if(TERMINAL_STATES.has(state.status)){ renderResult(task); stopPolling(); }
      else if(prev !== state.status){ renderResult(task); }
    } catch(_e){ /* transient network error; keep polling */ }
  }
  function startTaskPolling(taskId){
    stopPolling();
    if(taskId) state.taskId = taskId;
    pollOnce();
    state.pollTimer = setInterval(pollOnce, POLL_INTERVAL_MS);
  }
  function stopPolling(){
    if(state.pollTimer){ clearInterval(state.pollTimer); state.pollTimer = null; }
  }
  window.startTaskPolling = startTaskPolling;



  function initReportDeletes(){
    qsa("[data-report-delete]").forEach(function(button){
      button.addEventListener("click", function(){
        const name = button.dataset.reportName;
        const deleteUrl = button.dataset.reportDeleteUrl || (name ? "/reports/" + enc(name) : "");
        if(!deleteUrl) return;
        if(!window.confirm(window.T ? window.T("确认删除这份报告？删除后不会进入回收站，如有需要可以重新生成。") : "确认删除这份报告？删除后不会进入回收站，如有需要可以重新生成。")) return;
        fetch(deleteUrl, { method: "DELETE" })
          .then(function(resp){
            if(!resp.ok){
              return resp.json().then(function(data){ throw new Error(data.detail || "删除失败"); });
            }
            return resp.json();
          })
          .then(function(){
            showToast("已删除：" + (name || "报告"), "success");
            window.location.reload();
          })
          .catch(function(err){ showToast(err.message || "删除失败", "error"); });
      });
    });
  }

  document.addEventListener("visibilitychange", function(){
    if(document.hidden) stopPolling();
    else if(ACTIVE_STATES.has(state.status)) startTaskPolling(state.taskId);
  });

  // Core submit: POST JSON (or FormData for multipart forms), transition state,
  // start polling, render into drawer. When ``payload`` is a FormData instance
  // (file-upload forms set enctype="multipart/form-data"), the browser sets the
  // multipart boundary itself — we must NOT set Content-Type manually.
  async function submitTask(endpoint, payload, options){
    const submitter = options && options.submitter;
    const form = options && options.form;
    if(form) form.dataset.activeTask = "1";
    state.status = "submitting";
    applyState();
    showToast("任务提交中...", "info");
    try {
      const isMultipart = (typeof FormData !== "undefined") && (payload instanceof FormData);
      const res = await fetch(endpoint, {
        method: "POST",
        headers: isMultipart ? {} : { "Content-Type": "application/json" },
        body: isMultipart ? payload : JSON.stringify(payload),
      });
      const data = await res.json();
      if(!res.ok){
        state.status = "failed";
        renderResult({ error_message: data.detail || ("请求失败：" + res.status), error_payload: data });
        showToast(data.detail || "任务提交失败", "error");
        applyState();
        return;
      }
      state.taskId = data.task_id;
      state.taskType = data.task_type;
      state.status = data.status || "accepted";
      state.lastEventId = 0;
      appendEvents(data.events || []);
      renderStatusCard(data);
      applyState();
      showToast("任务已提交：" + (data.task_id || ""), "success");
      if(TERMINAL_STATES.has(state.status)) renderResult(data);
      else startTaskPolling(data.task_id);
    } catch(e){
      state.status = "failed";
      renderResult({ error_message: "网络错误，提交未完成。", error_payload: { detail: String(e) } });
      showToast("网络错误，提交未完成", "error");
      applyState();
    }
  }
  window.submitTask = submitTask;

  function setDrawer(open){
    const drawer = qs("[data-task-drawer]");
    if(!drawer) return;
    drawer.classList.toggle("is-open", open);
    qsa("[data-task-toggle]").forEach(function(b){ b.setAttribute("aria-expanded", open ? "true" : "false"); });
  }
  document.addEventListener("click", function(event){
    if(event.target.closest("[data-task-toggle]")){ const d = qs("[data-task-drawer]"); setDrawer(!(d && d.classList.contains("is-open"))); return; }
    if(event.target.closest("[data-task-close]")){ setDrawer(false); return; }
    const d = qs("[data-task-drawer]");
    if(d && d.classList.contains("is-open") && !d.contains(event.target)) setDrawer(false);
  });
  document.addEventListener("keydown", function(event){ if(event.key === "Escape") setDrawer(false); });

  // Bind every <form data-task-form data-endpoint> on the page.
  document.addEventListener("DOMContentLoaded", function(){
    initReportDeletes();
    loadRecentTasks();
    document.addEventListener("click", function(event){
      const link = event.target.closest("[data-inspect-task]") || event.target.closest("[data-task-row]");
      if(link){ event.preventDefault(); inspectTask(link.dataset.inspectTask || link.dataset.taskRow); return; }
      if(event.target.closest("[data-recent-refresh]")) loadRecentTasks();
    });
    qsa("[data-task-form]").forEach(function(form){
      form.addEventListener("submit", function(event){
        event.preventDefault();
        if(ACTIVE_STATES.has(state.status)) return;
        const endpoint = form.dataset.endpoint;
        const isMultipart = form.getAttribute("enctype") === "multipart/form-data";
        if(isMultipart){
          // Multipart forms (file uploads) post FormData directly — the backend
          // reads Form/File fields, not JSON. Skip the JSON validator/builder.
          const fd = new FormData(form);
          // Minimal client-side check: ensure a file was selected.
          const fileField = form.querySelector('input[type="file"]');
          if(fileField && !fileField.files.length){
            setFieldError(form, "请选择一个视频文件。");
            return;
          }
          setFieldError(form, "");
          const submitter = event.submitter || qs("[data-submit]", form);
          submitTask(endpoint, fd, { submitter: submitter, form: form });
          return;
        }
        const fd = new FormData(form);
        const validator = VALIDATORS[endpoint];
        if(validator){
          const err = validator(fd);
          setFieldError(form, err);
          if(err) return;
        } else {
          setFieldError(form, "");
        }
        const builder = PAYLOAD_BUILDERS[endpoint] || (function(d){ return Object.fromEntries(d.entries()); });
        const submitter = event.submitter || qs("[data-submit]", form);
        submitTask(endpoint, builder(fd), { submitter: submitter, form: form });
      });
    });
    // Copy buttons that carry their text inline.
    qsa("[data-copy-text]").forEach(function(btn){
      btn.addEventListener("click", function(){ copyText(btn.dataset.copyText, btn); });
    });
    // Rehydrate the latest task on load so a refresh mid-run resumes polling.
    fetch("/workbench/tasks/latest").then(function(r){ return r.json(); }).then(function(payload){
      const task = payload.task;
      if(!task) return;
      state.taskId = task.task_id;
      state.taskType = task.task_type;
      state.status = task.status;
      state.lastEventId = 0;
      // Mark the matching form on this page (if any) as the active one.
      const typeToEndpoint = {
        picturebook_images: "/workbench/tasks/picturebook-images",
        picturebook_tts: "/workbench/tasks/picturebook-tts",
        picturebook_video: "/workbench/tasks/picturebook-video",
        picturebook_full_pipeline: "/workbench/tasks/picturebook-full-pipeline",
      };
      const ep = typeToEndpoint[task.task_type];
      if(ep){ const f = qs('[data-endpoint="' + ep + '"]'); if(f) f.dataset.activeTask = "1"; }
      renderStatusCard(task);
      setText("[data-task-stage]", stageLabel(task.stage || task.current_stage));
      appendEvents(task.events || []);
      applyState();
      if(TERMINAL_STATES.has(state.status)) renderResult(task);
      else if(ACTIVE_STATES.has(state.status)) startTaskPolling(task.task_id);
    }).catch(function(){ /* fresh install: no latest task */ });
  });
})();
"""
