/* Only the dedicated tab owns File objects and its multipart XHR. */
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const form = $("lm-model-upload-form");
  if (!form) return;
  const projectId = Number(form.dataset.projectId);
  const button = $("lm-bundle-add"), notice = $("lm-upload-notice");
  const resultLink = $("lm-upload-result-link");
  const transfer = $("lm-upload-transfer"), meter = $("lm-upload-progress"), bytes = $("lm-upload-bytes");
  let active = null;
  const mib = (n) => (n / 1048576).toFixed(1) + " MiB";
  const eta = (sec) => sec < 60 ? Math.ceil(sec) + " 秒" : Math.ceil(sec / 60) + " 分钟";

  function showOptionalSelection() {
    const parts = [];
    for (const [key, label] of [["sil", "SIL"], ["extra_dll", "子模块 DLL"], ["extra_pdb", "子模块 PDB"]]) {
      const count = form.elements.namedItem(key).files.length;
      if (count) parts.push(label + " × " + count);
    }
    for (const [key, label] of [["name", "名称"], ["version", "版本"]]) {
      const value = form.elements.namedItem(key).value.trim();
      if (value) parts.push(label + "：" + value);
    }
    $("lm-upload-extra-state").textContent = parts.length ? " · " + parts.join("，") : "";
  }
  form.addEventListener("input", showOptionalSelection);
  form.addEventListener("change", showOptionalSelection);

  function publish(state, jobId) {
    const { id, loaded, total } = active;
    active.state = state;
    // Status sharing is best-effort; the authoritative receipt and transfer
    // must not depend on cross-tab messaging or storage being available.
    try { window.LMModelUploadStatus?.publish({ id, projectId, state, loaded, total, jobId }); }
    catch (_) { /* The upload still works with browser storage disabled. */ }
  }
  function warn(event) {
    event.preventDefault();
    event.returnValue = true;
  }
  function leaving() {
    if (active) publish(active.state === "awaiting_receipt" ? "unconfirmed" : "interrupted");
  }
  function progress(loaded, total, sent) {
    if (!active) return;
    active.loaded = loaded;
    active.total = total;
    const percent = total > 0 ? Math.min(100, Math.floor(loaded * 100 / total)) : null;
    if (percent == null) meter.removeAttribute("value"); else meter.value = percent;
    const elapsed = (performance.now() - active.started) / 1000;
    const rate = elapsed > 0 ? loaded / elapsed : 0;
    bytes.textContent = mib(loaded) + (total > 0 ? " / " + mib(total) + "（" + percent + "%）" : "") +
      (!sent && total > loaded && elapsed >= 1 && rate > 0 ? "，约剩 " + eta((total - loaded) / rate) : "");
    const state = sent || (total > 0 && total === loaded) ? "awaiting_receipt" : "sending";
    if (state === "awaiting_receipt" && active.state !== state) {
      notice.textContent = "文件已发出，等待服务器回执。此时还不能关闭上传页。";
    }
    publish(state);
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (button.disabled || active) return;
    resultLink.hash = "lm-model-activity";
    resultLink.textContent = "在新标签页查看上传任务 ↗";
    // Build the form before disabling its controls. Optional empty file inputs
    // must be omitted: the server treats a supplied SIL as a real file.
    const data = new FormData();
    for (const key of ["dll", "sbs", "pdb", "sil", "extra_dll", "extra_pdb"]) {
      // Keep the existing multipart API: both independent pickers submit as extra.
      const part = key.startsWith("extra_") ? "extra" : key;
      for (const file of form.elements.namedItem(key).files) data.append(part, file, file.name);
    }
    for (const key of ["name", "version"]) {
      const value = form.elements.namedItem(key).value.trim();
      if (value) data.append(key, value);
    }
    const controls = Array.from(form.querySelectorAll("input,button"));
    controls.forEach((c) => { c.disabled = true; });
    const id = Array.from(crypto.getRandomValues(new Uint8Array(16)),
      (b) => b.toString(16).padStart(2, "0")).join("");
    active = { id, started: performance.now(), loaded: 0, total: 0, state: "sending" };
    window.addEventListener("beforeunload", warn);
    window.addEventListener("pagehide", leaving);
    transfer.hidden = false;
    meter.removeAttribute("value");
    bytes.textContent = "";
    notice.textContent = "正在发送文件。可以在其他标签页工作，请保留这个上传页。";
    publish("sending");
    try {
      const { upload_job: job } = await LMApi.queueModelUpload(projectId, data, progress);
      publish("accepted", job.id);
      notice.textContent = "服务器已接收文件（任务 #" + job.id + "）。现在可以关闭上传页，后台会继续处理模型。";
      resultLink.hash = "lm-upload-job-" + job.id;
      resultLink.textContent = "查看任务 #" + job.id + " 的处理结果或错误详情 ↗";
      form.reset();
      showOptionalSelection();
    } catch (ex) {
      // Network/5xx/lost replies can follow a committed job; never auto-resubmit.
      const uncertain = !(ex instanceof LMApi.ApiError) || ex.code === "BAD_RESPONSE" || ex.status >= 500;
      publish(uncertain ? "unconfirmed" : "failed");
      notice.textContent = uncertain
        ? "未收到有效回执。请先到模型管理查看任务，确认没有同一任务后再重传。"
        : "上传未被接收：" + ex.message;
    } finally {
      window.removeEventListener("beforeunload", warn);
      window.removeEventListener("pagehide", leaving);
      active = null;
      transfer.hidden = true;
      controls.forEach((c) => { c.disabled = false; });
    }
  });
  // The HTML page has already been authorized for model.manage. Wait for the
  // shared session bootstrap to read the current CSRF token before posting.
  button.disabled = true;
  window.LMReady.then((user) => {
    if (user) button.disabled = false;
    else notice.textContent = "无法确认登录状态，请重新登录后再打开上传页。";
  });
})();
