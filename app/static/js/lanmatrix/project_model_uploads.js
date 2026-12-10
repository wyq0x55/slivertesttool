/* Manager-only upload board. Browser transfers are hints, never server jobs;
 * a receipt's ID links the two as soon as the server lists it. */
window.LMModelUploads = function (pid, reloadModels) {
  "use strict";
  const el = (id) => document.getElementById(id);
  const section = el("lm-model-activity");
  const list = el("lm-upload-list");
  const receipt = el("lm-upload-receipt"), receiptPanel = el("lm-upload-receipt-panel");
  const sync = el("lm-upload-sync");
  const transfers = el("lm-upload-transfers"), empty = el("lm-upload-empty");
  const label = { queued: "已排队", running: "处理中", succeeded: "已完成", failed: "失败" };
  const stages = {
    queued: "等待后台处理", bundle_validate: "校验上传信息", bundle_store: "保存模型文件",
    bundle_dependencies: "检查模型依赖", bundle_bind: "解析上传的 .sil", bundle_generate: "生成 .sil",
    silver_launch: "启动 Silver", silver_add_module: "加载 DLL 和 SBS", silver_configure: "设置模型属性",
    silver_save: "保存 .sil", bundle_publish: "登记生成的模型", worker_interrupted: "后台任务中断", completed: "模型已生成",
  };
  let allowed = false, sequence = 0, timer = null, retryDelay = 3000, pageActive = true;
  let jobs = [], legacyFailure = null, readyIds = new Set();
  let loadedJobs = false, lastHints = "";
  let linked = null, openedLink = null;
  const entries = new Map();
  const active = (job) => job.status === "queued" || job.status === "running";
  const stageLabel = (stage) => Object.hasOwn(stages, stage) ? stages[stage] : stage;
  const linkedId = () => {
    const match = /^#lm-upload-job-([1-9]\d*)$/.exec(window.location?.hash || "");
    const id = match && Number(match[1]);
    return Number.isSafeInteger(id) ? id : null;
  };

  function addText(parent, tag, value, className) {
    const node = document.createElement(tag);
    node.textContent = value;
    if (className) node.className = className;
    parent.append(node);
    return node;
  }

  function reportText(job, diagnostic) {
    const stage = diagnostic?.stage || job.error?.stage || job.stage;
    const lines = [`任务 #${job.id} · ${job.name}` + (job.version ? " · " + job.version : ""),
      "失败阶段：" + (stage && stageLabel(stage) !== stage ? stageLabel(stage) + " (" + stage + ")" : stage || "未记录")];
    if (job.error?.message) lines.push("错误摘要：" + job.error.message);
    if (!diagnostic) {
      lines.push("", "此任务没有保存详细诊断，无法从这条记录还原原始异常或控制台输出。");
      return lines.join("\n");
    }
    if (diagnostic.truncated) lines.push("注意：部分诊断已截断，以下仅显示已保留内容。");
    lines.push("失败操作：" + (diagnostic.operation || "未记录"), "", "异常链（从外层到内层）：");
    const chain = Array.isArray(diagnostic.exception_chain) ? diagnostic.exception_chain : [];
    if (!chain.length) lines.push("未记录原始异常。");
    for (const cause of chain) {
      lines.push((cause.type || "类型未记录") + ": " + (cause.message || "异常消息为空"));
      lines.push(cause.traceback || "（未记录调用栈）");
    }
    const log = diagnostic.console;
    lines.push("", "Silver 控制台" + (log?.truncated ? "（已截断）：" : "："));
    if (log?.truncated) lines.push("仅保留日志末尾片段。");
    const unavailable = { missing: "未找到控制台日志文件。", empty: "控制台日志为空。", unreadable: "无法读取控制台日志。",
      not_captured: "此阶段未采集控制台输出。" };
    lines.push(log?.status === "available" ? log.text || "未记录输出内容。"
      : (Object.hasOwn(unavailable, log?.status) ? unavailable[log.status] : "未记录控制台状态。"));
    return lines.join("\n");
  }

  async function copyReport(report, live) {
    let message;
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(report.textContent);
      } else {
        // HTTP intranet deployments do not have the Async Clipboard API.
        selectReport(report);
        if (!document.execCommand?.("copy")) throw new Error("Clipboard unavailable");
      }
      message = "已复制错误详情。";
    } catch (_) {
      selectReport(report);
      message = "浏览器未允许自动复制。已选中详情，请使用系统的复制命令。";
    }
    live.textContent = live.textContent === message ? message + "\u00a0" : message;
  }

  function selectReport(report) {
    report.focus();
    const range = document.createRange();
    range.selectNodeContents(report);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
  }

  function attachDiagnostics(row, key, job) {
    const panel = document.createElement("div");
    row.body.append(panel);
    const live = addText(panel, "p", "");
    live.setAttribute("role", "status");
    let state = "idle", retry = null;
    const current = () => allowed && entries.get(key) === row && row.load === load;
    async function load() {
      if (!current() || state === "loading" || state === "done") return;
      state = "loading";
      retry?.remove();
      live.textContent = "正在读取这次任务的错误详情…";
      try {
        // Never substitute raw audit fields for the protected, sanitized report.
        const detail = linked?.id === job.id && linked.job?.status === "failed" ? linked.job
          : (await LMApi.getModelUploadJob(pid, job.id)).upload_job;
        if (!current()) return;
        if (detail?.id !== job.id || detail.status !== "failed") throw new Error("Unexpected job detail");
        const report = addText(panel, "pre", reportText(detail, detail.error_diagnostics), "lm-upload-report");
        report.tabIndex = 0;
        report.setAttribute("role", "region");
        report.setAttribute("aria-label", "任务 #" + job.id + " 错误详情");
        const button = addText(panel, "button", "复制错误详情", "btn btn-sm");
        button.type = "button";
        button.addEventListener("click", () => { void copyReport(report, live); });
        live.textContent = "";
        state = "done";
      } catch (ex) {
        if (!current()) return;
        if (ex.status === 401 || ex.status === 403) {
          setAccess(false, []); void reloadModels(); return;
        }
        state = "error";
        live.textContent = ex.status === 404 ? "本项目中未找到这次任务。" : "暂时无法读取错误详情。";
        retry = addText(panel, "button", "重试读取详情", "btn btn-sm");
        retry.type = "button";
        retry.addEventListener("click", load);
      }
    }
    row.load = load;
    if (row.details.open) void load();
  }

  function renderHints() {
    const hints = allowed ? (window.LMModelUploadStatus?.forProject?.(pid) || []) : [];
    // After handoff the server owns the worklist. Do not resurrect a completed
    // task from this browser's half-hour transfer notification.
    const visible = hints.filter((r) => r.state === "sending" || r.state === "awaiting_receipt");
    // Every byte notification comes here; avoid rewriting the DOM when the
    // displayed progress hasn't changed. Do not poll the server per byte.
    const snapshot = JSON.stringify(visible);
    if (snapshot !== lastHints) {
      lastHints = snapshot;
      transfers.replaceChildren();
      for (const r of visible) {
        addText(transfers, "p", "此浏览器 · " + r.label + "：" + r.description);
      }
    }
    empty.hidden = !allowed || !loadedJobs || !!(visible.length || list.children.length);
  }

  function render() {
    const records = jobs.map((job) => [`job-${job.id}`, job, false, list]);
    if (legacyFailure) records.push([`legacy-${legacyFailure.id}`, legacyFailure, true, list]);
    // An explicit receipt link remains usable without turning an archived job
    // back into outstanding work. Leaving the hash removes the separate view.
    const pinned = linked?.id === linkedId() && linked?.job && !jobs.some((j) => j.id === linked.id)
      ? linked.job : null;
    receiptPanel.hidden = !pinned;
    if (pinned) records.push([`job-${pinned.id}`, pinned, false, receipt]);
    const keep = new Set();
    records.forEach(([key, job, legacy, parent], index) => {
      keep.add(key);
      let row = entries.get(key);
      if (!row) {
        const details = document.createElement("details");
        const summary = document.createElement("summary");
        const body = document.createElement("div");
        details.append(summary, body);
        row = { details, summary, body, snapshot: null };
        if (!legacy) details.id = "lm-upload-job-" + job.id;
        details.addEventListener("toggle", () => { if (details.open) void row.load?.(); });
        entries.set(key, row);
      }
      const position = parent === receipt ? 0 : index;
      if (parent.children[position] !== row.details) {
        parent.insertBefore(row.details, parent.children[position] || null);
      }
      const status = legacy ? "failed" : job.status;
      const stage = job.error?.stage || job.stage;
      const date = job.created_at && new Date(job.created_at);
      const when = date && !Number.isNaN(date.getTime()) ? date.toLocaleString() : "";
      // Only the individual job endpoint sanitizes technical diagnostics.
      // Historical synchronous audit messages may contain unsanitized paths.
      const message = legacy ? null : job.error?.message;
      const hint = legacy ? null : job.error?.hint;
      const title = job.name + (job.version ? " · " + job.version : "");
      const snapshot = JSON.stringify([title, status, stage, when, message, hint, job.files]);
      if (snapshot === row.snapshot) return;
      row.snapshot = snapshot;
      row.load = null;
      row.summary.textContent = title;
      addText(row.summary, "span", label[status] || "状态待确认",
        "tag " + ({ failed: "tag-bad", succeeded: "tag-ok" }[status] || "tag-kind"));
      if (status === "failed") addText(row.summary, "span", " · " + (stageLabel(stage) || "阶段未记录") +
        (legacy ? " · 查看摘要" : " · 查看错误详情"));
      row.body.replaceChildren();
      const id = legacy ? "历史上传" : "任务 #" + job.id;
      addText(row.body, "p", [id, when, stageLabel(stage)].filter(Boolean).join(" · "));
      if (status === "queued" || status === "running") {
        addText(row.body, "p", "文件已接收，可以离开此页。返回模型管理即可查看结果。");
      } else if (status === "failed") {
        addText(row.body, "p", message || "模型未能生成。");
        if (hint) addText(row.body, "p", "建议：" + hint);
      }
      if (Array.isArray(job.files) && job.files.length) {
        addText(row.body, "p", "文件：" + job.files.map((f) => String(f).split(/[\\/]/).pop()).join("、"));
      }
      if (status === "failed") {
        if (legacy) addText(row.body, "p", "这次上传没有任务回执，仅保留失败摘要。");
        else attachDiagnostics(row, key, job);
      }
    });
    for (const [key, row] of entries) {
      if (!keep.has(key)) { row.details.remove(); entries.delete(key); }
    }
    renderHints();
  }

  function schedule(delay) {
    clearTimeout(timer);
    if (allowed && pageActive && !document.hidden) timer = setTimeout(refresh, delay);
  }

  function setAccess(canManage, models) {
    allowed = canManage;
    section.hidden = !allowed;
    readyIds = new Set(models.map((model) => model.id));
    if (!allowed) {
      ++sequence;
      clearTimeout(timer);
      jobs = []; loadedJobs = false; legacyFailure = null; linked = null; openedLink = null;
      sync.textContent = "";
    }
    render();
  }

  async function refresh() {
    if (!allowed || !pageActive || document.hidden) return;
    clearTimeout(timer);
    const ticket = ++sequence;
    try {
      const { upload_jobs: next, legacy_failure: legacy, latest_model_id: latest } =
        await LMApi.listModelUploadJobs(pid, { view: "board" });
      if (ticket !== sequence) return;
      const id = linkedId();
      if (id && !next.some((j) => j.id === id)) {
        // A bookmarked receipt can be complete, resolved or not the newest failure.
        if (linked?.id !== id || (linked.job && active(linked.job))) {
          let job = null;
          try { job = (await LMApi.getModelUploadJob(pid, id)).upload_job; }
          catch (ex) { if (ex.status !== 404) throw ex; }
          if (ticket !== sequence) return;
          if (job && job.id !== id) throw new Error("Unexpected linked job");
          linked = { id, job };
        }
      } else linked = null;
      const previous = new Map(jobs.map((j) => [j.id, j.status]));
      const changed = next.filter((j) => previous.has(j.id) && previous.get(j.id) !== j.status);
      jobs = next; legacyFailure = legacy || null; loadedJobs = true;
      render();
      const target = entries.get("job-" + id);
      if (target && openedLink !== id) {
        openedLink = id;
        target.details.open = true;
        target.summary.focus();
      }
      sync.textContent = changed.length
        ? changed.map((j) => `${j.name}：${label[j.status] || "状态待确认"}`).join("；")
        : "";
      if (id && !target) sync.textContent = "本项目中未找到链接对应的任务 #" + id + "。";
      // Disappearing from the board is not proof of success (another failure
      // may take its place). Only refresh cards on evidence of a publication.
      if (latest && !readyIds.has(latest)) {
        if (!await reloadModels()) throw new Error("ready list not available");
        if (ticket !== sequence) return;
      }
      retryDelay = 3000;
      // The next upload may start on another browser or its receipt event may
      // be missed. Continue discovery while visible, not at the active rate.
      schedule(jobs.some(active) ? 3000 : 30000);
    } catch (ex) {
      if (ticket !== sequence) return;
      if (ex.status === 401 || ex.status === 403) {
        setAccess(false, []);
        void reloadModels();
        return;
      }
      sync.textContent = "状态暂未更新，将自动重试。也可以点「刷新状态」。";
      schedule(retryDelay);
      retryDelay = Math.min(30000, retryDelay * 2);
    }
  }

  window.addEventListener("lm-model-upload-accepted", (event) => {
    if (Number(event.detail?.projectId) === pid) void refresh();
  });
  window.addEventListener("lm-model-upload-change", renderHints);
  el("lm-upload-refresh").addEventListener("click", refresh);
  window.addEventListener("hashchange", () => {
    openedLink = null; linked = null; render(); void refresh();
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) clearTimeout(timer);
    else void refresh();
  });
  // Drop both cached reports and outstanding detail reads before bfcache.
  // project_models rechecks session/project permissions on persisted pageshow.
  window.addEventListener("pagehide", () => { pageActive = false; setAccess(false, []); });
  window.addEventListener("pageshow", () => { pageActive = true; });
  return { setAccess, refresh };
};
