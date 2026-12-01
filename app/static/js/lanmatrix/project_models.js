/* Per-project model management (card layout, mirrors member management):
 * list the project's .sil models as cards, register a server-side .sil path,
 * or upload dll + sbs + pdb. An uploaded .sil is retargeted at those files and
 * its modules, properties and SBS variables become the runnable configuration.
 * The "添加模型" button + add panel appear only to users with model.manage. */
(function () {
  "use strict";
  const page = document.querySelector(".lm-models");
  if (!page) return;
  const pid = Number(page.dataset.projectId);
  const rowsEl = document.getElementById("lm-model-rows");
  const addBox = document.getElementById("lm-model-add");
  const toggleBtn = document.getElementById("lm-model-toggle");
  const $ = (id) => document.getElementById(id);
  let canManage = false;
  let uploadFailures = [];

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  }
  function toast(msg, ok) {
    const t = document.getElementById("lm-toast");
    if (!t) return;
    t.textContent = msg;
    t.className = "lm-toast " + (ok ? "lm-ok" : "lm-err");
    t.hidden = false;
    setTimeout(() => { t.hidden = true; }, 3000);
  }
  function showError(msg, focus = true) {
    const e = $("lm-model-error");
    if (!e) return;
    e.textContent = msg || "";
    if (msg && focus) e.focus();
  }

  const KIND_LABEL = { path: "服务器路径", bundle: "dll + sbs" };
  const UPLOAD_STAGE = {
    bundle_validate: "校验上传信息",
    bundle_store: "保存上传文件",
    bundle_dependencies: "检查模型依赖",
    bundle_bind: "解析上传的 .sil",
    bundle_generate: "生成 .sil",
    silver_launch: "启动 Silver",
    silver_add_module: "在 Silver 中加载 DLL 和 SBS",
    silver_configure: "设置 Silver 模型属性",
    silver_save: "保存 .sil",
  };
  const CUBE = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 16V8a2 2 0 0 0-1-1.7l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.7l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/><path d="M3.3 7 12 12l8.7-5M12 22V12"/></svg>';

  const CHECK = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6 9 17l-5-5"/></svg>';

  function renderUploadFailures() {
    $("lm-model-failures").hidden = !uploadFailures.length;
    $("lm-model-failure-rows").innerHTML = uploadFailures.map((failure) => {
      const date = new Date(failure.created_at).toLocaleString();
      const stage = UPLOAD_STAGE[failure.stage] || "处理上传";
      const log = failure.console
        ? `<p>Silver 控制台日志（末尾）</p><pre class="mpath" tabindex="0">${esc(failure.console)}</pre>`
        : "";
      const technical = failure.detail || log
        ? `<details><summary>查看技术详情</summary>
             <div class="mnote">${esc(failure.detail)}</div>${log}
           </details>`
        : "";
      return `<article class="mcard" id="lm-model-failure-${Number(failure.id)}" tabindex="-1">
        <div class="top">
          <div class="who"><b>${esc(failure.name)}</b>${failure.version ? ` <span class="tag tag-ver">${esc(failure.version)}</span>` : ""}</div>
          <span class="tag tag-bad">上传失败</span>
        </div>
        <div class="mnote">${esc(stage)} · ${esc(date)}</div>
        <div class="mnote"><strong>${esc(failure.message)}</strong></div>
        ${failure.hint ? `<div class="mnote">${esc(failure.hint)}</div>` : ""}
        <div class="mnote">${esc(failure.files.join("、"))}</div>
        ${technical}
      </article>`;
    }).join("");
  }

  function modelCard(m) {
    const uploaded = m.test_config && m.test_config.source === "uploaded-sil";
    const kind = esc(uploaded ? "上传配置" : (KIND_LABEL[m.kind] || m.kind || ""));
    const status = m.exists === false
      ? '<span class="tag tag-bad">服务器缺失</span>'
      : '<span class="tag tag-ok">正常</span>';
    const cur = !!m.is_current;
    const curBadge = cur ? `<span class="tag tag-cur">${CHECK}当前模型</span>` : "";
    // An unversioned model is called out rather than left blank: its results
    // land in the dashboard's "(未标注)" bucket, which is easy to miss until the
    // per-version comparison looks wrong.
    const verBadge = m.version
      ? `<span class="tag tag-ver" title="模型版本">${esc(m.version)}</span>`
      : '<span class="tag tag-nover" title="未标注版本，结果会归入“(未标注)”">未标版本</span>';
    const note = m.version_note
      ? `<div class="mnote" title="版本说明">${esc(m.version_note)}</div>` : "";
    const cfg = m.test_config;
    let configNote = "";
    if (cfg && cfg.source === "uploaded-sil") {
      const modules = Array.isArray(cfg.modules) ? cfg.modules.length : 0;
      const vars = Array.isArray(cfg.sbs_variables) ? cfg.sbs_variables : [];
      const shown = vars.slice(0, 8).map(esc).join("、");
      const more = vars.length > 8 ? " 等" : "";
      const step = cfg.properties && cfg.properties.macroStep
        ? "，macroStep " + esc(cfg.properties.macroStep) : "";
      const varText = vars.length ? "，变量 " + shown + more : "";
      configNote = `<div class="mnote">可测试配置：${modules} 个模块${step}${varText}</div>`;
    }
    let actions = "";
    if (canManage && !cur) {
      actions += `<button class="btn btn-sm btn-primary lm-model-cur" data-model-id="${m.id}" data-name="${esc(m.name)}">设为当前</button>`;
    }
    if (canManage) {
      actions += `<button class="btn btn-sm lm-model-ver" data-model-id="${m.id}">${
        m.version ? "改版本" : "设版本"}</button>`;
      if (m.kind === "bundle") {
        actions += `<button class="btn btn-sm lm-model-sbs" data-model-id="${m.id}" data-name="${esc(m.name)}">编辑 SBS</button>`;
      }
      actions += `<button class="btn btn-sm btn-danger lm-model-del" data-model-id="${m.id}" data-name="${esc(m.name)}">删除</button>`;
    }
    // Managers can click anywhere on a (non-current) card to make it current.
    // The card itself stays a plain div: a role="button" wrapping the real
    // action buttons would be an invalid nested interactive. Instead one
    // stretched, invisible native button covers the card (see .mcard-select),
    // and the action row sits above it so each button keeps its own intent.
    const selectable = canManage && !cur;
    const selectBtn = selectable
      ? `<button type="button" class="mcard-select" data-model-id="${m.id}" data-name="${esc(m.name)}">设为当前模型：${esc(m.name)}</button>`
      : "";
    return `
      <div class="mcard${cur ? " current" : ""}${selectable ? " selectable" : ""}" data-model-id="${m.id}" data-name="${esc(m.name)}">
        ${selectBtn}
        <div class="top">
          <span class="mico">${CUBE}</span>
          <div class="who"><b title="${esc(m.name)}">${esc(m.name)}</b>${verBadge}</div>
          <span class="mbadges">${curBadge}${status}</span>
        </div>
        <div class="mpath">${esc(m.path || "—")}</div>
        ${note}
        ${configNote}
        <div class="foot">
          <span class="tag tag-kind">${kind}</span>
          <span class="mact">${actions}</span>
        </div>
      </div>`;
  }

  function render(models) {
    if (!models.length) {
      rowsEl.innerHTML = '<div class="state" style="grid-column:1/-1">' +
        `<div class="glyph">${CUBE}</div><h3>尚无模型</h3>` +
        '<p>上传 .sil、dll、pdb 与 sbs，或登记服务器上的 .sil 路径。</p></div>';
      return;
    }
    rowsEl.innerHTML = models.map(modelCard).join("");
    rowsEl.querySelectorAll(".lm-model-del").forEach((b) =>
      b.addEventListener("click", (e) => { e.stopPropagation(); removeModel(b.dataset.modelId, b.dataset.name); }));
    rowsEl.querySelectorAll(".lm-model-sbs").forEach((b) =>
      b.addEventListener("click", (e) => {
        e.stopPropagation();
        if (window.LMSbsModal) { window.LMSbsModal.open(pid, b.dataset.modelId, b.dataset.name); }
      }));
    rowsEl.querySelectorAll(".lm-model-ver").forEach((b) =>
      b.addEventListener("click", (e) => {
        e.stopPropagation();
        openVersion(models.find((m) => m.id === Number(b.dataset.modelId)), b);
      }));
    rowsEl.querySelectorAll(".lm-model-cur").forEach((b) =>
      b.addEventListener("click", (e) => { e.stopPropagation(); setCurrent(b.dataset.modelId, b.dataset.name); }));
    // The stretched select button carries "make current" for managers. It is a
    // native button, so Enter and Space work without extra wiring.
    rowsEl.querySelectorAll(".mcard-select").forEach((b) =>
      b.addEventListener("click", () => setCurrent(b.dataset.modelId, b.dataset.name)));
  }

  async function setCurrent(modelId, name) {
    try {
      const data = await LMApi.setCurrentProjectModel(pid, modelId);
      render(data.models || []);
      toast(`已将「${name}」设为当前模型`, true);
    } catch (ex) {
      toast(ex.message, false);
    }
  }

  async function load() {
    try {
      const data = await LMApi.listProjectModels(pid, { include_upload_failures: "1" });
      canManage = !!data.can_manage;
      if (toggleBtn) { toggleBtn.hidden = !canManage; }
      if (!canManage && addBox) { addBox.hidden = true; }
      uploadFailures = data.upload_failures || [];
      renderUploadFailures();
      render(data.models || []);
    } catch (ex) {
      rowsEl.innerHTML = '<div class="state err" style="grid-column:1/-1">' +
        `<h3>加载失败</h3><p>${esc(ex.message)}</p></div>`;
    }
  }

  async function addPath() {
    showError("");
    const name = $("lm-model-name").value.trim();
    const path = $("lm-model-path").value.trim();
    const verEl = $("lm-model-version");
    const version = verEl ? verEl.value.trim() : "";
    try {
      const data = await LMApi.addProjectModel(pid, name, path, version);
      $("lm-model-name").value = ""; $("lm-model-path").value = "";
      if (verEl) { verEl.value = ""; }
      render(data.models || []);
      toast("已添加模型", true);
    } catch (ex) {
      showError(ex.message);
    }
  }

  async function addBundle() {
    showError("");
    const name = $("lm-bundle-name").value.trim();
    const dll = $("lm-bundle-dll").files[0];
    const sbs = $("lm-bundle-sbs").files[0];
    const pdb = $("lm-bundle-pdb").files[0];
    const silInput = $("lm-bundle-sil");
    const sil = silInput && silInput.files ? silInput.files[0] : null;
    if (!dll || !sbs || !pdb) { showError("请同时选择 dll、sbs 与 pdb 文件"); return; }
    const bVerEl = $("lm-bundle-version");
    const fd = new FormData();
    if (name) { fd.append("name", name); }
    if (bVerEl && bVerEl.value.trim()) { fd.append("version", bVerEl.value.trim()); }
    fd.append("dll", dll, dll.name);
    fd.append("sbs", sbs, sbs.name);
    fd.append("pdb", pdb, pdb.name);
    if (sil) { fd.append("sil", sil, sil.name); }
    for (const file of $("lm-bundle-extra").files) {
      fd.append("extra", file, file.name);
    }
    const btn = $("lm-bundle-add");
    btn.disabled = true;
    const originalLabel = btn.textContent;
    btn.textContent = "上传并处理模型中…";
    try {
      const data = await LMApi.uploadProjectModel(pid, fd);
      $("lm-bundle-name").value = "";
      $("lm-bundle-dll").value = ""; $("lm-bundle-sbs").value = ""; $("lm-bundle-pdb").value = "";
      if (silInput) { silInput.value = ""; }
      $("lm-bundle-extra").value = "";
      if (bVerEl) { bVerEl.value = ""; }
      render(data.models || []);
      toast(sil ? "已按 .sil 形成可测试配置" : "已上传并生成 .sil", true);
    } catch (ex) {
      const failure = ex.details && ex.details.upload_failure;
      if (failure) {
        uploadFailures = [failure, ...uploadFailures.filter((entry) => entry.id !== failure.id)].slice(0, 20);
        renderUploadFailures();
        showError("模型上传失败，详情已保存。", false);
        $(`lm-model-failure-${failure.id}`)?.focus();
      } else {
        showError(ex instanceof LMApi.ApiError
          ? ex.message
          : "未收到服务器的上传结果，请确认网络连接并刷新模型管理页面。");
      }
    } finally {
      btn.textContent = originalLabel;
      btn.disabled = false;
    }
  }

  async function removeModel(modelId, name) {
    if (!(await LMUI.confirm({
      level: "danger",
      title: `删除模型「${name}」`,
      body: "该模型文件将从项目中移除，引用它的任务将无法运行。",
      confirmText: "删除",
    }))) { return; }
    try {
      const data = await LMApi.removeProjectModel(pid, modelId);
      render(data.models || []);
      toast("已删除", true);
    } catch (ex) {
      toast(ex.message, false);
    }
  }


  /* ----------------------------------------------------------------------- *
   * Version relabelling modal.
   *
   * The label is validated server-side against LM_MODEL_VERSION_PATTERN, so the
   * error is surfaced inline in the dialog and the dialog STAYS OPEN — the user
   * would otherwise lose the release note they just typed to a rejected token.
   * ----------------------------------------------------------------------- */
  const verModal = $("lm-ver-modal");
  let verTarget = null;
  let verTargetName = "";
  let verTrigger = null;

  function verError(msg) {
    const box = $("lm-ver-err");
    if (!box) { return; }
    box.textContent = msg || "";
  }

  function closeVersion() {
    const id = verTarget;
    verTarget = null;
    verTargetName = "";
    if (verModal && verModal.open) { verModal.close(); }
    verError("");
    // Browsers do not focus a clicked button on every platform (Safari does
    // not), so the UA's own restore can land on the control used before the
    // dialog was opened. Restore the trigger explicitly; when a save has
    // already replaced it, render() rebuilds the same button from the data.
    const target = verTrigger && verTrigger.isConnected
      ? verTrigger
      : rowsEl.querySelector(`.lm-model-ver[data-model-id="${id}"]`);
    verTrigger = null;
    if (target) { target.focus(); }
  }

  function openVersion(model, trigger) {
    if (!model || !verModal) { return; }
    verTarget = model.id;
    verTargetName = model.name;
    verTrigger = trigger || null;
    $("lm-ver-title").textContent = ` — ${model.name}`;
    $("lm-ver-input").value = model.version || "";
    $("lm-ver-note").value = model.version_note || "";
    verError("");
    if (!verModal.open) { verModal.showModal(); }
    const input = $("lm-ver-input");
    input.focus();
    input.select();
  }

  async function saveVersion() {
    if (!verTarget) { return; }
    const btn = $("lm-ver-save");
    const version = $("lm-ver-input").value.trim();
    const note = $("lm-ver-note").value.trim();
    verError("");
    btn.disabled = true;
    try {
      const data = await LMApi.updateProjectModelVersion(pid, verTarget, version, note);
      const name = verTargetName;
      const id = verTarget;
      closeVersion();
      render(data.models || []);
      // closeVersion() restored focus to the old trigger, which render() has
      // just replaced; move it to the equivalent new button.
      const restored = rowsEl.querySelector(`.lm-model-ver[data-model-id="${id}"]`);
      if (restored) { restored.focus(); }
      toast(version ? `「${name}」版本已设为 ${version}` : `已清除「${name}」的版本号`, true);
    } catch (ex) {
      verError(ex.message);
    } finally {
      btn.disabled = false;
    }
  }

  if (verModal) {
    verModal.querySelectorAll("[data-ver-close]").forEach((el) =>
      el.addEventListener("click", closeVersion));
    $("lm-ver-save").addEventListener("click", saveVersion);
    // Enter commits from the single-line label field; the note is multi-line so
    // it keeps Enter for newlines.
    $("lm-ver-input").addEventListener("keydown", (e) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === "Enter") { e.preventDefault(); saveVersion(); }
    });
    // Native <dialog>: Esc fires "cancel", and a press on the backdrop targets
    // the dialog element itself (the panel covers the rest). Both dismiss it.
    verModal.addEventListener("cancel", (e) => { e.preventDefault(); closeVersion(); });
    // Dismiss only when the same pointer goes down AND up on the backdrop. A
    // press that starts inside the panel and ends outside (or the reverse)
    // still dispatches a click on the full-viewport dialog, which must not
    // count as a backdrop click.
    let backdropPress = false;
    verModal.addEventListener("pointerdown", (e) => { backdropPress = e.target === verModal; });
    verModal.addEventListener("pointercancel", () => { backdropPress = false; });
    verModal.addEventListener("pointerup", (e) => {
      if (backdropPress && e.target === verModal) { closeVersion(); }
      backdropPress = false;
    });
  }

  const addBtn = $("lm-model-add-btn");
  if (addBtn) { addBtn.addEventListener("click", addPath); }
  const bundleBtn = $("lm-bundle-add");
  if (bundleBtn) { bundleBtn.addEventListener("click", addBundle); }
  if (toggleBtn) {
    toggleBtn.addEventListener("click", () => {
      addBox.hidden = !addBox.hidden;
      if (!addBox.hidden) { const n = $("lm-model-name"); if (n) n.focus(); }
    });
  }

  window.addEventListener("pageshow", (event) => {
    if (event.persisted) load();
  });
  load();
})();
