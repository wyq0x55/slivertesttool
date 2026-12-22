/* LAN Test Matrix API client — unified envelope + CSRF double-submit token.
 * All calls go through /api/v1 and share one session cookie. The CSRF token is
 * captured at login / bootstrap and echoed via the X-CSRF-Token header on every
 * state-changing request (server verifies with constant-time compare). */
(function (global) {
  "use strict";
  const BASE = "/api/v1";
  let csrfToken = null;

  function utStubExportPath(pid, jobIds) {
    return `/projects/${pid}/ut/stubs/export?job_ids=${encodeURIComponent(jobIds.join(","))}`;
  }

  class ApiError extends Error {
    constructor(code, message, details, status) {
      super(message || code);
      this.code = code;
      this.details = details;
      this.status = status;
    }
  }

  async function request(method, path, { body, raw, query, headers: extraHeaders, signal, jsonErrors } = {}) {
    const headers = { ...(extraHeaders || {}) };
    let url = BASE + path;
    if (query) {
      const qs = new URLSearchParams(query).toString();
      if (qs) url += (url.includes("?") ? "&" : "?") + qs;
    }
    const opts = { method, headers, credentials: "same-origin", cache: "no-store" };
    if (signal) opts.signal = signal;
    if (method !== "GET" && method !== "HEAD") {
      headers["X-CSRF-Token"] = csrfToken || "";
    }
    if (body instanceof FormData) {
      opts.body = body;
    } else if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const resp = await fetch(url, opts);
    if (raw && resp.ok) return resp;
    if (raw && !jsonErrors) {
      throw new ApiError("HTTP_" + resp.status, "请求失败", null, resp.status);
    }
    return decodeEnvelope(await resp.text(), resp.status);
  }

  function decodeEnvelope(rawBody, status) {
    if (!rawBody) throw new ApiError("BAD_RESPONSE", "服务器无响应", null, status);
    let payload = null;
    try { payload = JSON.parse(rawBody); } catch (e) { payload = null; }
    if (!payload || typeof payload !== "object" || typeof payload.success !== "boolean") {
      throw new ApiError("BAD_RESPONSE", "服务器返回了非 JSON 响应（HTTP " + status + "）",
        rawBody.slice(0, 500), status);
    }
    if (!payload.success) {
      const err = payload.error || {};
      throw new ApiError(err.code || "ERROR", err.message || "操作失败", err.details, status);
    }
    return payload.data;
  }

  const LMApi = {
    ApiError,
    setToken(t) { csrfToken = t; },
    getToken() { return csrfToken; },

    async login(username, password) {
      const data = await request("POST", "/auth/login", { body: { username, password } });
      csrfToken = data.csrf_token;
      return data.user;
    },
    async register(payload) {
      const data = await request("POST", "/auth/register", { body: payload });
      if (data && data.csrf_token) csrfToken = data.csrf_token;
      return data;
    },
    async logout() {
      try { await request("POST", "/auth/logout", {}); } catch (e) { /* ignore */ }
      csrfToken = null;
    },
    async me() {
      const data = await request("GET", "/auth/me");
      csrfToken = data.csrf_token;
      return data.user;
    },
    async changePassword(currentPassword, newPassword) {
      const data = await request("POST", "/me/password", {
        body: { current_password: currentPassword, new_password: newPassword },
      });
      csrfToken = data.csrf_token;
      return data.user;
    },

    // --- workspace (cross-project) ---------------------------------------
    // Scoped server-side to the projects the caller can already see; the
    // client never sends a project list of its own.
    meOverview() { return request("GET", "/me/overview"); },
    // Personal API tokens: the secret is returned once, by createMeToken only.
    meTokens() { return request("GET", "/me/tokens"); },
    createMeToken(name, days) {
      return request("POST", "/me/tokens", { body: { name: name, expires_days: days } });
    },
    revokeMeToken(id) { return request("DELETE", `/me/tokens/${id}`); },
    meTasks(params) { return request("GET", "/me/tasks", { query: params }); },
    meReviews(params) { return request("GET", "/me/reviews", { query: params }); },
    // 項目作成 = 不要 sign-off queue. Separate from meReviews on purpose: a
    // verdict review asks "is this result right", an exemption asks "may this
    // case be dropped from the plan at all". Mixing them would make one queue
    // whose rows mean two different things.
    // --- notifications ----------------------------------------------------
    // `unreadCount` is deliberately separate from `list`: the badge polls every
    // 30s and only needs one integer, so it must not drag the whole dropdown
    // payload across the wire on every tick.
    meNotifications(params) {
      return request("GET", "/me/notifications", { query: params });
    },
    meNotificationsUnread() {
      return request("GET", "/me/notifications/unread_count");
    },
    markNotificationsRead(ids) {
      return request("POST", "/me/notifications/read",
        { body: ids ? { ids } : {} });
    },
    // Archive != delete. Filing an item away is a claim the user can make
    // ("handled"); deleting it is not one we may make for them.
    archiveNotifications(ids) {
      return request("POST", "/me/notifications/archive",
        { body: ids ? { ids } : {} });
    },
    // Clears read/archived rows only -- unread items are outstanding work.
    clearNotificationHistory() {
      return request("POST", "/me/notifications/clear_history", { body: {} });
    },

    // --- dashboard ---------------------------------------------------------
    // One bundled call on purpose: separate requests would let the page show a
    // progress ring and a review funnel computed at different moments.
    projectDashboard(pid) {
      return request("GET", `/projects/${pid}/dashboard`);
    },

    // --- review sign-off ---------------------------------------------------
    listProjectReviews(pid, params) {
      return request("GET", `/projects/${pid}/reviews`, { query: params });
    },
    reviewItem(pid, uuid, action, note) {
      return request("POST", `/projects/${pid}/items/${encodeURIComponent(uuid)}/review`,
        { body: { action, note: note || "" } });
    },
    reviewItemsBulk(pid, uuids, action, note) {
      return request("POST", `/projects/${pid}/reviews/bulk`,
        { body: { uuids, action, note: note || "" } });
    },
    // --- 不要 (項目作成) exemption sign-off ---------------------------------
    // The GET also stamps and routes any newly typed claim, so opening the
    // queue is what puts fresh claims in front of a reviewer.
    listProjectExemptions(pid, params) {
      return request("GET", `/projects/${pid}/exemptions`, { query: params });
    },
    // `note` is mandatory in both directions server-side: an approval that
    // silently shrinks the test plan must carry a reason someone can audit.
    decideExemption(pid, uuid, action, note) {
      return request("POST",
        `/projects/${pid}/items/${encodeURIComponent(uuid)}/exemption`,
        { body: { action, note: note || "" } });
    },
    decideExemptionsBulk(pid, uuids, action, note) {
      return request("POST", `/projects/${pid}/exemptions/bulk`,
        { body: { uuids, action, note: note || "" } });
    },

    assignItemReviewer(pid, uuid, reviewerId) {
      return request("POST", `/projects/${pid}/items/${encodeURIComponent(uuid)}/reviewer`,
        { body: { reviewer_id: reviewerId } });
    },
    setReviewPolicy(pid, policy) {
      return request("PUT", `/projects/${pid}/review_policy`, { body: policy });
    },
    // Distinct テスト区分 in the project, for the routing editor's picker.
    listProjectCategories(pid) {
      return request("GET", `/projects/${pid}/categories`);
    },

    listProjects() { return request("GET", "/projects"); },
    createProject(payload) { return request("POST", "/projects", { body: payload }); },
    getProject(id) { return request("GET", `/projects/${id}`); },
    patchProject(id, changes) { return request("PATCH", `/projects/${id}`, { body: { changes } }); },
    deleteProject(id) { return request("DELETE", `/projects/${id}`); },

    listFields(id, params) { return request("GET", `/projects/${id}/fields`, { query: params }); },
    addField(id, payload) { return request("POST", `/projects/${id}/fields`, { body: payload }); },
    patchField(id, fid, changes) { return request("PATCH", `/projects/${id}/fields/${fid}`, { body: { changes } }); },
    deleteField(id, fid) { return request("DELETE", `/projects/${id}/fields/${fid}`); },

    listItems(id, params) { return request("GET", `/projects/${id}/items`, { query: params }); },
    // opts: { anchor_id, place: "above"|"below" } for positional insert.
    createItem(id, values, opts) {
      const body = Object.assign({ values }, opts || {});
      return request("POST", `/projects/${id}/items`, { body });
    },
    patchItem(id, iid, version, changes) {
      return request("PATCH", `/projects/${id}/items/${iid}`, { body: { version, changes } });
    },
    // Reference-pool "add new" (sheet: "io" | "const"). REST path only — the
    // collaboration path inserts through the Y.Doc and calls ensurePoolFields.
    addPoolEntry(id, sheet, values, bookId) {
      const body = { values };
      if (bookId != null) body.book_id = bookId;
      return request("POST", `/projects/${id}/pool/${sheet}/entries`, { body });
    },
    ensurePoolFields(id, sheet) {
      return request("POST", `/projects/${id}/pool/${sheet}/fields`, {});
    },
    deleteItem(id, iid) { return request("DELETE", `/projects/${id}/items/${iid}`); },
    duplicateItem(id, iid) { return request("POST", `/projects/${id}/items/${iid}/duplicate`, {}); },
    restoreItem(id, iid) { return request("POST", `/projects/${id}/items/${iid}/restore`, {}); },

    bulkDeleteItems(id, ids) { return request("POST", `/projects/${id}/items/bulk-delete`, { body: { ids } }); },
    bulkDuplicateItems(id, ids) { return request("POST", `/projects/${id}/items/bulk-duplicate`, { body: { ids } }); },
    moveItems(id, ids, dirOrTarget) {
      if (dirOrTarget && typeof dirOrTarget === "object") {
        const target_id = dirOrTarget.target_id !== undefined && dirOrTarget.target_id !== null
          ? dirOrTarget.target_id
          : dirOrTarget.targetId;
        return request("POST", `/projects/${id}/items/move`, {
          body: { ids, target_id, place: dirOrTarget.place || "before" },
        });
      }
      return request("POST", `/projects/${id}/items/move`, { body: { ids, direction: dirOrTarget } });
    },

    // Real-time collaboration: mint a short-lived token for the Yjs WebSocket
    // server. Returns { token, room, ws_url, expires_in }. Requires item.edit.
    getCollabToken(id) { return request("POST", `/projects/${id}/collab-token`, {}); },

    // Canonical editor/collab protocol config (sheet catalogue, default sheet,
    // per-sheet steps fields, CRDT/room naming). Single source of truth served
    // by the backend so the frontend never re-declares the schema.
    getConfig() { return request("GET", "/config"); },

    batchPreview(id, payload) { return request("POST", `/projects/${id}/items/batch-preview`, { body: payload }); },
    batchUpdate(id, payload) { return request("POST", `/projects/${id}/items/batch-update`, { body: payload }); },
    batchUndo(id, batchId) { return request("POST", `/projects/${id}/items/batch-undo`, { body: { batch_id: batchId } }); },

    listComments(id, iid) { return request("GET", `/projects/${id}/items/${iid}/comments`); },
    addComment(id, iid, field_key, content) {
      return request("POST", `/projects/${id}/items/${iid}/comments`, { body: { field_key, content } });
    },

    templateUrl(id) { return `${BASE}/projects/${id}/excel/template`; },
    createImport(id, file, mode) {
      const fd = new FormData();
      fd.append("file", file);
      fd.append("mode", mode || "upsert");
      return request("POST", `/projects/${id}/imports`, { body: fd });
    },
    // ``collabReconcile``: the caller is a live collaborative editor that will
    // reconcile the written rows into the shared Y.Doc itself. Without it the
    // server refuses the write while a collaboration room is active.
    commitImport(jobId, { collabReconcile } = {}) {
      return request("POST", `/imports/${jobId}/commit`, {
        headers: collabReconcile ? { "X-Collab-Reconcile": "1" } : undefined,
      });
    },
    importTestMatrix(id, file, mode) {
      const fd = new FormData();
      fd.append("file", file);
      fd.append("mode", mode || "upsert");
      return request("POST", `/projects/${id}/testmatrix/import`, { body: fd });
    },
    testMatrixExportUrl(id) { return `${BASE}/projects/${id}/testmatrix/export`; },
    libFuncExportUrl(id) { return `${BASE}/projects/${id}/libfunc/export`; },
    constExportUrl(id) { return `${BASE}/projects/${id}/const/export`; },
    ioExportUrl(id, bookId) {
      const q = bookId != null ? `?book_id=${encodeURIComponent(bookId)}` : "";
      return `${BASE}/projects/${id}/io/export${q}`;
    },
    importLibFunc(id, file, mode) {
      const fd = new FormData();
      fd.append("file", file);
      fd.append("mode", mode || "upsert");
      return request("POST", `/projects/${id}/libfunc/import`, { body: fd });
    },
    importConst(id, file, mode) {
      const fd = new FormData();
      fd.append("file", file);
      fd.append("mode", mode || "upsert");
      return request("POST", `/projects/${id}/const/import`, { body: fd });
    },
    importIo(id, file, mode, bookId) {
      const fd = new FormData();
      fd.append("file", file);
      fd.append("mode", mode || "upsert");
      if (bookId != null) fd.append("book_id", String(bookId));
      return request("POST", `/projects/${id}/io/import`, { body: fd });
    },
    extractIo(id, sheets, mode, { collabReconcile, bookId } = {}) {
      return request("POST", `/projects/${id}/io/extract`, {
        body: { sheets: sheets || ["lib"], mode: mode || "upsert", book_id: bookId },
        headers: collabReconcile ? { "X-Collab-Reconcile": "1" } : undefined,
      });
    },
    // --- Specification books (multi-book Silver projects) ---
    listBooks(id) { return request("GET", `/projects/${id}/books`); },
    createBook(id, payload) { return request("POST", `/projects/${id}/books`, { body: payload }); },
    updateBook(id, bookId, payload) {
      return request("PATCH", `/projects/${id}/books/${bookId}`, { body: payload });
    },
    deleteBook(id, bookId) {
      return request("DELETE", `/projects/${id}/books/${bookId}`);
    },
    importBook(id, file, { bookId = null, modelId = null, bookName = "" } = {}) {
      const fd = new FormData();
      fd.append("file", file);
      fd.append("mode", "upsert");
      if (bookId != null) fd.append("book_id", String(bookId));
      if (modelId != null) fd.append("model_id", String(modelId));
      if (bookName) fd.append("book_name", bookName);
      return request("POST", `/projects/${id}/books/import`, { body: fd });
    },
    bookExportUrl(id, bookId) { return `${BASE}/projects/${id}/books/${bookId}/export`; },
    allBooksExportUrl(id) { return `${BASE}/projects/${id}/books/export.zip`; },
    async exportProject(id, payload) {
      const resp = await request("POST", `/projects/${id}/exports`, { body: payload || {}, raw: true });
      return resp.blob();
    },
    async exportSilverTestcases(id, format, rowUuids) {
      const route = format === "legacy_judge" ? "legacy-judge" : "silver-json";
      // Repeat the parameter instead of sending one comma-joined value: the
      // server reads it with ``getlist``.
      const qs = (Array.isArray(rowUuids) ? rowUuids : [])
        .map((uuid) => `row_uuids=${encodeURIComponent(uuid)}`).join("&");
      const path = `/projects/${id}/${route}/export${qs ? "?" + qs : ""}`;
      const resp = await request("GET", path, { raw: true, jsonErrors: true });
      return resp.blob();
    },

    listAudit(id, params) { return request("GET", `/projects/${id}/audit-logs`, { query: params }); },
    listAuditActions(id) { return request("GET", `/projects/${id}/audit-logs/actions`); },

    listTrash(id, params) { return request("GET", `/projects/${id}/trash`, { query: params }); },
    restoreFromTrash(id, kind, objId) { return request("POST", `/projects/${id}/trash/restore`, { body: { kind, id: objId } }); },
    purgeFromTrash(id, kind, objId) { return request("POST", `/projects/${id}/trash/purge`, { body: { kind, id: objId } }); },
    purgeTrashFiltered(id, kind) { return request("POST", `/projects/${id}/trash/purge-filtered`, { body: { kind: kind || null } }); },

    health() { return request("GET", "/health"); },

    dbOverview() { return request("GET", "/admin/db/overview"); },
    dbQuery(sql, readOnly) { return request("POST", "/admin/db/query", { body: { sql, read_only: readOnly } }); },
    dbTables() { return request("GET", "/admin/db/tables"); },
    dbTableSchema(table) { return request("GET", `/admin/db/tables/${encodeURIComponent(table)}/schema`); },
    dbTableRows(table, params) { return request("GET", `/admin/db/tables/${encodeURIComponent(table)}/rows`, { query: params }); },
    dbInsertRow(table, values) { return request("POST", `/admin/db/tables/${encodeURIComponent(table)}/rows`, { body: { values } }); },
    dbUpdateRow(table, pk, changes) { return request("PATCH", `/admin/db/tables/${encodeURIComponent(table)}/rows`, { body: { pk, changes } }); },
    dbDeleteRow(table, pk) { return request("DELETE", `/admin/db/tables/${encodeURIComponent(table)}/rows`, { body: { pk } }); },

    // --- Project membership ---------------------------------------------- //
    listMembers(id) { return request("GET", `/projects/${id}/members`); },
    memberCandidates(id, q) { return request("GET", `/projects/${id}/members/candidates`, { query: { q: q || "" } }); },
    addMember(id, payload) { return request("POST", `/projects/${id}/members`, { body: payload }); },
    patchMember(id, mid, role) { return request("PATCH", `/projects/${id}/members/${mid}`, { body: { role } }); },
    removeMember(id, mid) { return request("DELETE", `/projects/${id}/members/${mid}`); },

    // --- Per-project plant models ---------------------------------------- //
    listProjectModels(id, query) { return request("GET", `/projects/${id}/models`, { query }); },
    addProjectModel(id, name, path, version, versionNote) {
        return request("POST", `/projects/${id}/models`,
            { body: { name, path, version: version || "", version_note: versionNote || "" } });
    },
    listModelUploadJobs(id, query) { return request("GET", `/projects/${id}/models/upload-jobs`, { query }); },
    getModelUploadJob(id, jobId) { return request("GET", `/projects/${id}/models/upload-jobs/${jobId}`); },
    queueModelUpload(id, formData, onProgress) {
      // fetch has no portable upload progress signal. XHR uses the same session,
      // CSRF header and JSON envelope; only a 202 receipt means durable acceptance.
      return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        // loaded/total include the multipart envelope; do not estimate bytes from file sizes.
        xhr.upload.onprogress = (e) => onProgress(e.loaded, e.lengthComputable ? e.total : 0, false);
        xhr.upload.onload = (e) => onProgress(e.loaded, e.lengthComputable ? e.total : 0, true);
        xhr.onerror = xhr.onabort = xhr.ontimeout = () => reject(new Error("未收到上传回执"));
        xhr.onload = () => {
          try {
            const data = decodeEnvelope(xhr.responseText, xhr.status);
            if (xhr.status !== 202 || !Number.isSafeInteger(data?.upload_job?.id) || data.upload_job.id < 1) {
              throw new ApiError("BAD_RESPONSE", "未收到后台任务编号", null, xhr.status);
            }
            resolve(data);
          } catch (error) { reject(error); }
        };
        xhr.open("POST", BASE + `/projects/${id}/models/upload-jobs`);
        xhr.setRequestHeader("X-CSRF-Token", csrfToken || "");
        xhr.send(formData);
      });
    },
    uploadProjectModel(id, formData) { return request("POST", `/projects/${id}/models/upload`, { body: formData }); },
    removeProjectModel(id, modelId) { return request("DELETE", `/projects/${id}/models`, { body: { model_id: modelId } }); },
    setCurrentProjectModel(id, modelId) { return request("POST", `/projects/${id}/models/current`, { body: { model_id: modelId } }); },
    // Version labels are usually decided *after* a model has been uploaded and
    // smoke-tested, so relabelling is its own audited call rather than a
    // re-upload. Sending "" clears the label back to unversioned.
    updateProjectModelVersion(id, modelId, version, versionNote) {
        return request("PATCH", `/projects/${id}/models/version`,
            { body: { model_id: modelId, version: version || "", version_note: versionNote || "" } });
    },
    getModelSbs(id, modelId) { return request("GET", `/projects/${id}/models/sbs`, { query: { model_id: modelId } }); },
    saveModelSbs(id, body) { return request("PUT", `/projects/${id}/models/sbs`, { body }); },
    listModelSbsRevisions(id, modelId) { return request("GET", `/projects/${id}/models/sbs/revisions`, { query: { model_id: modelId } }); },
    getModelSbsRevision(id, modelId, rev) { return request("GET", `/projects/${id}/models/sbs/revisions/${rev}`, { query: { model_id: modelId } }); },
    restoreModelSbsRevision(id, modelId, rev) { return request("POST", `/projects/${id}/models/sbs/revisions/${rev}/restore`, { body: { model_id: modelId } }); },

    // --- Project source code & test environments ------------------------- //
    listProjectSources(id, query) { return request("GET", `/projects/${id}/sources`, { query }); },
    getProjectSource(id, sourceId) { return request("GET", `/projects/${id}/sources/${sourceId}`); },
    uploadProjectSource(id, formData, onProgress) {
      if (typeof onProgress !== "function") {
        return request("POST", `/projects/${id}/sources/upload`, { body: formData });
      }
      return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.upload.onprogress = (e) => onProgress(e.loaded, e.lengthComputable ? e.total : 0, false);
        xhr.upload.onload = (e) => onProgress(e.loaded, e.lengthComputable ? e.total : 0, true);
        xhr.onerror = xhr.onabort = xhr.ontimeout = () => reject(new Error("上传中断或服务器未响应"));
        xhr.onload = () => {
          try {
            resolve(decodeEnvelope(xhr.responseText, xhr.status));
          } catch (error) {
            reject(error);
          }
        };
        xhr.open("POST", BASE + `/projects/${id}/sources/upload`);
        xhr.setRequestHeader("X-CSRF-Token", csrfToken || "");
        xhr.send(formData);
      });
    },
    updateProjectSource(id, sourceId, body) {
      return request("PATCH", `/projects/${id}/sources/${sourceId}`, { body });
    },
    activateProjectSource(id, sourceId) {
      return request("POST", `/projects/${id}/sources/${sourceId}/activate`, { body: {} });
    },
    deleteProjectSource(id, sourceId) {
      return request("DELETE", `/projects/${id}/sources/${sourceId}`);
    },
    browseProjectSourceTree(id, sourceId, path) {
      return request("GET", `/projects/${id}/sources/${sourceId}/tree`, {
        query: path ? { path } : undefined,
      });
    },
    readProjectSourceFile(id, sourceId, query) {
      return request("GET", `/projects/${id}/sources/${sourceId}/file`, { query });
    },
    searchProjectSource(id, sourceId, query) {
      return request("GET", `/projects/${id}/sources/${sourceId}/search`, { query });
    },
    projectSourceDownloadUrl(id, sourceId) {
      return `${BASE}/projects/${id}/sources/${sourceId}/download`;
    },

    // --- Project Upload Tasks (test execution) --------------------------- //
    listProjectTasks(id, limit) {
      return request("GET", `/projects/${id}/tasks`,
        limit ? { query: { limit: limit } } : undefined);
    },
    uploadProjectTree(id, formData) { return request("POST", `/projects/${id}/tasks/upload-tree`, { body: formData }); },
    taskPreflight(id) { return request("GET", `/projects/${id}/tasks/preflight`); },
    runSelectedTasks(id, payload) { return request("POST", `/projects/${id}/tasks/run-selected`, { body: payload || {} }); },
    rerunSelectedTasks(id, keys) { return request("POST", `/projects/${id}/tasks/rerun-selected`, { body: { task_keys: keys } }); },
    projectTaskStatus(id, key) { return request("GET", `/projects/${id}/tasks/${key}`); },
    projectTaskDetail(id, key) { return request("GET", `/projects/${id}/tasks/${key}/detail`); },
    projectTaskStreamUrl(id, key) { return `${BASE}/projects/${id}/tasks/${key}/stream`; },
    projectTaskJdgrslt(id, key) { return request("GET", `/projects/${id}/tasks/${key}/jdgrslt`); },
    // Variable curves: ``part`` is "" (context) or "/series", "/values", ...
    taskCurves(id, key, part, query, signal) {
      return request("GET", `/projects/${id}/tasks/${encodeURIComponent(key)}/curves${part || ""}`, { query, signal });
    },
    taskCurvesUrl(id, key, part, query) {
      const qs = new URLSearchParams(query || {}).toString();
      return `${BASE}/projects/${id}/tasks/${encodeURIComponent(key)}/curves${part}${qs ? "?" + qs : ""}`;
    },
    curveViews(id, testId, bookId) {
      const query = { test_id: testId };
      if (bookId != null) query.book_id = bookId;
      return request("GET", `/projects/${id}/curve-views`, { query });
    },
    createCurveView(id, body) { return request("POST", `/projects/${id}/curve-views`, { body }); },
    updateCurveView(id, viewId, body) { return request("PUT", `/projects/${id}/curve-views/${viewId}`, { body }); },
    deleteCurveView(id, viewId) { return request("DELETE", `/projects/${id}/curve-views/${viewId}`); },
    cancelProjectTask(id, key) { return request("POST", `/projects/${id}/tasks/${key}/cancel`, {}); },
    deleteProjectTask(id, key) { return request("DELETE", `/projects/${id}/tasks/${key}`); },
    deleteProjectTasksBatch(id, keys) { return request("POST", `/projects/${id}/tasks/delete_batch`, { body: { keys } }); },
    projectTaskDownloadUrl(id, key) { return `${BASE}/projects/${id}/tasks/${key}/download`; },
    projectTaskQualificationReportUrl(id, key) {
      return `${BASE}/projects/${id}/tasks/${key}/qualification-report`;
    },
    projectQualificationReportUrl(id) {
      return `${BASE}/projects/${id}/tasks/qualification-report`;
    },
    projectTasksDownloadBatchUrl(id, keys) {
      return `${BASE}/projects/${id}/tasks/download_batch?keys=${encodeURIComponent(keys.join(","))}`;
    },

    // --- System-admin console -------------------------------------------- //
    adminListUsers() { return request("GET", "/admin/users"); },
    adminCreateUser(payload) { return request("POST", "/admin/users", { body: payload }); },
    adminUpdateUser(id, changes) { return request("PATCH", `/admin/users/${id}`, { body: { changes } }); },
    adminDeleteUser(id) { return request("DELETE", `/admin/users/${id}`); },
    adminGetLicense() { return request("GET", "/admin/license"); },
    adminSetLicense(count) { return request("POST", "/admin/license", { body: { count } }); },
    adminGetRuntimeConfig() { return request("GET", "/admin/runtime-config"); },
    adminSetRuntimeConfig(changes) { return request("POST", "/admin/runtime-config", { body: { changes } }); },
    adminListTasks() { return request("GET", "/admin/tasks"); },
    adminCancelTask(key) { return request("POST", `/admin/tasks/${key}/cancel`, {}); },
    adminDeleteTask(key) { return request("DELETE", `/admin/tasks/${key}`); },
    adminPruneTaskEvents(keepLast) {
      const body = (keepLast != null) ? { keep_last: keepLast } : {};
      return request("POST", "/admin/tasks/prune-events", { body });
    },

    // --- AI drafts (test-asset generation, human review) ---------------- //
    // Drafts are project-scoped and read with project.view; generation and
    // the approve/reject decisions require item.edit server-side.
    aiScenarios() { return request("GET", "/ai/scenarios"); },
    aiGetSettings() { return request("GET", "/ai/settings"); },
    aiPutSettings(values) { return request("PUT", "/ai/settings", { body: values }); },
    aiListModels(values) { return request("POST", "/ai/settings/models", { body: values }); },
    aiTestModel(values) { return request("POST", "/ai/settings/test", { body: values }); },
    listAiDrafts(params) { return request("GET", "/ai/drafts", { query: params }); },
    getAiDraft(id) { return request("GET", `/ai/drafts/${id}`); },
    createAiDraft(scenario, projectId, payload) {
      return request("POST", "/ai/drafts",
        { body: { scenario, project_id: projectId, payload } });
    },
    updateAiDraft(id, output) {
      return request("PUT", `/ai/drafts/${id}`, { body: { output } });
    },
    approveAiDraft(id, refs) {
      var body = refs ? { refs: refs } : {};
      return request("POST", `/ai/drafts/${id}/approve`, { body: body });
    },
    rejectAiDraft(id, note) {
      return request("POST", `/ai/drafts/${id}/reject`, { body: { note } });
    },
    cancelAiDraft(id) {
      return request("POST", `/ai/drafts/${id}/cancel`, { body: {} });
    },
    retryAiDraft(id) {
      return request("POST", `/ai/drafts/${id}/retry`, { body: {} });
    },
    aiUsage(projectId, months) {
      var q = { project_id: projectId };
      if (months) q.months = months;
      return request("GET", "/ai/usage", { query: q });
    },
    aiGetSignals(projectId) {
      return request("GET", "/ai/signals", { query: { project_id: projectId } });
    },
    aiPutSignals(projectId, entries) {
      return request("PUT", "/ai/signals",
        { body: { project_id: projectId, entries: entries } });
    },

    // --- Unit-test pipeline (ut-agent → LLVM execute → check → LLM → review) --- //
    utGetConfig(pid, query) { return request("GET", `/projects/${pid}/ut/config`, { query }); },
    utBudgetSuggestion(pid, query) {
      return request("GET", `/projects/${pid}/ut/budget/suggestion`, { query });
    },
    utManifestOptions(pid) { return request("GET", `/projects/${pid}/ut/manifest/options`); },
    utServerPaths(pid, kind, path) {
      return request("GET", `/projects/${pid}/ut/server-paths`, { query: { kind: kind, path: path || "" } });
    },
    utPutConfig(pid, values) {
      return request("PUT", `/projects/${pid}/ut/config`, { body: values });
    },
    utUploadSources(pid, formData) {
      return request("POST", `/projects/${pid}/ut/sources`, { body: formData });
    },
    utValidateManifest(pid, manifestDocument) {
      return request("POST", `/projects/${pid}/ut/manifest/validate`,
        { body: { manifest_document: manifestDocument } });
    },
    utImportTargets(pid) {
      return request("POST", `/projects/${pid}/ut/targets/import`, { body: {} });
    },
    utTargets(pid) { return request("GET", `/projects/${pid}/ut/targets`); },
    utCreateBatch(pid, targetIds, label) {
      return request("POST", `/projects/${pid}/ut/batches`,
        { body: { target_ids: targetIds, label: label || "" } });
    },
    utBatches(pid) { return request("GET", `/projects/${pid}/ut/batches`); },
    utDeriveBatch(pid, batchId, body) {
      return request("POST", `/projects/${pid}/ut/batches/${batchId}/derive`, { body: body || {} });
    },
    utCompareBatches(pid, batchId, against) {
      return request("GET", `/projects/${pid}/ut/batches/${batchId}/compare?against=${encodeURIComponent(against)}`);
    },
    utJobs(pid, query) {
      return request("GET", `/projects/${pid}/ut/jobs`, { query: query || {} });
    },
    utJob(pid, jobId) { return request("GET", `/projects/${pid}/ut/jobs/${jobId}`); },
    utAttemptText(pid, jobId, attemptId) {
      return request("GET", `/projects/${pid}/ut/jobs/${jobId}/attempts/${attemptId}/csv`,
        { query: { format: "text" } });
    },
    utAttemptDiagnostic(pid, jobId, attemptId) {
      return request("GET", `/projects/${pid}/ut/jobs/${jobId}/attempts/${attemptId}/csv`,
        { query: { format: "diagnostic" } });
    },
    utAttemptCoverage(pid, jobId, attemptId) {
      return request("GET", `/projects/${pid}/ut/jobs/${jobId}/attempts/${attemptId}/coverage`);
    },
    utAttemptUrl(pid, jobId, attemptId) {
      return `${BASE}/projects/${pid}/ut/jobs/${jobId}/attempts/${attemptId}/csv`;
    },
    utArtifactUrl(pid, jobId, attemptId, artifactId) {
      return `${BASE}/projects/${pid}/ut/jobs/${jobId}/attempts/${attemptId}/artifacts/${encodeURIComponent(artifactId)}`;
    },
    utRevise(pid, jobId, csv, note) {
      return request("POST", `/projects/${pid}/ut/jobs/${jobId}/revision`,
        { body: { csv: csv, note: note || "" } });
    },
    // A revised CSV file as authored (CP932 bytes are sent unchanged).
    utReviseFile(pid, jobId, file, note) {
      const fd = new FormData();
      fd.append("file", file);
      fd.append("note", note || "");
      return request("POST", `/projects/${pid}/ut/jobs/${jobId}/revision`, { body: fd });
    },
    utReview(pid, jobId, decision, note, expectedAttemptId) {
      return request("POST", `/projects/${pid}/ut/jobs/${jobId}/review`,
        { body: { decision: decision, note: note || "", expected_attempt_id: expectedAttemptId } });
    },
    utRetry(pid, jobId) {
      return request("POST", `/projects/${pid}/ut/jobs/${jobId}/retry`, { body: {} });
    },
    utExportUrl(pid, batchId) {
      return `/api/v1/projects/${pid}/ut/approved/export` + (batchId ? `?batch_id=${batchId}` : "");
    },
    utTestCsvExport(pid, jobIds) {
      return request("POST", `/projects/${pid}/ut/testcsv/export`,
        { body: { job_ids: jobIds }, raw: true, jsonErrors: true });
    },
    utStubExportUrl(pid, jobIds) { return BASE + utStubExportPath(pid, jobIds); },
    utStubExport(pid, jobIds) {
      if (jobIds.length > 100) {
        return request("POST", `/projects/${pid}/ut/stubs/export`,
          { body: { job_ids: jobIds }, raw: true, jsonErrors: true });
      }
      return request("GET", utStubExportPath(pid, jobIds), { raw: true, jsonErrors: true });
    },
    utProjectStubExport(pid) {
      return request("POST", `/projects/${pid}/ut/stubs/export`,
        { body: { scope: "project" }, raw: true, jsonErrors: true });
    },
    utRepairStats(pid) {
      return request("GET", `/projects/${pid}/ut/repair-stats`);
    },
    utStop(pid, jobId) {
      return request("POST", `/projects/${pid}/ut/jobs/${jobId}/stop`, { body: {} });
    },
    utStopBatch(pid, batchId) {
      return request("POST", `/projects/${pid}/ut/batches/${batchId}/stop`, { body: {} });
    },
    utWitnessTriage(pid, jobId) {
      return request("POST", `/projects/${pid}/ut/jobs/${jobId}/witness/triage`, { body: {} });
    },
    utWitnessPropose(pid, jobId) {
      return request("POST", `/projects/${pid}/ut/jobs/${jobId}/witness/propose`, { body: {} });
    },
    utWitnessConfirm(pid, jobId, write) {
      return request("POST", `/projects/${pid}/ut/jobs/${jobId}/witness/confirm`, {
        body: { write: Boolean(write) },
      });
    },
  };

  global.LMApi = LMApi;

  // Auto-bootstrap the CSRF token from the session if a page loads while logged in.
  global.LMReady = LMApi.me().then((u) => u).catch(() => null);

  document.addEventListener("click", async (e) => {
    // The logout link wraps child <span>s (icon + label), so a click can land on
    // an inner span rather than the <a> itself — match the nearest #lm-logout.
    const logout = e.target && e.target.closest && e.target.closest("#lm-logout");
    if (logout) {
      e.preventDefault();
      await LMApi.logout();
      window.location = LM.urls.login;
    }
  });
})(window);
