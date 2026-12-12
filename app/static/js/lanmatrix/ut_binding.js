/* Project binding draft. Manifest semantics are validated by the server. */
(function (window, document) {
  "use strict";
  var structuredClone = window.structuredClone || Blob.constructor("return structuredClone")();
  var root = document.querySelector(".lm-ut-binding");
  if (!root) return;
  var pid = Number(root.dataset.project);
  var KEYS = ["max_repair_rounds",
    "stub_mode", "stub_max_rounds", "function_step_limit", "budget_stop_observations", "host_clang", "host_llvm_cov", "host_llvm_profdata", "host_profile_runtime"];
  var DEFAULTS = { stub_mode: "deterministic", stub_max_rounds: 2,
    host_clang: "clang", host_llvm_cov: "llvm-cov", host_llvm_profdata: "llvm-profdata", max_repair_rounds: 5 };
  var RELATIONAL_MODES = ["none", "opposite_truth", "both"];
  var POLICY_V1 = ["boundary_adjacent", "c1", "mcdc", "arithmetic", "combination_group"];
  var POLICY_BOOL = [
    "equality_adjacent", "switch_adjacent", "assignment_adjacent",
    "c1", "mcdc", "arithmetic", "elseif_priority", "combination_group",
  ];
  var POLICY_V2_ONLY = ["equality_adjacent", "relational_adjacent", "switch_adjacent", "assignment_adjacent", "elseif_priority"];
  var POLICY = [
    "equality_adjacent", "relational_adjacent", "switch_adjacent", "assignment_adjacent",
    "c1", "mcdc", "arithmetic", "elseif_priority", "combination_group",
  ];
  var CONTRACT_FLAG = "execution_contract.const_volatile_single_invocation_stable";
  var FIELDS = ["project.id", "build.profile", "build.exclude_directories", CONTRACT_FLAG]
    .concat(POLICY.map(function (key) { return "test_policy." + key; }));
  var LINES = ["build.exclude_directories"];
  // Groups whose document carries a schema version next to the form-owned keys.
  var VERSIONED = { test_policy: "2", execution_contract: "1" };
  var LIMIT = 256 * 1024;
  var draft = {}, snapshots = {}, savedConfig = null, savedState = "", rawSnapshot = "";
  var busy = true, loaded = false;
  var choices = null;
  var suggestion = null;
  var policyTemplates = [];
  var rulePreviewKey = "";
  function $(id) { return document.getElementById(id); }
  function field(path) { return $("ut-m-" + path.replace(".", "-")); }
  function object(value) { return value !== null && typeof value === "object" && !Array.isArray(value); }
  function own(obj, key) { return obj != null && Object.hasOwn(obj, key); }
  function get(path) {
    var parts = path.split(".");
    return object(draft[parts[0]]) && own(draft[parts[0]], parts[1]) ? draft[parts[0]][parts[1]] : undefined;
  }
  function isV1Policy(policy) {
    return object(policy) && policy.version === "1";
  }
  function validPolicyObject(policy) {
    if (!object(policy)) return false;
    if (policy.version === "1") {
      return POLICY_V1.every(function (key) { return typeof policy[key] === "boolean"; }) &&
        !(policy.combination_group && !policy.mcdc);
    }
    if (policy.version === "2") {
      return POLICY_BOOL.every(function (key) { return typeof policy[key] === "boolean"; }) &&
        RELATIONAL_MODES.indexOf(policy.relational_adjacent) >= 0 &&
        !(policy.combination_group && !policy.mcdc);
    }
    return false;
  }
  function effectivePolicyValue(policy, key) {
    if (!object(policy)) return undefined;
    if (policy.version === "1") {
      var adj = typeof policy.boundary_adjacent === "boolean" ? policy.boundary_adjacent : undefined;
      if (key === "equality_adjacent" || key === "switch_adjacent" || key === "assignment_adjacent") return adj;
      if (key === "relational_adjacent") return adj === undefined ? undefined : (adj ? "both" : "none");
      if (key === "elseif_priority") return false;
    }
    return own(policy, key) ? policy[key] : undefined;
  }
  function defaultPolicyV2() {
    return {
      version: "2",
      equality_adjacent: false,
      relational_adjacent: "none",
      switch_adjacent: false,
      assignment_adjacent: false,
      c1: false,
      mcdc: false,
      arithmetic: false,
      elseif_priority: false,
      combination_group: false,
    };
  }
  function upgradePolicyToV2(policy) {
    var expanded = {};
    POLICY.forEach(function (key) {
      var value = effectivePolicyValue(policy, key);
      if (value !== undefined) expanded[key] = value;
    });
    delete policy.boundary_adjacent;
    policy.version = "2";
    POLICY.forEach(function (key) {
      if (own(expanded, key)) policy[key] = expanded[key];
    });
  }
  function configValue(key) {
    var node = $("ut-c-" + key);
    return key === "stub_mode" ? (node.checked ? "llm" : "deterministic") : node.value;
  }
  function formValue(path) { return kind(path) === "boolean" ? field(path).checked : field(path).value; }
  function state() { return JSON.stringify([$("ut-manifest-json").value, KEYS.map(configValue)]); }
  function changed() {
    var dirty = loaded && state() !== savedState;
    var saved = loaded && !!(savedConfig && savedConfig.manifest_document);
    $("ut-draft-state").textContent = !loaded ? "正在加载…" : !LMUt.can("configure") ? "只读" : dirty ? "有未保存的更改" :
      saved ? "已保存" : savedConfig && savedConfig.manifest_error ? "清单无效" : "尚未绑定";
    $("ut-draft-state").classList.toggle("is-dirty", dirty);
    $("ut-draft-state").classList.toggle("is-saved", saved && !dirty && LMUt.can("configure"));
    $("ut-draft-state").classList.toggle("is-unbound", loaded && !saved && !dirty);
    $("ut-open-targets").hidden = !loaded || dirty || LMUt.bindingGaps(savedConfig).length > 0;
    $("ut-config-reset").disabled = busy || !LMUt.can("configure") || !dirty;
    $("ut-config-reset").hidden = !LMUt.can("configure") || !dirty;
    $("ut-manifest-validation").textContent = "";
    if (loaded) {
      var active = [];
      if (formValue("build.profile") && formValue("build.profile") !== "default") active.push("编译：" + formValue("build.profile"));
      if (formValue("build.exclude_directories")) active.push("已排除目录");
      if (formValue(CONTRACT_FLAG)) active.push("单次调用读值稳定");
      if (configValue("stub_mode") === "llm") active.push("模型 Stub 候选");
      if (configValue("max_repair_rounds") !== String(DEFAULTS.max_repair_rounds)) active.push("补用例上限 " + configValue("max_repair_rounds"));
      if (configValue("function_step_limit") || configValue("budget_stop_observations")) active.push("自定义生成预算");
      if (KEYS.some(function (key) {
        return key.startsWith("host_") && configValue(key) !== (DEFAULTS[key] || "");
      })) active.push("自定义工具路径");
      $("ut-advanced-summary").textContent = active.length ? active.join(" · ") : "编译、预算、模型辅助与清单 JSON";
    }
    renderRuleCatalog();
  }
  function ruleActivation(activation, policy, execution, defaults) {
    var unknown = ["未知", "未记录"];
    if (!object(activation)) return unknown;
    if (activation.kind === "always") return ["固定生效", ""];
    function policyValue(key) {
      if (object(policy) && (policy.version === "1" || policy.version === "2"))
        return effectivePolicyValue(policy, key);
    }
    var value, source = "";
    switch (activation.kind) {
      case "test_policy_bool":
        value = policyValue(activation.field);
        break;
      case "test_policy_any_bool":
        if (!Array.isArray(activation.fields) || !activation.fields.length) return unknown;
        var values = activation.fields.map(policyValue);
        value = values.includes(true) ? true : values.every(function (item) { return item === false; }) ? false : undefined;
        break;
      case "test_policy_enum":
        var mode = policyValue(activation.field);
        var selected = own(activation.modes, mode) && activation.modes[mode];
        if (!object(selected) || typeof selected.active !== "boolean")
          return ["未知", typeof mode === "string" ? mode : "未记录"];
        return [selected.active ? "已启用" : "已关闭", [selected.label, selected.summary].filter(Boolean).join(" · ")];
      case "execution_contract_bool":
        if (object(execution) && execution.version === "1" && own(execution, activation.field))
          value = execution[activation.field];
        else if (execution === undefined || (object(execution) && execution.version === "1")) {
          value = own(defaults, activation.field) ? defaults[activation.field] : undefined;
          if (typeof value === "boolean") source = "目录默认 · ";
        }
        break;
    }
    return typeof value === "boolean"
      ? [value ? "已启用" : "已关闭", source + ((value ? activation.when_enabled : activation.when_disabled) || "")]
      : unknown;
  }
  function renderRuleCatalog() {
    if (!loaded) return;
    var catalog = choices && choices.universal_test_rules_catalog;
    var validJson = $("ut-manifest-json").value === rawSnapshot;
    var policy = validJson ? draft.test_policy : undefined;
    var execution = validJson ? draft.execution_contract : undefined;
    var key = JSON.stringify({ choices: !!choices, validJson, policy, execution });
    if (key === rulePreviewKey) return;
    rulePreviewKey = key;
    var status = $("ut-rule-catalog-status"), list = $("ut-rule-catalog");
    var summary = "无法读取底层规则目录";
    list.replaceChildren();
    if (choices && !own(choices, "universal_test_rules_catalog")) {
      summary = "当前 ut-agent 未下发底层规则目录";
    } else if (object(catalog) && catalog.contract === "ut-agent.universal-test-rules-catalog/1" && Array.isArray(catalog.rules)) {
      var counts = { "固定生效": 0, "已启用": 0, "已关闭": 0, "未知": 0 };
      function append(parent, tag, text) {
        var node = document.createElement(tag);
        node.textContent = text;
        parent.appendChild(node);
        return node;
      }
      catalog.rules.filter(object).forEach(function (rule) {
        var section = own(catalog.policy_sections, rule.policy_section) && catalog.policy_sections[rule.policy_section];
        var defaults = object(rule.defaults) ? rule.defaults : section;
        var [state, detail] = ruleActivation(
          rule.activation, policy, validJson ? execution : null, defaults);
        counts[state] += 1;
        var item = append(list, "div", "");
        append(item, "dt", (rule.title || rule.id || "未记录") + " · " + state);
        var body = append(item, "dd", "");
        if (rule.description) append(body, "p", rule.description);
        if (detail) append(body, "p", detail);
        var label = own(catalog.rule_id_labels, rule.rule_id) && catalog.rule_id_labels[rule.rule_id];
        var facts = [rule.policy_section, rule.role, rule.rule_id, label]
          .concat(Array.isArray(rule.obligation_kinds) ? rule.obligation_kinds : []).filter(Boolean);
        if (facts.length) append(body, "code", facts.join(" · "));
        if (object(defaults)) append(body, "p", "目录默认 " + JSON.stringify(defaults));
      });
      summary = [catalog.rules_ref || "规则版本未记录"].concat(
        Object.keys(counts).filter(function (state) { return state !== "未知" || counts[state]; })
          .map(function (state) { return state + " " + counts[state] + " 项"; })
      ).join(" · ");
      if (!validJson) summary += " · 清单 JSON 无效，待确认开关未记录";
    }
    if (status.textContent !== summary) status.textContent = summary;
  }
  function clearError() {
    $("ut-binding-error").hidden = true;
    FIELDS.forEach(function (p) { field(p).removeAttribute("aria-invalid"); });
    ["ut-manifest-json", "ut-m-build-abi", "ut-source-file"].concat(KEYS.map(function (key) {
      return "ut-c-" + key;
    })).forEach(function (id) { $(id).removeAttribute("aria-invalid"); });
  }
  function fail(message, node, focus) {
    var box = $("ut-binding-error");
    box.textContent = message;
    box.hidden = false;
    if (node) {
      node.setAttribute("aria-invalid", "true");
      for (var parent = node.parentElement; parent; parent = parent.parentElement) {
        if (parent.tagName === "DETAILS") parent.open = true;
      }
    }
    if (focus !== false) (node || box).focus();
  }
  function error(message, node) { var e = new Error(message); e.node = node; return e; }
  function parseDocument(raw) {
    var text = raw.replace(/^\uFEFF/, ""), parsed = JSON.parse(text);
    function decimal(token) {
      var parts = token.toLowerCase().split("e"), negative = parts[0][0] === "-";
      var mantissa = negative ? parts[0].slice(1) : parts[0], digits = mantissa.replace(".", "").replace(/^0+/, "");
      if (!digits) return negative ? "-0" : "0";
      var fraction = mantissa.indexOf(".") < 0 ? 0 : mantissa.length - mantissa.indexOf(".") - 1;
      var trailing = digits.length - digits.replace(/0+$/, "").length;
      return (negative ? "-" : "") + digits.slice(0, digits.length - trailing) + "e" + (Number(parts[1] || 0) - fraction + trailing);
    }
    // The JSON parser validates syntax; this scanner only checks numeric
    // tokens outside quoted strings before replacing the current draft.
    var tokens = /"(?:\\.|[^"\\])*"|(-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?)/g, match;
    while ((match = tokens.exec(text))) {
      if (!match[1]) continue;
      var value = Number(match[1]);
      if (!Number.isFinite(value) || (Number.isInteger(value) && !Number.isSafeInteger(value)) || decimal(match[1]) !== decimal(String(value)))
        throw new Error("清单包含无法在浏览器中精确保留的数值，请保留原文件并通过原路径绑定。");
    }
    return parsed;
  }
  function acceptChoices(value) {
    if (!object(value) || value.contract !== "ut-agent.configuration-options/2")
      throw new Error("工具未提供可用的项目配置目录，请升级配套 ut-agent 后刷新。");
    ["build_profiles", "pointer_sizes"].forEach(function (key) {
      var ids = new Set();
      if (!Array.isArray(value[key]) || !value[key].length)
        throw new Error("项目配置目录不完整，请检查 ut-agent 后刷新。");
      value[key].forEach(function (item) {
        if (!object(item) || typeof item.id !== "string" || !item.id.trim() ||
            typeof item.label !== "string" || !item.label.trim() || ids.has(item.id))
          throw new Error("项目配置目录含有无效选项，请检查 ut-agent 后刷新。");
        if (key === "pointer_sizes" && item.pointer_size !== null &&
            !(Number.isInteger(item.pointer_size) && item.pointer_size > 0))
          throw new Error("项目配置目录含有无效指针宽度，请检查 ut-agent 后刷新。");
        ids.add(item.id);
      });
    });
    choices = value;
    var templates = value.test_requirement_templates;
    var ids = new Set();
    if (Array.isArray(templates)) policyTemplates = templates.filter(function (item) {
      if (!object(item) || typeof item.id !== "string" || !item.id.trim() || ids.has(item.id) ||
          typeof item.label !== "string" || !item.label.trim() || !object(item.test_policy) ||
          !validPolicyObject(item.test_policy)) return false;
      ids.add(item.id);
      return true;
    });
    var select = $("ut-policy-template");
    [{ id: "", label: "手动选择" }].concat(policyTemplates).forEach(function (item) {
      var option = document.createElement("option");
      option.value = item.id;
      option.textContent = item.label;
      select.appendChild(option);
    });
    $("ut-policy-template-field").hidden = !policyTemplates.length;
  }
  function pointerItem(id) {
    return choices && choices.pointer_sizes.find(function (item) { return item.id === id; });
  }
  function renderSelect(path, items, emptyLabel) {
    var select = field(path), current = get(path);
    select.replaceChildren();
    function option(value, label, unavailable) {
      var node = document.createElement("option");
      node.value = value; node.textContent = label; node.disabled = !!unavailable;
      select.appendChild(node);
    }
    if (!items.some(function (item) { return item.id === "default"; })) option("", emptyLabel);
    items.forEach(function (item) {
      var label = path === "build.profile" && item.id === "default" ? "默认编译上下文" : item.label;
      if (path === "build.profile" && Number.isInteger(item.pointer_size) && item.pointer_size > 0)
        label += " · 记录了 " + item.pointer_size * 8 + " 位指针";
      option(item.id, label);
    });
    if (typeof current === "string" && current && !items.some(function (item) { return item.id === current; }))
      option(current, "当前配置未在本机目录中：" + current, true);
  }
  function abiSelection() {
    var abi = object(draft.build) && object(draft.build.abi) ? draft.build.abi : null;
    if (abi && own(abi, "pointer_size")) {
      var match = choices && choices.pointer_sizes.find(function (item) { return item.pointer_size === abi.pointer_size; });
      return match ? match.id : "custom";
    }
    return typeof get("build.profile") === "string" && get("build.profile") ? "legacy" : "";
  }
  function renderAbi() {
    var select = $("ut-m-build-abi"), current = abiSelection();
    select.replaceChildren();
    function option(value, label, unavailable) {
      var node = document.createElement("option");
      node.value = value; node.textContent = label; node.disabled = !!unavailable;
      select.appendChild(node);
    }
    option("", "请选择指针宽度");
    if (current === "legacy") option("legacy", "尚未单独声明（沿用编译兼容配置）");
    var widthLabels = { undeclared: "不声明指针宽度（仅无指针函数）", "32": "32 位指针", "64": "64 位指针" };
    (choices ? choices.pointer_sizes : []).forEach(function (item) {
      var label = widthLabels[item.id] || item.label;
      if (Number.isInteger(item.pointer_size) && item.pointer_size > 0 && !widthLabels[item.id])
        label += " · 只声明指针宽度";
      option(item.id, label);
    });
    if (current === "custom") option("custom", "当前指针宽度不在本机目录中：" + draft.build.abi.pointer_size, true);
    select.value = current;
  }
  function configurationDetails() {
    var build = choices && choices.build_profiles.find(function (item) { return item.id === get("build.profile"); });
    var abiValue = $("ut-m-build-abi").value, abi = pointerItem(abiValue);
    var abiText = "按目标平台选择 32 位或 64 位。仅无指针函数可选择不声明。";
    if (abiValue === "legacy")
      abiText = "尚未单独声明指针宽度，保存时会沿用当前编译兼容配置。需要通用声明时，请改为 32 位、64 位或不声明。";
    else if (abi && Number.isInteger(abi.pointer_size))
      abiText = "指针宽度：" + abi.pointer_size * 8 + " 位。只声明指针宽度，不证明结构体布局、端序或其他整数宽度。" +
        (build && build.pointer_size === abi.pointer_size && build.id !== "default" ? " 当前编译器兼容配置与该宽度一致，将保留该配置已记录的 ABI 属性。" : "");
    else if (abi)
      abiText = "已明确不声明指针宽度。涉及指针的函数仍会被阻断。";
    else if (abiValue === "custom")
      abiText = "当前指针宽度不在本机目录中，已保留原值。";
    $("ut-build-abi-description").textContent = abiText;
    $("ut-abi-details").hidden = !abi || !abi.description;
    $("ut-abi-reference").textContent = abi && abi.description || "";
    $("ut-build-profile-description").textContent = build ? (build.description || "") :
      get("build.profile") ? "当前编译器兼容配置不在本机目录中，已保留原值。" : "使用默认编译上下文，不附加特定编译器兼容项。";
  }
  function kind(p) {
    if (LINES.indexOf(p) >= 0) return "lines";
    if (p === "test_policy.relational_adjacent") return "select";
    if (p === CONTRACT_FLAG || p.indexOf("test_policy.") === 0) return "boolean";
    return "string";
  }
  function display(p, value) {
    var k = kind(p);
    if (k === "lines") return Array.isArray(value) ? value.join("\n") : "";
    if (p === "build.profile" && value === undefined && choices &&
        choices.build_profiles.some(function (item) { return item.id === "default"; })) return "default";
    return typeof value === "string" ? value : "";
  }
  function convert(p, value) {
    if (kind(p) === "lines") return value.split(/\r?\n/).map(function (v) { return v.trim(); }).filter(Boolean);
    return value;
  }
  function ensure(container, key) {
    if (!own(container, key)) Object.defineProperty(container, key, { value: VERSIONED[key] ? { version: VERSIONED[key] } : {}, writable: true, enumerable: true, configurable: true });
    return container[key];
  }
  function legacyFields() {
    var found = [];
    if (own(draft, "baseline")) found.push("baseline");
    if (object(draft.rules) && own(draft.rules, "project_pack") && draft.rules.project_pack !== null) found.push("rules.project_pack");
    if (object(draft.profile) && own(draft.profile, "mcdc_enabled")) found.push("profile.mcdc_enabled");
    if (object(draft.test_policy) && draft.test_policy.version !== "1" && draft.test_policy.version !== "2")
      found.push("test_policy.version（须为 1 或 2）");
    return found;
  }
  function legacyView() {
    var found = legacyFields();
    $("ut-legacy-fields").hidden = !found.length;
    $("ut-legacy-list").textContent = found.join("、");
  }
  function renderFields() {
    renderAbi();
    renderSelect("build.profile", choices ? choices.build_profiles : [], "默认编译上下文");
    FIELDS.forEach(function (p) {
      var node = field(p);
      var value = p.indexOf("test_policy.") === 0 ? effectivePolicyValue(draft.test_policy, p.slice("test_policy.".length)) : get(p);
      if (kind(p) === "boolean") {
        node.checked = value === true;
        node.indeterminate = p.indexOf("test_policy.") === 0 && typeof value !== "boolean";
      } else if (kind(p) === "select") {
        node.value = RELATIONAL_MODES.indexOf(value) >= 0 ? value : "";
      } else node.value = display(p, value);
      snapshots[p] = formValue(p);
    });
    legacyView();
    policyView();
    configurationDetails();
  }
  function policyView() {
    var combination = field("test_policy.combination_group"), mcdc = field("test_policy.mcdc").checked;
    combination.parentElement.hidden = !mcdc && !combination.checked && !combination.indeterminate;
    combination.disabled = busy || !LMUt.can("configure") || (!mcdc && !combination.indeterminate);
    $("ut-policy-combination-hint").textContent = combination.indeterminate && !mcdc ?
      "此项尚未明确；点击确认不启用，或先启用 MC/DC。" : "仅改变同组用例的呈现方式；需启用 MC/DC。";
    var select = $("ut-policy-template");
    var template = policyTemplates.find(function (item) { return item.id === select.value; });
    if (template && (!object(draft.test_policy) || draft.test_policy.version !== template.test_policy.version ||
        !POLICY.every(function (key) { return effectivePolicyValue(draft.test_policy, key) === effectivePolicyValue(template.test_policy, key); }))) {
      select.value = "";
      template = null;
    }
    select.disabled = busy || !LMUt.can("configure") || !policyTemplates.length;
    var note = $("ut-policy-template-note");
    note.textContent = template && typeof template.boundary_note === "string" ? template.boundary_note : "";
    note.hidden = !note.textContent;
  }
  function renderRaw() {
    rawSnapshot = JSON.stringify(draft, null, 2);
    $("ut-manifest-json").value = rawSnapshot;
  }
  function parseRaw() {
    var raw = $("ut-manifest-json").value;
    if (raw === rawSnapshot) return;
    var parsed;
    try { parsed = parseDocument(raw); }
    catch (e) { throw error("清单 JSON 格式无效：" + e.message, $("ut-manifest-json")); }
    if (!object(parsed)) throw error("清单 JSON 必须是对象。", $("ut-manifest-json"));
    draft = parsed;
    rawSnapshot = raw;
  }
  function applyAbi() {
    var value = $("ut-m-build-abi").value;
    if (value === "legacy" || value === "custom") return;
    if (!value) {
      if (object(draft.build) && own(draft.build, "abi")) delete draft.build.abi;
      return;
    }
    var item = pointerItem(value);
    if (!item) throw error("请选择目标 ABI 的指针宽度。", $("ut-m-build-abi"));
    if (!object(draft.build)) draft.build = {};
    draft.build.abi = { pointer_size: item.pointer_size };
  }
  // Only changed fields are projected, preserving unknown keys, explicit nulls and absence.
  function syncForm(refreshFields) {
    var edits = FIELDS.filter(function (p) { return formValue(p) !== snapshots[p]; })
      .map(function (p) {
        if (kind(p) === "boolean") return [p, field(p).checked];
        var value = field(p).value.trim();
        return [p, value ? convert(p, value) : null];
      });
    parseRaw();
    function group(name) {
      if (own(draft, name) && !object(draft[name]))
        throw error(name + " 必须是对象。请导入格式正确的清单，或在完整 JSON 中修正。", $("ut-manifest-json"));
      return name;
    }
    edits.forEach(function (edit) {
      var parts = edit[0].split("."), name = group(parts[0]), key = parts[1];
      if (name === "test_policy" && isV1Policy(draft.test_policy) && POLICY_V2_ONLY.indexOf(key) >= 0) {
        upgradePolicyToV2(draft.test_policy);
      }
      if (edit[1] === null) {
        if (own(draft, name)) {
          delete draft[name][key];
          var rest = Object.keys(draft[name]);
          // An execution contract with only its version declares nothing; omission means off.
          if (!rest.length || (name === "execution_contract" && rest.length === 1 && rest[0] === "version")) delete draft[name];
        }
      } else {
        ensure(draft, name)[key] = edit[1];
      }
    });
    applyAbi();
    if (refreshFields !== false) renderFields();
    else {
      FIELDS.forEach(function (p) { snapshots[p] = formValue(p); });
      legacyView();
    }
    renderRaw();
    policyView();
    configurationDetails();
  }
  function required() {
    if (!choices) throw error("可选配置尚未加载，请检查 ut-agent 后刷新页面。", $("ut-m-build-abi"));
    if (typeof get("project.id") !== "string" || !get("project.id").trim()) throw error("请填写项目标识。", field("project.id"));
    if (legacyFields().length)
      throw error("清单含有已不再支持的旧版字段。请点击「移除旧版字段」，再逐项确认测试要求。", $("ut-legacy-remove"));
    var abiValue = $("ut-m-build-abi").value, abi = pointerItem(abiValue);
    var profile = choices.build_profiles.find(function (item) { return item.id === get("build.profile"); });
    if (abiValue === "legacy") {
      if (typeof get("build.profile") !== "string" || !get("build.profile").trim())
        throw error("请选择目标 ABI 的指针宽度。", $("ut-m-build-abi"));
    } else if (!abi) {
      throw error("请选择目标 ABI 的指针宽度。32 位或 64 位只声明指针宽度；仅无指针函数可以选择不声明。", $("ut-m-build-abi"));
    } else if (profile && profile.pointer_size != null && profile.pointer_size !== abi.pointer_size) {
      throw error("指针宽度与编译器兼容配置不一致。请改成相同宽度，或改用默认编译上下文。", $("ut-m-build-abi"));
    }
    if (isV1Policy(draft.test_policy)) {
      POLICY_V1.forEach(function (key) {
        if (typeof get("test_policy." + key) !== "boolean") {
          var target = key === "boundary_adjacent" ? "equality_adjacent" : key;
          throw error("存在未声明或无效的测试要求，请勾选或取消该项后保存。", field("test_policy." + target));
        }
      });
    } else {
      POLICY_BOOL.forEach(function (key) {
        if (typeof get("test_policy." + key) !== "boolean")
          throw error("存在未声明或无效的测试要求，请勾选或取消该项后保存。", field("test_policy." + key));
      });
      if (RELATIONAL_MODES.indexOf(get("test_policy.relational_adjacent")) < 0)
        throw error("请选择大小比较相邻值模式。", field("test_policy.relational_adjacent"));
    }
    if (get("test_policy.combination_group") && !get("test_policy.mcdc"))
      throw error("「組合せ」呈现需要启用 MC/DC。", field("test_policy.mcdc"));
  }
  var systemAdmin = false;
  function editablePaths() {
    var profile = savedConfig && savedConfig.toolchain_profile;
    return systemAdmin && (!profile || profile === "default" || profile === "custom");
  }
  function lock(locked) {
    busy = locked;
    var readonly = !LMUt.can("configure");
    var llm = $("ut-c-stub_mode").checked;
    $("ut-stub-llm-controls").hidden = !llm;
    KEYS.forEach(function (k) {
      $("ut-c-" + k).disabled = locked || readonly ||
        (k.startsWith("host_") && !editablePaths()) ||
        (!llm && k === "stub_max_rounds");
    });
    FIELDS.forEach(function (p) { field(p).disabled = locked || readonly ||
      (!choices && p === "build.profile"); });
    $("ut-m-build-abi").disabled = locked || readonly || !choices;
    $("ut-legacy-remove").disabled = locked || readonly;
    $("ut-manifest-json").readOnly = readonly;
    $("ut-manifest-json").disabled = locked;
    ["ut-config-save", "ut-manifest-import", "ut-manifest-file", "ut-manifest-validate"].forEach(function (id) {
      $(id).disabled = locked || readonly || (!choices && (id === "ut-config-save" || id === "ut-manifest-validate"));
    });
    $("ut-manifest-export").disabled = locked;
    $("ut-budget-fill").disabled = locked || readonly || suggestion === null;
    ["ut-source-file", "ut-index-file", "ut-source-upload"].forEach(function (id) {
      $(id).disabled = locked || readonly;
    });
    policyView();
    changed();
  }
  function populate(c) {
    c = c || {};
    $("ut-host-hint").textContent = !systemAdmin ? "只有系统管理员可以修改工具路径。" :
      editablePaths() ? "默认使用服务器命令。安装在其他位置时可填写完整路径。" : "路径由工具链预设提供，可在「任务与运行」中切换预设。";
    KEYS.forEach(function (k) {
      var value = c[k] != null ? c[k] : DEFAULTS[k] != null ? DEFAULTS[k] : "";
      if (k === "stub_mode") $("ut-c-" + k).checked = value === "llm";
      else $("ut-c-" + k).value = String(value);
    });
    draft = object(c.manifest_document) ? structuredClone(c.manifest_document) : {
      test_policy: defaultPolicyV2()
    };
    $("ut-c-manifest_path").value = c.manifest_path || "";
    $("ut-manifest-sha256").textContent = c.manifest_sha256 || "—";
    renderSource(c);
    renderFields(); renderRaw(); clearError();
    loaded = true; savedState = state(); changed();
    if (c.manifest_error) fail(c.manifest_error, null, false);
  }
  function editable() { return loaded && !busy && LMUt.can("configure"); }
  // The calibration reads finished batches and only ever offers advice. It is
  // shown here and copied into the form on an explicit click; this script
  // never saves, and a saved value still only reaches batches created later.
  function renderBudget(result) {
    var node = $("ut-budget-suggestion"), body = result && result.status === "fulfilled" ? result.value : null;
    suggestion = body && body.state === "OK" && Number.isInteger(body.suggested_step_limit)
      ? body.suggested_step_limit : null;
    if (suggestion === null) {
      node.textContent = body
        ? "样本不足，暂不给出建议：上限需要至少 2 个已结束批次与 3 个未耗尽预算的函数，请先手动填写。"
        : "无法读取历史批次样本，请手动填写上限。";
    } else {
      node.textContent = "历史样本建议 " + suggestion + "（" + body.samples.used_count + " 个函数 / "
        + body.samples.batches.length + " 个批次，每义务约 " + body.coefficient.steps_per_obligation
        + " 步 × 安全系数 " + body.coefficient.safety_factor + "）。需手动填入，保存后仅对新建批次生效。";
    }
    $("ut-budget-fill").hidden = !LMUt.can("configure") || suggestion === null;
    $("ut-budget-fill").disabled = !editable() || suggestion === null;
  }
  $("ut-budget-fill").addEventListener("click", function () {
    if (!editable() || suggestion === null) return;
    clearError();
    var input = $("ut-c-function_step_limit");
    input.value = String(suggestion);
    // Reuse the input's own listener so dirty tracking and saving behave exactly
    // as if the operator typed the number.
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
  KEYS.forEach(function (k) {
    ["input", "change"].forEach(function (event) {
      $("ut-c-" + k).addEventListener(event, function () { if (editable()) { lock(false); } });
    });
  });
  function renderSource(c) {
    var gaps = LMUt.bindingGaps(c);
    $("ut-binding-summary").textContent = gaps.length ? "待完成 · " + gaps.join("、") : "清单、源码和函数索引已配置";
    var info = c && c.source_upload;
    var node = $("ut-source-status");
    if (info && (info.source_name || info.index_name)) {
      var parts = [];
      if (info.source_name) parts.push("源码 " + info.source_name + "（" + (info.source_files || 0) + " 个文件）");
      if (info.index_name) parts.push("索引 " + info.index_name);
      node.textContent = "已上传：" + parts.join("，") + "。再次上传会替换对应文件。";
      return;
    }
    if ((c && c.product_root) || (c && c.index_csv)) {
      node.textContent = "当前仍绑定服务器上的源码路径。上传 zip 或索引后，将改用本项目保存的副本。";
      return;
    }
    node.textContent = "上传后立即保存文件，放弃表单更改不会撤销上传。";
  }
  function rememberUploadedPaths(result) {
    savedConfig = Object.assign(savedConfig || {}, result);
    renderSource(savedConfig);
  }
  function showSelectedFile(input) {
    $(input.id + "-name").textContent = input.files[0]?.name || "未选择文件";
  }
  ["ut-source-file", "ut-index-file"].forEach(function (id) {
    $(id).addEventListener("change", function () {
      showSelectedFile(this);
      clearError();
    });
  });
  $("ut-source-upload").addEventListener("click", async function () {
    if (!editable()) return;
    clearError();
    var source = $("ut-source-file").files && $("ut-source-file").files[0];
    var index = $("ut-index-file").files && $("ut-index-file").files[0];
    if (!source && !index) {
      fail("请选择源码压缩包或函数索引 CSV。", $("ut-source-file"));
      return;
    }
    var body = new FormData();
    if (source) body.append("source", source, source.name);
    if (index) body.append("index", index, index.name);
    var result;
    try {
      lock(true);
      result = await LMApi.utUploadSources(pid, body);
      ["ut-source-file", "ut-index-file"].forEach(function (id) {
        $(id).value = "";
        showSelectedFile($(id));
      });
      rememberUploadedPaths(result);
      LMUt.say("源码已上传。");
    } catch (e) {
      fail(e.message, $("ut-source-file"));
    } finally {
      lock(false);
    }
  });
  function edited() {
    if (!editable()) return;
    clearError();
    if (this && this.type === "checkbox") {
      this.indeterminate = false;
      var path = FIELDS.find(function (p) { return field(p) === this; }, this);
      if (path && typeof get(path) !== "boolean") snapshots[path] = null;
      if (path === "test_policy.combination_group" && !field("test_policy.mcdc").checked) this.checked = false;
      if (this === field("test_policy.mcdc") && !this.checked) {
        var combination = field("test_policy.combination_group");
        combination.checked = false;
        combination.indeterminate = false;
        if (typeof get("test_policy.combination_group") !== "boolean") snapshots["test_policy.combination_group"] = null;
      }
    }
    try { syncForm(false); } catch (e) { fail(e.message, e.node); }
    changed();
  }
  FIELDS.map(field).concat([$("ut-m-build-abi")]).forEach(function (node) {
    ["input", "change"].forEach(function (event) { node.addEventListener(event, edited); });
  });
  $("ut-policy-template").addEventListener("change", function () {
    if (!editable()) return;
    var select = this;
    var template = policyTemplates.find(function (item) { return item.id === select.value; });
    if (!template) { policyView(); return; }
    clearError();
    try {
      parseRaw();
      if (own(draft, "test_policy") && !object(draft.test_policy))
        throw error("test_policy 必须是对象。请先在完整 JSON 中修正。", $("ut-manifest-json"));
      draft.test_policy = structuredClone(template.test_policy);
      renderFields();
      renderRaw();
      LMUt.say("已应用测试要求模板：" + template.label);
    } catch (e) {
      select.value = "";
      policyView();
      fail(e.message, e.node);
    }
    changed();
  });
  $("ut-legacy-remove").addEventListener("click", function () {
    if (!editable()) return;
    clearError();
    try {
      syncForm();
      delete draft.baseline;
      if (object(draft.rules)) {
        delete draft.rules.project_pack;
        if (!Object.keys(draft.rules).length) delete draft.rules;
      }
      if (object(draft.profile)) {
        delete draft.profile.mcdc_enabled;
        if (!Object.keys(draft.profile).length) delete draft.profile;
      }
      if (object(draft.test_policy)) draft.test_policy.version = own(draft.test_policy, "boundary_adjacent") ? "1" : "2";
      renderFields(); renderRaw();
      LMUt.say("已移除旧版字段，请逐项确认测试要求后保存。");
    } catch (e) { fail(e.message, e.node); }
    changed();
  });
  $("ut-manifest-json").addEventListener("input", function () {
    if (!editable()) return;
    clearError();
    try { parseRaw(); renderFields(); } catch (e) { fail(e.message, e.node, false); }
    changed();
  });
  $("ut-manifest-import").addEventListener("click", function () { if (editable()) $("ut-manifest-file").click(); });
  $("ut-manifest-file").addEventListener("change", async function () {
    if (!editable()) return;
    var file = this.files && this.files[0];
    if (!file) return;
    clearError();
    try {
      if (!/\.json$/i.test(file.name)) throw error("请选择 .json 清单文件。", $("ut-manifest-import"));
      if (file.size > LIMIT) throw error("清单不能超过 256 KiB。", $("ut-manifest-import"));
      lock(true);
      var bytes = await file.arrayBuffer(), text;
      if (bytes.byteLength > LIMIT) throw error("清单不能超过 256 KiB。", $("ut-manifest-import"));
      try { text = new TextDecoder("utf-8", { fatal: true }).decode(bytes); }
      catch (e) { throw error("清单文件必须使用 UTF-8 编码。", $("ut-manifest-import")); }
      var imported;
      try { imported = parseDocument(text); }
      catch (e) { throw error("清单 JSON 格式无效：" + e.message, $("ut-manifest-import")); }
      if (!object(imported)) throw error("清单 JSON 必须是对象。", $("ut-manifest-import"));
      draft = imported; renderFields(); renderRaw();
      LMUt.say("已导入清单，检查后保存即可生效。");
    } catch (e) { lock(false); fail(e.message, e.node); }
    finally { this.value = ""; lock(false); }
  });
  $("ut-config-reset").addEventListener("click", function () {
    if (!editable()) return;
    populate(savedConfig); lock(false); LMUt.say("已放弃未保存的更改。");
  });
  $("ut-manifest-export").addEventListener("click", function () {
    if (!loaded || busy) return;
    clearError();
    try {
      if (LMUt.can("configure")) syncForm();
      var url = URL.createObjectURL(new Blob([JSON.stringify(draft, null, 2) + "\n"], { type: "application/json;charset=utf-8" }));
      var link = document.createElement("a");
      link.href = url; link.download = "project-manifest-draft.json"; link.click();
      window.setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
      changed();
    } catch (e) { fail(e.message, e.node); }
  });
  $("ut-manifest-validate").addEventListener("click", async function () {
    if (!editable()) return;
    clearError();
    var result;
    try { syncForm(); required(); lock(true); result = await LMApi.utValidateManifest(pid, draft); }
    catch (e) { fail(e.message, e.node); }
    finally { lock(false); }
    if (result) $("ut-manifest-validation").textContent = "清单校验通过，请保存绑定以应用更改。SHA-256：" + result.sha256;
  });
  $("ut-config-save").addEventListener("click", async function () {
    if (!editable()) return;
    clearError();
    try {
      syncForm(); required();
      var values = { manifest_document: draft };
      KEYS.forEach(function (k) {
        if (!k.startsWith("host_") || editablePaths()) values[k] = String(configValue(k)).trim();
      });
      // Empty stays undeclared so ut-agent keeps its own ceiling; a declared
      // number is a plain integer, not a string the server would reject.
      var stepLimit = values.function_step_limit;
      values.function_step_limit = stepLimit === "" ? null : Number(stepLimit);
      if (values.function_step_limit !== null &&
          (!Number.isInteger(values.function_step_limit) || values.function_step_limit < 1 || values.function_step_limit > 1000000000))
        throw error("函数语义步数上限必须是 1 至 1000000000 之间的整数，留空则沿用 ut-agent 默认值。", $("ut-c-function_step_limit"));
      // Empty stays undeclared so ut-agent keeps its own default; a declared count has to be an integer the
      // server and ut-agent both accept.
      var stopObservations = values.budget_stop_observations;
      values.budget_stop_observations = stopObservations === "" ? null : Number(stopObservations);
      if (values.budget_stop_observations !== null &&
          (!Number.isInteger(values.budget_stop_observations) || values.budget_stop_observations < 1 || values.budget_stop_observations > 10))
        throw error("预测早停次数必须是 1 至 10 之间的整数，留空使用 2 次。", $("ut-c-budget_stop_observations"));
      values.max_repair_rounds = Number(values.max_repair_rounds);
      if (values.stub_mode === "llm") {
        values.stub_max_rounds = Number(values.stub_max_rounds);
        if (!Number.isInteger(values.stub_max_rounds) || values.stub_max_rounds < 1 || values.stub_max_rounds > 5)
          throw error("Stub 候选轮数必须是 1 至 5 之间的整数。", $("ut-c-stub_max_rounds"));
      } else {
        delete values.stub_max_rounds;
      }
      if (!Number.isInteger(values.max_repair_rounds) || values.max_repair_rounds < 0 || values.max_repair_rounds > 20)
        throw error("修正上限必须是 0 至 20 之间的整数。", $("ut-c-max_repair_rounds"));
      lock(true);
      var c = await LMApi.utPutConfig(pid, values);
      savedConfig = c || await LMApi.utGetConfig(pid);
      populate(savedConfig); LMUt.say("绑定已保存。");
    } catch (e) { fail(e.message, e.node); }
    finally { lock(false); }
  });
  window.addEventListener("beforeunload", function (event) {
    if (loaded && LMUt.can("configure") && state() !== savedState) { event.preventDefault(); event.returnValue = ""; }
  });
  (window.LMReady || Promise.resolve()).then(async function (user) {
    systemAdmin = !!(user && user.is_system_admin);
    lock(true);
    var results = await Promise.allSettled([LMApi.utGetConfig(pid), LMApi.utManifestOptions(pid), LMApi.utBudgetSuggestion(pid)]);
    if (results[0].status !== "fulfilled") {
      $("ut-draft-state").textContent = "读取失败";
      fail(results[0].reason.message);
      return;
    }
    var optionError;
    try {
      if (results[1].status !== "fulfilled") throw results[1].reason;
      acceptChoices(results[1].value);
    } catch (e) { optionError = e; }
    savedConfig = results[0].value; populate(savedConfig); lock(false); renderBudget(results[2]);
    if (optionError) fail(optionError.message, null, false);
  });
})(window, document);
