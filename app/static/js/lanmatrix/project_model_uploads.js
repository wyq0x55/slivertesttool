/* Manager-only upload board. Browser transfers are hints, never server jobs;
 * a receipt's ID links the two as soon as the server lists it. */
window.LMModelUploads = function (pid, reloadModels) {
  "use strict";
  const el = (id) => document.getElementById(id);
  const section = el("lm-model-activity");
  const list = el("lm-upload-list");
  const sync = el("lm-upload-sync");
  const transfers = el("lm-upload-transfers"), empty = el("lm-upload-empty");
  const label = { queued: "已排队", running: "处理中", succeeded: "已完成", failed: "失败" };
  const stages = {
    queued: "等待后台处理", bundle_validate: "校验上传信息", bundle_store: "保存模型文件",
    bundle_dependencies: "检查模型依赖", bundle_bind: "解析上传的 .sil", bundle_generate: "生成 .sil",
    silver_launch: "启动 Silver", silver_add_module: "加载 DLL 和 SBS", silver_configure: "设置模型属性",
    silver_save: "保存 .sil", completed: "模型已生成",
  };
  let allowed = false, sequence = 0, timer = null, retryDelay = 3000, pageActive = true;
  let jobs = [], historical = [], readyIds = new Set(), recheckModels = false;
  let loadedJobs = false, lastHints = "";
  const entries = new Map();
  const active = (job) => job.status === "queued" || job.status === "running";

  function addText(parent, tag, value, className) {
    const node = document.createElement(tag);
    node.textContent = value;
    if (className) node.className = className;
    parent.append(node);
  }

  function renderHints() {
    const hints = allowed ? (window.LMModelUploadStatus?.forProject?.(pid) || []) : [];
    const visible = hints.filter((r) => r.state !== "accepted" || !jobs.some((j) => j.id === r.jobId));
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
    empty.hidden = !allowed || !loadedJobs || !!(visible.length || entries.size);
  }

  function render() {
    const records = jobs.map((job) => [`job-${job.id}`, job, false])
      .concat(historical.filter((failure) => !failure.upload_job_id)
        .map((failure) => [`legacy-${failure.id}`, failure, true]));
    const keep = new Set();
    records.forEach(([key, job, legacy], index) => {
      keep.add(key);
      let row = entries.get(key);
      if (!row) {
        const details = document.createElement("details");
        const summary = document.createElement("summary");
        const body = document.createElement("div");
        details.append(summary, body);
        row = { details, summary, body, snapshot: null };
        entries.set(key, row);
      }
      if (list.children[index] !== row.details) {
        list.insertBefore(row.details, list.children[index] || null);
      }
      const status = legacy ? "failed" : job.status;
      const stage = job.error?.stage || job.stage;
      const date = job.created_at && new Date(job.created_at);
      const when = date && !Number.isNaN(date.getTime()) ? date.toLocaleString() : "";
      // The old audit can contain raw logs and full paths. Do not put those on
      // the page. The new worker contract has operator-safe message/hint fields.
      // Older synchronous failures still carry user-facing, non-log hints, but
      // their message may embed a path supplied by the simulation tool.
      const message = legacy ? null : job.error?.message;
      const hint = legacy ? job.hint : job.error?.hint;
      const title = job.name + (job.version ? " · " + job.version : "");
      const snapshot = JSON.stringify([title, status, stage, when, message, hint, job.files]);
      if (snapshot === row.snapshot) return;
      row.snapshot = snapshot;
      row.summary.textContent = title;
      addText(row.summary, "span", label[status] || "状态待确认",
        "tag " + ({ failed: "tag-bad", succeeded: "tag-ok" }[status] || "tag-kind"));
      row.body.replaceChildren();
      const id = legacy ? "历史上传" : "任务 #" + job.id;
      addText(row.body, "p", [id, when, stages[stage]].filter(Boolean).join(" · "));
      if (status === "queued" || status === "running") {
        addText(row.body, "p", "文件已接收，可以离开此页。返回模型管理即可查看结果。");
      } else if (status === "failed") {
        addText(row.body, "p", message || "模型未能生成。");
        addText(row.body, "p", hint || "请核对模型文件和依赖后重新上传。");
      }
      if (Array.isArray(job.files) && job.files.length) {
        addText(row.body, "p", "文件：" + job.files.map((f) => String(f).split(/[\\/]/).pop()).join("、"));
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

  function setAccess(canManage, failures, models) {
    allowed = canManage;
    section.hidden = !allowed;
    historical = allowed ? failures : [];
    readyIds = new Set(models.map((model) => model.id));
    if (!allowed) {
      ++sequence;
      clearTimeout(timer);
      jobs = []; loadedJobs = false; recheckModels = false;
      sync.textContent = "";
    }
    render();
  }

  async function refresh() {
    if (!allowed || !pageActive || document.hidden) return;
    clearTimeout(timer);
    const ticket = ++sequence;
    try {
      const { upload_jobs: next } = await LMApi.listModelUploadJobs(pid);
      if (ticket !== sequence) return;
      const previous = new Map(jobs.map((j) => [j.id, j.status]));
      const changed = next.filter((j) => previous.has(j.id) && previous.get(j.id) !== j.status);
      recheckModels ||= next.some((j) => j.status === "succeeded" && previous.get(j.id) !== "succeeded" && !readyIds.has(j.model_id));
      jobs = next; loadedJobs = true;
      render();
      sync.textContent = changed.length
        ? changed.map((j) => `${j.name}：${label[j.status] || "状态待确认"}`).join("；")
        : "";
      if (recheckModels) {
        if (!await reloadModels()) throw new Error("ready list not available");
        if (ticket !== sequence) return;
        recheckModels = false;
      }
      retryDelay = 3000;
      // The next upload may start on another browser or its receipt event may
      // be missed. Continue discovery while visible, not at the active rate.
      schedule(jobs.some(active) ? 3000 : 30000);
    } catch (ex) {
      if (ticket !== sequence) return;
      if (ex.status === 401 || ex.status === 403) {
        setAccess(false, [], []);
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
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) clearTimeout(timer);
    else void refresh();
  });
  window.addEventListener("pagehide", () => { pageActive = false; ++sequence; clearTimeout(timer); });
  window.addEventListener("pageshow", () => { pageActive = true; });
  return { setAccess, refresh };
};
