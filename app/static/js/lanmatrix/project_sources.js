/* Per-project source code and test-environment management UI. */
(function () {
  "use strict";
  const page = document.querySelector(".lm-sources");
  if (!page) return;
  const pid = Number(page.dataset.projectId);
  const $ = (id) => document.getElementById(id);

  const KIND_INFO = {
    product_src: { label: "产品源代码", code: "product_src", desc: "只读被测算法/ECU源码基线" },
    test_env: { label: "测试环境", code: "test_env", desc: "可修改适配层、overwrite 与 SBS 接口" },
    specifications: { label: "设计规格书", code: "specifications", desc: "只读需求规格、IO 表与判定真值依据" },
    workspace: { label: "完整工作区", code: "workspace", desc: "包含完整目录结构的整合工作区" },
  };
  const KINDS = ["product_src", "test_env", "specifications", "workspace"];

  let sources = [];
  let activeByKind = {};
  let canUpload = page.dataset.canUpload === "1";
  let canDelete = page.dataset.canDelete === "1";
  let projectEditable = page.dataset.editable === "1";
  let activeKindFilter = "";

  let browseState = {
    source: null,
    dir: "",
    parent: null,
    filePath: "",
    startLine: 1,
    totalLines: 0,
    endLine: 0,
    highlightLine: null,
  };
  let editTargetId = null;

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"]/g, (ch) => (
      { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[ch]
    ));
  }

  function formatBytes(bytes) {
    const num = Number(bytes) || 0;
    if (num < 1024) return `${num} B`;
    if (num < 1024 * 1024) return `${(num / 1024).toFixed(1)} KiB`;
    if (num < 1024 * 1024 * 1024) return `${(num / 1048576).toFixed(1)} MiB`;
    return `${(num / 1073741824).toFixed(2)} GiB`;
  }

  function toast(msg, ok) {
    const el = $("lm-toast");
    if (!el) return;
    el.textContent = msg;
    el.className = "lm-toast " + (ok ? "lm-ok" : "lm-err");
    el.hidden = false;
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => { el.hidden = true; }, 3200);
  }

  function setStatus(msg) {
    const el = $("lm-src-status");
    if (el) el.textContent = msg || "";
  }

  function showLoadError(msg) {
    const box = $("lm-src-error");
    if (!box) return;
    box.textContent = msg || "";
    box.hidden = !msg;
  }

  function highlightSummary(manifest) {
    const h = (manifest && manifest.highlights) || {};
    const parts = [];
    if (h.c_files) parts.push(`${h.c_files} C/C++`);
    if (h.header_files) parts.push(`${h.header_files} 头文件`);
    if (Array.isArray(h.sbs_files) && h.sbs_files.length) parts.push(`${h.sbs_files.length} SBS`);
    if (Array.isArray(h.build_scripts) && h.build_scripts.length) parts.push(`${h.build_scripts.length} 构建脚本`);
    if (Array.isArray(h.spec_files) && h.spec_files.length) parts.push(`${h.spec_files.length} 规格文档`);
    return parts.join(" · ");
  }

  function renderCards() {
    const container = $("lm-src-cards");
    if (!container) return;
    container.innerHTML = KINDS.map((kind) => {
      const meta = KIND_INFO[kind];
      const active = activeByKind[kind];
      const boundary = (kind === "test_env" || kind === "workspace")
        ? '<span class="tag lm-src-rw">可编辑</span>'
        : '<span class="tag lm-src-ro">只读基准</span>';
      if (!active) {
        const uploadAction = (canUpload && projectEditable)
          ? `<button type="button" class="btn btn-sm lm-src-quick-upload" data-kind="${kind}">上传此类别</button>`
          : "";
        return `
          <article class="lm-src-card" data-kind="${kind}">
            <div class="lm-src-card-head">
              <h3>${esc(meta.label)}</h3>
              ${boundary}
            </div>
            <div class="lm-src-card-meta"><span class="tag">${esc(meta.code)}</span></div>
            <div class="lm-src-card-body">
              <div class="muted">${esc(meta.desc)}</div>
              <div class="muted">尚未上传生效版本</div>
            </div>
            ${uploadAction ? `<footer class="lm-src-card-foot">${uploadAction}</footer>` : ""}
          </article>`;
      }
      const hl = highlightSummary(active.manifest);
      const shortSha = (active.archive_sha256 || "").slice(0, 12);
      const dlUrl = LMApi.projectSourceDownloadUrl(pid, active.id);
      return `
        <article class="lm-src-card" data-kind="${kind}">
          <div class="lm-src-card-head">
            <h3>${esc(meta.label)}</h3>
            <span class="tag lm-src-active">r${active.revision} 生效</span>
          </div>
          <div class="lm-src-card-meta">
            ${boundary}
            ${active.version ? `<span class="tag tag-ver">${esc(active.version)}</span>` : ""}
          </div>
          <div class="lm-src-card-body">
            <div><strong>${esc(active.name)}</strong></div>
            <div>${active.file_count} 文件 · ${formatBytes(active.total_bytes)}</div>
            ${hl ? `<div>${esc(hl)}</div>` : ""}
            <div class="muted">SHA-256: <code>${esc(shortSha)}</code></div>
          </div>
          <footer class="lm-src-card-foot">
            <button type="button" class="btn btn-sm lm-src-browse-btn" data-source-id="${active.id}">浏览</button>
            <a class="btn btn-sm" href="${esc(dlUrl)}">下载</a>
            ${(canUpload && projectEditable) ? `<button type="button" class="btn btn-sm lm-src-quick-upload" data-kind="${kind}">更新</button>` : ""}
          </footer>
        </article>`;
    }).join("");

    container.querySelectorAll(".lm-src-quick-upload").forEach((btn) => {
      btn.addEventListener("click", () => openUploadForKind(btn.dataset.kind));
    });
    container.querySelectorAll(".lm-src-browse-btn").forEach((btn) => {
      btn.addEventListener("click", () => openBrowser(Number(btn.dataset.sourceId)));
    });
  }

  function renderTable() {
    const tbody = $("lm-src-rows");
    if (!tbody) return;
    const filtered = activeKindFilter
      ? sources.filter((item) => item.kind === activeKindFilter)
      : sources;
    if (!filtered.length) {
      tbody.innerHTML = '<tr><td colspan="7"><span class="muted">当前条件下暂无上传记录</span></td></tr>';
      return;
    }
    tbody.innerHTML = filtered.map((item) => {
      const meta = KIND_INFO[item.kind] || { label: item.kind };
      const boundary = item.editable
        ? '<span class="tag lm-src-rw">可编辑</span>'
        : '<span class="tag lm-src-ro">只读</span>';
      const activeBadge = item.is_active ? ' <span class="tag lm-src-active">生效中</span>' : "";
      const hl = highlightSummary(item.manifest);
      const dlUrl = LMApi.projectSourceDownloadUrl(pid, item.id);
      const actions = [
        `<button type="button" class="btn btn-sm lm-src-row-browse" data-source-id="${item.id}">浏览</button>`,
        `<a class="btn btn-sm" href="${esc(dlUrl)}">下载</a>`,
      ];
      if (canUpload && projectEditable && !item.is_active) {
        actions.push(`<button type="button" class="btn btn-sm btn-primary lm-src-row-activate" data-source-id="${item.id}">设为生效</button>`);
      }
      if (canUpload && projectEditable) {
        actions.push(`<button type="button" class="btn btn-sm lm-src-row-edit" data-source-id="${item.id}">编辑</button>`);
      }
      if (canDelete && projectEditable) {
        actions.push(`<button type="button" class="btn btn-sm btn-danger lm-src-row-delete" data-source-id="${item.id}">删除</button>`);
      }
      return `
        <tr data-source-id="${item.id}">
          <td>${esc(meta.label)}</td>
          <td>
            <div><strong>${esc(item.name)}</strong>${item.version ? ` <span class="tag">${esc(item.version)}</span>` : ""}</div>
            ${item.note ? `<div class="muted">${esc(item.note)}</div>` : ""}
            ${hl ? `<div class="muted">${esc(hl)}</div>` : ""}
          </td>
          <td>r${item.revision}${activeBadge}</td>
          <td>${boundary}</td>
          <td>${item.file_count} 文件<div class="muted">${formatBytes(item.total_bytes)}</div></td>
          <td>${esc(item.created_by_name || "—")}<div class="muted">${esc(item.created_at || "")}</div></td>
          <td class="col-actions"><div class="row wrap">${actions.join("")}</div></td>
        </tr>`;
    }).join("");

    tbody.querySelectorAll(".lm-src-row-browse").forEach((btn) => {
      btn.addEventListener("click", () => openBrowser(Number(btn.dataset.sourceId)));
    });
    tbody.querySelectorAll(".lm-src-row-activate").forEach((btn) => {
      btn.addEventListener("click", () => activateSource(Number(btn.dataset.sourceId)));
    });
    tbody.querySelectorAll(".lm-src-row-edit").forEach((btn) => {
      btn.addEventListener("click", () => openEditModal(Number(btn.dataset.sourceId)));
    });
    tbody.querySelectorAll(".lm-src-row-delete").forEach((btn) => {
      btn.addEventListener("click", () => deleteSource(Number(btn.dataset.sourceId)));
    });
  }

  function syncPermissions() {
    const toggle = $("lm-src-upload-toggle");
    const panel = $("lm-src-upload-panel");
    const allowed = canUpload && projectEditable;
    if (toggle) toggle.hidden = !allowed;
    if (!allowed && panel) panel.hidden = true;
  }

  async function loadSources() {
    showLoadError("");
    setStatus("加载中…");
    try {
      const data = await LMApi.listProjectSources(pid);
      sources = Array.isArray(data.sources) ? data.sources : [];
      activeByKind = data.active_by_kind || {};
      if (typeof data.can_upload === "boolean") canUpload = data.can_upload;
      if (typeof data.can_delete === "boolean") canDelete = data.can_delete;
      if (typeof data.project_editable === "boolean") projectEditable = data.project_editable;
      syncPermissions();
      renderCards();
      renderTable();
      setStatus(`共 ${sources.length} 个版本`);
    } catch (ex) {
      showLoadError(ex.message || "无法加载项目源码列表");
      setStatus("");
    }
  }

  function setUploadMode(mode) {
    const archiveWrap = $("lm-src-archive-wrap");
    const folderWrap = $("lm-src-folder-wrap");
    const isFolder = mode === "folder";
    if (archiveWrap) archiveWrap.hidden = isFolder;
    if (folderWrap) folderWrap.hidden = !isFolder;
  }

  function openUploadForKind(kind) {
    const panel = $("lm-src-upload-panel");
    const toggle = $("lm-src-upload-toggle");
    const kindSel = $("lm-src-kind");
    if (kindSel && kind) kindSel.value = kind;
    if (panel) panel.hidden = false;
    if (toggle) toggle.setAttribute("aria-expanded", "true");
    $("lm-src-upload-err").textContent = "";
    if (panel && typeof panel.scrollIntoView === "function") {
      panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }

  function filteredFolderFiles(fileList) {
    const kept = [];
    let skippedGit = 0;
    for (const file of Array.from(fileList || [])) {
      const rel = file.webkitRelativePath || file.name;
      const parts = String(rel).replace(/\\/g, "/").split("/");
      if (parts.includes(".git")) {
        skippedGit += 1;
        continue;
      }
      kept.push({ file, rel });
    }
    return { kept, skippedGit };
  }

  function updateFolderSummary() {
    const input = $("lm-src-folder");
    const info = $("lm-src-folder-info");
    if (!input || !info) return;
    const { kept, skippedGit } = filteredFolderFiles(input.files);
    if (!kept.length && !skippedGit) {
      info.textContent = "未选择文件夹";
      return;
    }
    const total = kept.reduce((acc, item) => acc + (Number(item.file.size) || 0), 0);
    const gitNote = skippedGit ? `（已自动忽略 ${skippedGit} 个 .git 文件）` : "";
    info.textContent = `已选 ${kept.length} 个文件，共 ${formatBytes(total)}${gitNote}`;
  }

  async function submitUpload(event) {
    event.preventDefault();
    const errBox = $("lm-src-upload-err");
    errBox.textContent = "";
    const submitBtn = $("lm-src-submit");
    const isFolder = $("lm-src-mode-folder").checked;
    const fd = new FormData();
    fd.append("kind", $("lm-src-kind").value);
    fd.append("name", $("lm-src-name").value.trim());
    fd.append("version", $("lm-src-version").value.trim());
    fd.append("note", $("lm-src-note").value.trim());
    fd.append("activate", $("lm-src-activate").checked ? "1" : "0");

    if (isFolder) {
      const { kept } = filteredFolderFiles($("lm-src-folder").files);
      if (!kept.length) {
        errBox.textContent = "请先选择包含文件的本地文件夹。";
        return;
      }
      const firstRoot = String(kept[0].rel).replace(/\\/g, "/").split("/")[0] || "";
      fd.append("folder_name", firstRoot);
      for (const item of kept) {
        fd.append("files", item.file, item.file.name);
        fd.append("paths", item.rel);
      }
    } else {
      const archiveInput = $("lm-src-archive");
      const file = archiveInput && archiveInput.files && archiveInput.files[0];
      if (!file) {
        errBox.textContent = "请先选择要上传的 .zip 压缩包。";
        return;
      }
      fd.append("archive", file, file.name);
    }

    const progWrap = $("lm-src-progress-wrap");
    const prog = $("lm-src-progress");
    const progText = $("lm-src-progress-text");
    submitBtn.disabled = true;
    progWrap.hidden = false;
    prog.value = 0;
    progText.textContent = "0%";
    try {
      const result = await LMApi.uploadProjectSource(pid, fd, (loaded, total, sent) => {
        if (total > 0) {
          const pct = Math.min(100, Math.floor((loaded * 100) / total));
          prog.value = pct;
          progText.textContent = sent ? "已发送，等待服务器解包建立索引…" : `${pct}%`;
        } else {
          progText.textContent = sent ? "已发送，等待服务器处理…" : formatBytes(loaded);
        }
      });
      $("lm-src-upload-form").reset();
      setUploadMode("zip");
      updateFolderSummary();
      $("lm-src-upload-panel").hidden = true;
      $("lm-src-upload-toggle").setAttribute("aria-expanded", "false");
      toast(`已上传版本 r${result.source.revision}（${result.source.name}）`, true);
      await loadSources();
    } catch (ex) {
      errBox.textContent = ex.message || "上传失败";
    } finally {
      submitBtn.disabled = false;
      progWrap.hidden = true;
    }
  }

  async function activateSource(sourceId) {
    try {
      const data = await LMApi.activateProjectSource(pid, sourceId);
      toast(`已将 r${data.source.revision} 设为当前生效版本`, true);
      await loadSources();
    } catch (ex) {
      toast(ex.message || "切换生效版本失败", false);
    }
  }

  async function deleteSource(sourceId) {
    const row = sources.find((s) => s.id === sourceId);
    const label = row ? `${row.name} (r${row.revision})` : `#${sourceId}`;
    const confirmed = window.LMUI && LMUI.confirm
      ? await LMUI.confirm({
        level: "danger",
        title: `删除源码版本「${label}」`,
        body: "将永久删除该版本的压缩包与服务器解压目录，此操作不可撤销。",
        confirmText: "删除",
      })
      : window.confirm(`删除源码版本「${label}」？`);
    if (!confirmed) return;
    try {
      await LMApi.deleteProjectSource(pid, sourceId);
      if (browseState.source && browseState.source.id === sourceId) {
        closeBrowser();
      }
      toast("已删除版本", true);
      await loadSources();
    } catch (ex) {
      toast(ex.message || "删除失败", false);
    }
  }

  function openEditModal(sourceId) {
    const row = sources.find((s) => s.id === sourceId);
    const modal = $("lm-src-edit-modal");
    if (!row || !modal) return;
    editTargetId = row.id;
    $("lm-src-edit-name").value = row.name || "";
    $("lm-src-edit-ver").value = row.version || "";
    $("lm-src-edit-note").value = row.note || "";
    $("lm-src-edit-err").textContent = "";
    if (!modal.open) modal.showModal();
    $("lm-src-edit-name").focus();
  }

  function closeEditModal() {
    editTargetId = null;
    const modal = $("lm-src-edit-modal");
    if (modal && modal.open) modal.close();
    $("lm-src-edit-err").textContent = "";
  }

  async function saveEditModal() {
    if (!editTargetId) return;
    const errBox = $("lm-src-edit-err");
    const btn = $("lm-src-edit-save");
    errBox.textContent = "";
    btn.disabled = true;
    try {
      await LMApi.updateProjectSource(pid, editTargetId, {
        name: $("lm-src-edit-name").value.trim(),
        version: $("lm-src-edit-ver").value.trim(),
        note: $("lm-src-edit-note").value.trim(),
      });
      closeEditModal();
      toast("版本信息已更新", true);
      await loadSources();
    } catch (ex) {
      errBox.textContent = ex.message || "保存失败";
    } finally {
      btn.disabled = false;
    }
  }

  async function openBrowser(sourceId) {
    const src = sources.find((s) => s.id === sourceId);
    if (!src) return;
    browseState = {
      source: src,
      dir: "",
      parent: null,
      filePath: "",
      startLine: 1,
      totalLines: 0,
      endLine: 0,
      highlightLine: null,
    };
    const meta = KIND_INFO[src.kind] || { label: src.kind };
    $("lm-src-browse-label").textContent = `${meta.label} · ${src.name} (r${src.revision})`;
    $("lm-src-browse-dl").href = LMApi.projectSourceDownloadUrl(pid, src.id);
    $("lm-src-search-hits").hidden = true;
    $("lm-src-search-hits").innerHTML = "";
    $("lm-src-file-meta").textContent = "请选择左侧文件或点击搜索命中行查看内容";
    $("lm-src-file-code").innerHTML = "<code>尚未打开文件</code>";
    $("lm-src-line-prev").hidden = true;
    $("lm-src-line-next").hidden = true;
    $("lm-src-browser").hidden = false;
    await loadTreeDir("");
  }

  function closeBrowser() {
    browseState.source = null;
    $("lm-src-browser").hidden = true;
  }

  async function loadTreeDir(relPath) {
    if (!browseState.source) return;
    const data = await LMApi.browseProjectSourceTree(pid, browseState.source.id, relPath);
    browseState.dir = data.path || "";
    browseState.parent = data.parent;
    $("lm-src-tree-crumb").textContent = "/" + browseState.dir;
    $("lm-src-tree-up").disabled = data.parent === null;
    const list = $("lm-src-tree-list");
    const entries = Array.isArray(data.entries) ? data.entries : [];
    if (!entries.length) {
      list.innerHTML = '<li><span class="muted">空目录</span></li>';
      return;
    }
    list.innerHTML = entries.map((entry) => {
      const icon = entry.type === "directory" ? "📁" : "📄";
      const right = entry.type === "directory" ? "" : `<span class="muted">${formatBytes(entry.size_bytes)}</span>`;
      const cur = entry.type === "file" && entry.path === browseState.filePath ? ' aria-current="true"' : "";
      return `<li><button type="button" class="lm-src-tree-btn" data-type="${esc(entry.type)}" data-path="${esc(entry.path)}"${cur}><span>${icon} ${esc(entry.name)}</span>${right}</button></li>`;
    }).join("");
    list.querySelectorAll(".lm-src-tree-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (btn.dataset.type === "directory") {
          void loadTreeDir(btn.dataset.path);
        } else {
          void loadFileContent(btn.dataset.path, 1, null);
        }
      });
    });
  }

  async function loadFileContent(relPath, startLine, highlightLine) {
    if (!browseState.source) return;
    const endLine = startLine + 399;
    const data = await LMApi.readProjectSourceFile(pid, browseState.source.id, {
      path: relPath,
      start_line: startLine,
      end_line: endLine,
    });
    browseState.filePath = data.path;
    browseState.startLine = data.start_line || 1;
    browseState.endLine = data.end_line || 0;
    browseState.totalLines = data.total_lines || 0;
    browseState.highlightLine = highlightLine || null;

    if (data.binary) {
      $("lm-src-file-meta").textContent = `${data.path} · 二进制文件 (${formatBytes(data.size_bytes)})`;
      $("lm-src-file-code").innerHTML = "<code>二进制文件不支持文本预览，请直接下载压缩包查看。</code>";
      $("lm-src-line-prev").hidden = true;
      $("lm-src-line-next").hidden = true;
      return;
    }

    $("lm-src-file-meta").textContent =
      `${data.path} · ${data.encoding} · 第 ${data.start_line}-${data.end_line} 行 / 共 ${data.total_lines} 行`;
    $("lm-src-line-prev").hidden = browseState.startLine <= 1;
    $("lm-src-line-next").hidden = browseState.endLine >= browseState.totalLines;

    const lines = (data.content || "").split("\n");
    const html = lines.map((line, idx) => {
      const no = browseState.startLine + idx;
      const body = `<span class="lm-src-line-no">${no}</span>${esc(line)}`;
      return no === browseState.highlightLine ? `<span class="lm-src-line-hl">${body}</span>` : body;
    }).join("\n");
    $("lm-src-file-code").innerHTML = `<code>${html}</code>`;
  }

  async function runSearch() {
    if (!browseState.source) return;
    const q = $("lm-src-search-q").value.trim();
    const hitsEl = $("lm-src-search-hits");
    if (!q) {
      hitsEl.hidden = true;
      hitsEl.innerHTML = "";
      return;
    }
    try {
      const data = await LMApi.searchProjectSource(pid, browseState.source.id, {
        q,
        mode: $("lm-src-search-mode").value,
        glob: $("lm-src-search-glob").value.trim(),
        limit: 100,
      });
      const matches = Array.isArray(data.matches) ? data.matches : [];
      if (!matches.length) {
        hitsEl.innerHTML = '<li><span class="lm-src-hit-btn">未找到匹配结果</span></li>';
        hitsEl.hidden = false;
        return;
      }
      hitsEl.innerHTML = matches.map((m) => {
        const loc = m.line != null ? `${m.path}:${m.line}` : m.path;
        const preview = m.text ? ` — ${m.text}` : "";
        return `<li><button type="button" class="lm-src-hit-btn" data-path="${esc(m.path)}" data-line="${m.line || 1}">${esc(loc + preview)}</button></li>`;
      }).join("");
      hitsEl.hidden = false;
      hitsEl.querySelectorAll(".lm-src-hit-btn[data-path]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const line = Number(btn.dataset.line) || 1;
          const start = Math.max(1, line - 20);
          void loadFileContent(btn.dataset.path, start, line);
        });
      });
    } catch (ex) {
      toast(ex.message || "搜索失败", false);
    }
  }

  function wireEvents() {
    const toggle = $("lm-src-upload-toggle");
    const panel = $("lm-src-upload-panel");
    if (toggle && panel) {
      toggle.addEventListener("click", () => {
        const nextHidden = !panel.hidden;
        panel.hidden = nextHidden;
        toggle.setAttribute("aria-expanded", String(!nextHidden));
      });
    }
    const cancelBtn = $("lm-src-upload-cancel");
    if (cancelBtn && panel && toggle) {
      cancelBtn.addEventListener("click", () => {
        panel.hidden = true;
        toggle.setAttribute("aria-expanded", "false");
      });
    }

    $("lm-src-mode-zip")?.addEventListener("change", () => setUploadMode("zip"));
    $("lm-src-mode-folder")?.addEventListener("change", () => setUploadMode("folder"));
    $("lm-src-folder")?.addEventListener("change", updateFolderSummary);
    $("lm-src-upload-form")?.addEventListener("submit", submitUpload);

    document.querySelectorAll(".lm-src-pill-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        activeKindFilter = btn.dataset.kind || "";
        document.querySelectorAll(".lm-src-pill-btn").forEach((other) => {
          other.setAttribute("aria-pressed", String(other === btn));
        });
        renderTable();
      });
    });

    $("lm-src-browse-close")?.addEventListener("click", closeBrowser);
    $("lm-src-tree-up")?.addEventListener("click", () => {
      if (browseState.parent !== null) void loadTreeDir(browseState.parent);
    });
    $("lm-src-search-btn")?.addEventListener("click", runSearch);
    $("lm-src-search-q")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); void runSearch(); }
    });
    $("lm-src-line-prev")?.addEventListener("click", () => {
      if (browseState.filePath) {
        void loadFileContent(browseState.filePath, Math.max(1, browseState.startLine - 400), null);
      }
    });
    $("lm-src-line-next")?.addEventListener("click", () => {
      if (browseState.filePath) {
        void loadFileContent(browseState.filePath, browseState.endLine + 1, null);
      }
    });

    const copyBtn = $("lm-src-cli-copy");
    if (copyBtn) {
      copyBtn.addEventListener("click", async () => {
        const text = $("lm-src-cli-cmd")?.textContent || "";
        try {
          if (navigator.clipboard?.writeText) {
            await navigator.clipboard.writeText(text);
            toast("已复制 CLI 命令", true);
          } else {
            toast("请手动复制下方命令", true);
          }
        } catch (_) {
          toast("请手动复制下方命令", false);
        }
      });
    }

    const editModal = $("lm-src-edit-modal");
    if (editModal) {
      editModal.querySelectorAll("[data-src-edit-close]").forEach((el) => {
        el.addEventListener("click", closeEditModal);
      });
      $("lm-src-edit-save")?.addEventListener("click", saveEditModal);
      editModal.addEventListener("cancel", (e) => { e.preventDefault(); closeEditModal(); });
      let pointerDownId = null;
      editModal.addEventListener("pointerdown", (e) => {
        pointerDownId = (e.button === 0 && e.target === editModal) ? e.pointerId : null;
      });
      editModal.addEventListener("pointercancel", () => { pointerDownId = null; });
      editModal.addEventListener("pointerup", (e) => {
        if (pointerDownId !== null && e.button === 0 && e.pointerId === pointerDownId && e.target === editModal) {
          closeEditModal();
        }
        pointerDownId = null;
      });
    }
  }

  wireEvents();
  syncPermissions();
  void loadSources();
})();
