/* Global AI settings. The browser talks only to Silvertool; the server owns
 * the provider credential, model discovery and inference probe. */
(function () {
  "use strict";
  const byId = (id) => document.getElementById(id);
  const form = byId("lm-ai-config");
  if (!form) return;
  const fields = byId("lm-ai-config-fields"), base = byId("lm-ai-base"), key = byId("lm-ai-key");
  const picker = byId("lm-ai-model-list"), manual = byId("lm-ai-model-id"), timeout = byId("lm-ai-timeout");
  const status = byId("lm-ai-config-status"), retry = byId("lm-ai-config-retry");
  let loaded = false, busy = false;

  function syncManual() {
    const typed = picker.value === "";
    byId("lm-ai-manual-field").hidden = !typed;
    manual.required = typed;
    manual.disabled = !typed;
  }

  function options(ids, current) {
    const values = [...new Set(ids.filter((id) => typeof id === "string" && id.trim()))];
    const manualOption = new Option("手动输入模型 ID", "");
    picker.replaceChildren(manualOption, ...values.map((id) => new Option(id, id)));
    picker.value = values.includes(current) ? current : "";
    manual.value = current;
    syncManual();
  }

  function fill(config) {
    base.value = config.ai_api_base || "";
    key.value = "";  // Mask markers are display state, never input or payload.
    const hasKey = config.ai_api_key === "***set***";
    key.required = !hasKey;
    byId("lm-ai-key-hint").textContent = hasKey
      ? "已保存密钥。留空沿用；更换接口地址时须重新输入。"
      : "尚未配置密钥，请输入服务商提供的 API Key（必填）。";
    options(config.ai_model ? [config.ai_model] : [], config.ai_model || "");
    timeout.value = String(config.ai_timeout);
  }

  function describe(error) {
    // Only render fixed server messages and codes from our own settings
    // contract. Never show raw transport errors or upstream response bodies.
    if (error && ["AI_SETTINGS_INVALID", "AI_KEY_REQUIRED_FOR_NEW_URL", "AI_PROVIDER_HTTP_ERROR",
        "AI_PROVIDER_UNREACHABLE", "AI_PROVIDER_TIMEOUT", "AI_PROVIDER_INVALID_RESPONSE"].includes(error.code)) {
      const message = error.message || "请检查接口地址、密钥和模型。";
      return key.value ? message.split(key.value).join("[已隐藏]") : message;
    }
    if (error && (error.status === 401 || error.status === 403)) return "请使用系统管理员账号重新登录后再试。";
    return "未收到可用的结果。请检查网络连接后重试。";
  }

  function lock(value) {
    busy = value;
    fields.disabled = busy || !loaded;
    form.setAttribute("aria-busy", String(value));
  }

  async function load() {
    if (loaded || busy) return;  // Keep an unsaved draft when changing tabs.
    lock(true);
    retry.hidden = true;
    status.textContent = "正在读取全局配置…";
    try {
      fill(await LMApi.aiGetSettings());
      loaded = true;
      status.textContent = "";
    } catch (error) {
      status.textContent = "读取配置失败：" + describe(error);
      retry.hidden = false;
    } finally { lock(false); }
  }

  async function run(action) {
    if (!loaded || busy) return;
    const model = (picker.value || manual.value).trim();
    if (action !== "models" && !picker.value) {
      manual.setCustomValidity(model ? "" : "请填写模型 ID，或从接口列表选择模型。");
    }
    for (const input of [base, key, ...(action !== "models" && !picker.value ? [manual] : []), timeout]) {
      if (!input.checkValidity()) {
        const details = input.closest("details");
        if (details) details.open = true;
        input.reportValidity();
        input.focus();
        return;
      }
    }
    const draft = { ai_api_base: base.value.trim(), ai_timeout: Number(timeout.value) };
    if (key.value) draft.ai_api_key = key.value;
    if (action !== "models") draft.ai_model = model;
    lock(true);
    const pending = { models: "正在获取模型列表…", test: "正在测试模型回复…", save: "正在保存全局配置…" };
    status.textContent = pending[action];
    try {
      if (action === "models") {
        const { models } = await LMApi.aiListModels(draft);
        options(models, model);
        status.textContent = models.length
          ? "获取到 " + models.length + " 个模型。请选择模型，或手动输入其他 ID。"
          : "接口未返回可选模型。可以手动输入模型 ID，再点击测试。";
      } else if (action === "test") {
        const result = await LMApi.aiTestModel(draft);
        status.textContent = "测试通过，模型已响应（" + result.elapsed_ms + " 毫秒）。测试不会保存修改。";
      } else {
        fill(await LMApi.aiPutSettings(draft));
        status.textContent = "全局 AI 配置已保存。";
      }
    } catch (error) {
      const prefix = { models: "获取模型列表失败：", test: "模型测试失败：", save: "保存失败：" };
      status.textContent = prefix[action] + describe(error) + (action === "models" ? " 也可以手动输入模型 ID。" : "");
    } finally { lock(false); }
  }

  retry.addEventListener("click", load);
  picker.addEventListener("change", () => { syncManual(); status.textContent = ""; });
  manual.addEventListener("input", () => manual.setCustomValidity(""));
  form.addEventListener("input", () => { status.textContent = ""; });
  for (const input of [base, key]) {
    input.addEventListener("input", () => { if (picker.options.length > 1) options([], picker.value || manual.value); });
  }
  byId("lm-ai-models").addEventListener("click", () => run("models"));
  byId("lm-ai-test").addEventListener("click", () => run("test"));
  form.addEventListener("submit", (event) => { event.preventDefault(); run("save"); });
  window.LMAdminAI = { load };
})();
