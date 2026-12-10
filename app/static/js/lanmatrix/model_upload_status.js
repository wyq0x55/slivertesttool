/* UI hints only. The upload document owns its File objects and request; the
 * server owns actual job state. Never persist filenames, inputs or responses. */
(() => {
  "use strict";
  const el = (id) => document.getElementById(id);
  const box = el("lm-upload-indicator");
  if (!box || !/^[0-9a-f]{32}$/.test(box.dataset.scope)) return;
  const ns = "lm:upload:v1:" + box.dataset.scope + ":";
  const rows = new Map(), records = new Map(), owned = new Map();
  const head = el("lm-upload-indicator-text"), list = el("lm-upload-indicator-list");
  const live = el("lm-upload-indicator-live"), clear = el("lm-upload-clear");
  const active = (r) => r.state === "sending" || r.state === "awaiting_receipt";
  const life = (r) => active(r) ? 24 * 3600000 : 30 * 60000;
  const phases = {
    sending: "上传中", awaiting_receipt: "等待服务器确认", accepted: "已接收",
    failed: "上传失败", interrupted: "传输中断", unconfirmed: "未收到回执",
  };
  const positive = (n) => Number.isSafeInteger(n) && n > 0;
  const bytes = (n) => Number.isSafeInteger(n) && n >= 0 ? n : 0;
  const keyOf = (r) => ns + r.projectId + ":" + r.id;
  let channel, timer;
  // Shape whitelist at both ends. A message can neither start an upload nor
  // choose a URL, add HTML, or change a server-side job.
  function clean(r) {
    if (!r || typeof r.id !== "string" || !/^[\w-]{1,80}$/.test(r.id) ||
        !positive(r.projectId) || !Object.hasOwn(phases, r.state) ||
        !positive(r.updatedAt) || r.updatedAt > Date.now() + 60000 ||
        (r.state === "accepted" && !positive(r.jobId))) return null;
    return { id: r.id, projectId: r.projectId, state: r.state, updatedAt: r.updatedAt,
      loaded: bytes(r.loaded), total: bytes(r.total), jobId: positive(r.jobId) ? r.jobId : null };
  }
  function label(r) {
    if (active(r) && Date.now() - r.updatedAt > 150000) return "进度待核对";
    if (r.state === "sending" && r.total) {
      return "上传中 " + Math.min(99, Math.floor(r.loaded / r.total * 100)) + "%";
    }
    return phases[r.state];
  }
  function describe(r) {
    if (active(r) && Date.now() - r.updatedAt > 150000)
      return "暂时没有进度更新。请检查上传窗口，再到模型管理核对记录。";
    switch (r.state) {
      case "sending": return "可切换主页面。请保留独立上传窗口。";
      case "awaiting_receipt": return "文件已传出，但平台尚未确认接收。请勿关闭上传窗口。";
      case "accepted": return "任务 #" + r.jobId + " 已接收，可关闭上传窗口。生成结果请见模型管理。";
      case "failed": return "未能完成上传。请在上传窗口或模型管理查看原因。";
      case "interrupted": return "上传窗口已离开。请核对记录；如未接收，需重新选择文件上传。";
      default: return "请先到模型管理核对是否已有任务，避免重复上传。";
    }
  }
  // Managers can display the SAME session-scoped hints on the project board
  // before the server has received a job. Hand out a projection, not the
  // mutable record store or any locally selected file details.
  function forProject(projectId) {
    return [...records.values()].filter((r) => r.projectId === projectId).map((r) => ({
      id: r.id, jobId: r.jobId, state: r.state, label: label(r), description: describe(r),
    }));
  }
  function render() {
    window.dispatchEvent(new CustomEvent("lm-model-upload-change"));
    for (const [key, row] of rows) if (!records.has(key)) { row.item.remove(); rows.delete(key); }
    const all = [...records.values()];
    const first = all.find(active) || all[all.length - 1];
    box.hidden = !first;
    if (!first) { box.open = false; return; }
    head.textContent = all.length > 1 ? "上传动态 · " + all.length : label(first);
    clear.hidden = !all.some((r) => !active(r));
    for (const r of all) {
      const key = keyOf(r);
      let row = rows.get(key);
      if (!row) {
        const item = document.createElement("div"); item.className = "lm-upload-entry";
        const title = document.createElement("strong"), info = document.createElement("span");
        const meter = document.createElement("progress"), link = document.createElement("a");
        meter.max = 100; meter.setAttribute("aria-label", "项目 #" + r.projectId + " 的传输进度");
        link.href = "/lanmatrix/projects/" + r.projectId + "/models#lm-model-activity";
        link.textContent = "查看项目 #" + r.projectId + " 的模型管理";
        item.append(title, meter, info, link); list.append(item);
        row = { item, title, meter, info }; rows.set(key, row);
      }
      row.title.textContent = "项目 #" + r.projectId + " · " + label(r);
      row.info.textContent = describe(r);
      row.meter.hidden = r.state !== "sending";
      if (r.total) row.meter.value = Math.min(100, 100 * r.loaded / r.total);
      else row.meter.removeAttribute("value");
    }
  }
  function receive(raw, announce) {
    const r = clean(raw);
    if (!r || Date.now() - r.updatedAt >= life(r)) return;
    const key = keyOf(r), prior = records.get(key);
    if (prior && (r.updatedAt <= prior.updatedAt || !active(prior))) return;
    records.set(key, r);
    if (announce && r.state !== prior?.state) {
      live.textContent = "项目 #" + r.projectId + "：" + phases[r.state];
      if (r.state === "accepted")
        window.dispatchEvent(new CustomEvent("lm-model-upload-accepted", {detail: {projectId: r.projectId}}));
    }
    render(); tickLater();
  }
  function publish(raw) {
    const projectId = Number(window.LM?.projectId);
    if (!raw || Number(raw.projectId) !== projectId || !positive(projectId)) return;
    const r = clean({...raw, projectId, updatedAt: Date.now()});
    if (!r) return;
    const key = keyOf(r), prior = records.get(key);
    if (prior && (!active(prior) || (prior.state === r.state && r.updatedAt - prior.updatedAt < 250))) return;
    if (prior) r.updatedAt = Math.max(r.updatedAt, prior.updatedAt + 1);
    if (active(r)) owned.set(key, r); else owned.delete(key);
    receive(r, true);
    try { localStorage.setItem(key, JSON.stringify(r)); } catch (_) { /* use live channel */ }
    channel?.postMessage(r);
  }
  function forget(key) {
    records.delete(key);
    try { localStorage.removeItem(key); } catch (_) { /* memory only */ }
  }
  function tickLater() {
    if (timer || !records.size) return;
    timer = setTimeout(() => {
      timer = null;
      for (const [key, r] of records) if (Date.now() - r.updatedAt >= life(r)) forget(key);
      for (const r of owned.values()) if (Date.now() - r.updatedAt >= 15000) publish(r);
      render(); tickLater();
    }, 20000);
  }
  function decode(key, raw) {
    try {
      const r = clean(JSON.parse(raw));
      return r && keyOf(r) === key ? r : null;
    } catch (_) { return null; }
  }
  function restore() {
    try {
      for (const key of Object.keys(localStorage)) {
        if (!key.startsWith("lm:upload:v1:")) continue;
        // Discard expired hints, even when that login has ended. Never render a
        // different session's values. Read again on pageshow after bfcache.
        const raw = localStorage.getItem(key);
        let obj;
        try { obj = JSON.parse(raw); } catch (_) { /* discarded below */ }
        if (!obj || !positive(obj.updatedAt) || Date.now() - obj.updatedAt >= life(obj)) {
          localStorage.removeItem(key); continue;
        }
        if (key.startsWith(ns)) receive(decode(key, raw), false);
      }
    } catch (_) { /* storage unavailable; current owner replays over channel */ }
    channel?.postMessage("sync");
  }
  try {
    channel = new BroadcastChannel(ns);
    channel.onmessage = ({data}) => {
      if (data === "sync") { for (const r of owned.values()) channel.postMessage(r); }
      else receive(data, true);
    };
  } catch (_) { /* storage events are enough */ }
  window.addEventListener("storage", (e) => {
    if (!e.key?.startsWith(ns)) return;
    if (e.newValue === null) { records.delete(e.key); render(); }
    else receive(decode(e.key, e.newValue), true);
  });
  clear.addEventListener("click", () => {
    for (const [key, r] of records) if (!active(r)) forget(key);
    render();
  });
  box.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && box.open) { box.open = false; box.querySelector("summary").focus(); }
  });
  document.addEventListener("click", (e) => { if (box.open && !box.contains(e.target)) box.open = false; });
  window.addEventListener("pageshow", restore);
  window.LMModelUploadStatus = {publish, forProject};
  restore();
})();
