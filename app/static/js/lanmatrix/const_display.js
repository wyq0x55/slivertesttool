(function() {
  "use strict";
  const TWO_POW_32 = 4294967296;
  const MAX_LENGTH = 512;
  const MAX_TOKENS = 96;
  const MAX_DEPTH = 32;
  const DEPTH_EXCEEDED = {};
  const TOKEN_RE = /(0[xX][0-9a-fA-F]+)|((?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)|([A-Za-z_][A-Za-z0-9_]*)|(<<|>>|\*\*|\/\/|[()+\-*/%&|^~])/y;
  const LABEL_EXPR_RE = /^([^()（）]+)[(（]([\s\S]+)[)）]$/;
  const OP_PREFIXES = [
    [">=", [">=", "=>", "≥", "≧", "＞＝", "＞="]],
    ["<=", ["<=", "=<", "≤", "≦", "＜＝", "＜="]],
    ["!=", ["!=", "≠", "<>", "＜＞", "！＝", "！="]],
    ["==", ["==", "＝＝", "=", "＝"]],
    [">", [">", "＞"]],
    ["<", ["<", "＜"]]
  ];
  const LO_INF = ["-inf", "-∞", "∞-"];
  const HI_INF = ["inf", "+inf", "∞", "+∞"];
  function trimValue(value) {
    return value == null ? "" : String(value).trim();
  }
  function hardError(message) {
    const err = new Error(message);
    err.__constHard = true;
    return err;
  }
  function normalizeExpr(text) {
    return String(text).normalize("NFKC").replace(/\u2212/g, "-").trim();
  }
  function assertSafeInt(value) {
    if (!Number.isSafeInteger(value)) {
      throw hardError("integer out of safe range");
    }
    return value;
  }
  function splitSafeInt(value) {
    assertSafeInt(value);
    const hi = Math.floor(value / TWO_POW_32);
    const lo = value - hi * TWO_POW_32;
    return [hi, lo];
  }
  function bitwiseAnd(left, right) {
    const a = splitSafeInt(left);
    const b = splitSafeInt(right);
    return assertSafeInt((a[0] & b[0]) * TWO_POW_32 + ((a[1] & b[1]) >>> 0));
  }
  function bitwiseOr(left, right) {
    const a = splitSafeInt(left);
    const b = splitSafeInt(right);
    return assertSafeInt((a[0] | b[0]) * TWO_POW_32 + ((a[1] | b[1]) >>> 0));
  }
  function bitwiseXor(left, right) {
    const a = splitSafeInt(left);
    const b = splitSafeInt(right);
    return assertSafeInt((a[0] ^ b[0]) * TWO_POW_32 + ((a[1] ^ b[1]) >>> 0));
  }
  function bitNot(value) {
    assertSafeInt(value);
    return assertSafeInt(-value - 1);
  }
  function shiftLeft(left, right) {
    assertSafeInt(left);
    assertSafeInt(right);
    if (right < 0 || right > 4096) throw hardError("shift out of range");
    if (left === 0) return 0;
    if (right > 53) throw hardError("shift out of range");
    return assertSafeInt(left * 2 ** right);
  }
  function shiftRight(left, right) {
    assertSafeInt(left);
    assertSafeInt(right);
    if (right < 0) throw hardError("shift out of range");
    if (right > 53) return left >= 0 ? 0 : -1;
    return assertSafeInt(Math.floor(left / 2 ** right));
  }
  function finiteResult(value) {
    if (!Number.isFinite(value)) throw hardError("non-finite result");
    return value;
  }
  function powerValue(left, right) {
    if (!Number.isFinite(left) || !Number.isFinite(right)) {
      throw hardError("non-finite operand");
    }
    if (Math.abs(left) > 1 && right > 0 && Math.log2(Math.abs(left)) * right > 1024) {
      throw hardError("exponent out of range");
    }
    return finiteResult(left ** right);
  }
  function numberText(value) {
    if (!Number.isFinite(value)) throw new Error("non-finite result");
    if (Object.is(value, -0)) return "0";
    if (Number.isInteger(value)) return String(value);
    return String(Number(value.toPrecision(15)));
  }
  function parseNumber(text) {
    const value = /^0[xX]/.test(text) ? Number.parseInt(text, 16) : Number(text);
    if (!Number.isFinite(value)) throw hardError("invalid number");
    return value;
  }
  function tokenize(source) {
    const tokens = [];
    let pos = 0;
    while (pos < source.length) {
      while (pos < source.length && /\s/.test(source.charAt(pos))) pos++;
      if (pos >= source.length) break;
      TOKEN_RE.lastIndex = pos;
      const match = TOKEN_RE.exec(source);
      if (!match) throw new Error("unsupported expression");
      let token;
      if (match[1] !== void 0) token = { kind: "number", text: match[1] };
      else if (match[2] !== void 0) token = { kind: "number", text: match[2] };
      else if (match[3] !== void 0) token = { kind: "name", text: match[3] };
      else token = { kind: match[4], text: match[4] };
      tokens.push(token);
      if (tokens.length > MAX_TOKENS) throw new Error("expression too long");
      pos = TOKEN_RE.lastIndex;
    }
    if (tokens.length === 0) throw new Error("empty expression");
    return tokens;
  }
  function evaluateExpression(text, lookup) {
    const source = normalizeExpr(text);
    if (!source || source.length > MAX_LENGTH) throw new Error("unsupported expression");
    const tokens = tokenize(source);
    let index = 0;
    let depth = 0;
    const peek = () => index < tokens.length ? tokens[index].kind : "";
    const take = (kind) => {
      if (peek() !== kind) throw new Error("unexpected token");
      return tokens[index++].text;
    };
    const applyBinary = (left, right, op) => {
      let value;
      switch (op) {
        case "+":
          value = finiteResult(left.value + right.value);
          break;
        case "-":
          value = finiteResult(left.value - right.value);
          break;
        case "*":
          value = finiteResult(left.value * right.value);
          break;
        case "/":
          if (right.value === 0) throw hardError("division by zero");
          value = finiteResult(left.value / right.value);
          break;
        case "//":
          if (right.value === 0) throw hardError("division by zero");
          value = finiteResult(Math.floor(left.value / right.value));
          break;
        case "%":
          if (right.value === 0) throw hardError("division by zero");
          value = finiteResult(left.value - Math.floor(left.value / right.value) * right.value);
          break;
        case "**":
          value = powerValue(left.value, right.value);
          break;
        case "&":
          value = bitwiseAnd(left.value, right.value);
          break;
        case "|":
          value = bitwiseOr(left.value, right.value);
          break;
        case "^":
          value = bitwiseXor(left.value, right.value);
          break;
        case "<<":
          value = shiftLeft(left.value, right.value);
          break;
        case ">>":
          value = shiftRight(left.value, right.value);
          break;
        default:
          throw new Error("unsupported operator");
      }
      return {
        value,
        hasConstant: left.hasConstant || right.hasConstant,
        hasHex: left.hasHex || right.hasHex,
        hasOperation: true,
        bareDecimalLiteral: false
      };
    };
    const primary = () => {
      const kind = peek();
      if (kind === "number") {
        const raw = take("number");
        const isHex = /^0[xX]/.test(raw);
        return {
          value: parseNumber(raw),
          hasConstant: false,
          hasHex: isHex,
          hasOperation: false,
          bareDecimalLiteral: !isHex
        };
      }
      if (kind === "name") {
        const name = take("name");
        return {
          value: finiteResult(lookup(name)),
          hasConstant: true,
          hasHex: false,
          hasOperation: false,
          bareDecimalLiteral: false
        };
      }
      if (kind === "(") {
        take("(");
        const inner = bitOrExpr();
        take(")");
        return {
          value: inner.value,
          hasConstant: inner.hasConstant,
          hasHex: inner.hasHex,
          hasOperation: inner.hasOperation,
          bareDecimalLiteral: false
        };
      }
      throw new Error("expected value");
    };
    const power = () => {
      const left = primary();
      if (peek() === "**") {
        take("**");
        const right = unary();
        return {
          value: powerValue(left.value, right.value),
          hasConstant: left.hasConstant || right.hasConstant,
          hasHex: left.hasHex || right.hasHex,
          hasOperation: true,
          bareDecimalLiteral: false
        };
      }
      return left;
    };
    const unary = () => {
      if (depth + 1 > MAX_DEPTH) throw new Error("expression too deep");
      depth++;
      try {
        if (peek() === "+" || peek() === "-") {
          const op = take(peek());
          const operand = unary();
          const value = finiteResult(op === "-" ? -operand.value : operand.value);
          return {
            value,
            hasConstant: operand.hasConstant,
            hasHex: operand.hasHex,
            hasOperation: operand.hasOperation || !operand.bareDecimalLiteral,
            bareDecimalLiteral: false
          };
        }
        if (peek() === "~") {
          take("~");
          const operand = unary();
          return {
            value: bitNot(operand.value),
            hasConstant: operand.hasConstant,
            hasHex: operand.hasHex,
            hasOperation: true,
            bareDecimalLiteral: false
          };
        }
        return power();
      } finally {
        depth--;
      }
    };
    const multiplicative = () => {
      let value = unary();
      while (peek() === "*" || peek() === "/" || peek() === "//" || peek() === "%") {
        const op = take(peek());
        const right = unary();
        value = applyBinary(value, right, op);
      }
      return value;
    };
    const additive = () => {
      let value = multiplicative();
      while (peek() === "+" || peek() === "-") {
        const op = take(peek());
        const right = multiplicative();
        value = applyBinary(value, right, op);
      }
      return value;
    };
    const shifts = () => {
      let value = additive();
      while (peek() === "<<" || peek() === ">>") {
        const op = take(peek());
        const right = additive();
        value = applyBinary(value, right, op);
      }
      return value;
    };
    const bitAndExpr = () => {
      let value = shifts();
      while (peek() === "&") {
        const op = take("&");
        const right = shifts();
        value = applyBinary(value, right, op);
      }
      return value;
    };
    const bitXorExpr = () => {
      let value = bitAndExpr();
      while (peek() === "^") {
        const op = take("^");
        const right = bitAndExpr();
        value = applyBinary(value, right, op);
      }
      return value;
    };
    function bitOrExpr() {
      let value = bitXorExpr();
      while (peek() === "|") {
        const op = take("|");
        const right = bitXorExpr();
        value = applyBinary(value, right, op);
      }
      return value;
    }
    const root = bitOrExpr();
    if (index !== tokens.length) throw new Error("trailing token");
    return {
      value: finiteResult(root.value),
      hasConstant: root.hasConstant,
      hasOperation: root.hasOperation,
      hasHex: root.hasHex,
      bareIdentName: tokens.length === 1 && tokens[0].kind === "name" ? tokens[0].text : null
    };
  }
  function splitTopLevel(text, sepRe) {
    const separator = new RegExp("^(?:" + sepRe.source + ")$");
    const parts = [];
    let depth = 0;
    let start = 0;
    for (let i = 0; i < text.length; i++) {
      const ch = text.charAt(i);
      if (ch === "(" || ch === "（" || ch === "[" || ch === "［") {
        depth++;
      } else if (ch === ")" || ch === "）" || ch === "]" || ch === "］") {
        if (depth > 0) depth--;
      } else if (depth === 0 && separator.test(ch)) {
        parts.push(text.slice(start, i));
        start = i + 1;
      }
    }
    parts.push(text.slice(start));
    return parts;
  }
  function passesGate(cell, requireConst) {
    return requireConst ? cell.hasConstant : cell.hasConstant || cell.hasOperation || cell.hasHex;
  }
  function copyMeta(meta) {
    return { name: meta.name, rawValue: meta.rawValue, jname: meta.jname, note: meta.note };
  }
  function createConstResolver(rows) {
    const constants = /* @__PURE__ */ new Map();
    if (Array.isArray(rows)) {
      for (const row of rows) {
        if (!row) continue;
        const name = trimValue(row.const_name);
        if (!name) continue;
        constants.set(name, {
          name,
          rawValue: trimValue(row.const_value),
          jname: trimValue(row.const_jname),
          note: trimValue(row.const_note)
        });
      }
    }
    const memo = /* @__PURE__ */ new Map();
    function resolveConstantInternal(name, stack, depth) {
      const cached = memo.get(name);
      if (cached) return cached;
      const meta = constants.get(name);
      if (!meta) return { ok: false };
      if (stack.has(name)) return { ok: false };
      if (depth > MAX_DEPTH) return { ok: false, depthExceeded: true };
      const nextStack = new Set(stack);
      nextStack.add(name);
      try {
        const evaluated = evaluateExpression(meta.rawValue, (childName) => {
          const child = resolveConstantInternal(childName, nextStack, depth + 1);
          if (child.ok) return child.value;
          if (child.depthExceeded) throw DEPTH_EXCEEDED;
          throw new Error("unresolved constant");
        });
        const okResult = { ok: true, value: evaluated.value };
        memo.set(name, okResult);
        return okResult;
      } catch (err) {
        if (err === DEPTH_EXCEEDED) return { ok: false, depthExceeded: true };
        const failed = { ok: false };
        memo.set(name, failed);
        return failed;
      }
    }
    function lookupConstant(name) {
      const result = resolveConstantInternal(name, /* @__PURE__ */ new Set(), 1);
      if (!result.ok) throw new Error("unresolved constant");
      return result.value;
    }
    function tryEvaluate(text) {
      return attemptEvaluate(text).evaluated;
    }
    function attemptEvaluate(text) {
      try {
        return { evaluated: evaluateExpression(text, lookupConstant), hard: false };
      } catch (err) {
        const hard = typeof err === "object" && err !== null && Boolean(err.__constHard);
        return { evaluated: null, hard };
      }
    }
    function evalCell(evaluated) {
      let singleConst = null;
      if (evaluated.bareIdentName) {
        const meta = constants.get(evaluated.bareIdentName);
        if (meta) singleConst = copyMeta(meta);
      }
      return {
        valueText: numberText(evaluated.value),
        numericValue: evaluated.value,
        hasConstant: evaluated.hasConstant,
        hasOperation: evaluated.hasOperation,
        hasHex: evaluated.hasHex,
        label: "",
        singleConst
      };
    }
    function resolveBareInterval(text) {
      if (text.length < 2) return null;
      const first = text.charAt(0);
      const last = text.charAt(text.length - 1);
      if (first !== "[" && first !== "(" || last !== "]" && last !== ")") return null;
      const inner = text.slice(1, -1);
      const parts = splitTopLevel(inner, /[,、，]/);
      if (parts.length !== 2) return null;
      const lo = resolveIntervalBound(parts[0], true);
      const hi = resolveIntervalBound(parts[1], false);
      if (!lo || !hi) return null;
      return {
        valueText: first + lo.text + ", " + hi.text + last,
        numericValue: null,
        hasConstant: lo.hasConstant || hi.hasConstant,
        hasOperation: lo.hasOperation || hi.hasOperation,
        hasHex: lo.hasHex || hi.hasHex,
        label: "",
        singleConst: null
      };
    }
    function resolveIntervalBound(raw, lower) {
      const bound = raw.trim();
      const lowered = bound.toLowerCase();
      if (bound === "") {
        return { text: "", hasConstant: false, hasOperation: false, hasHex: false };
      }
      if (lower && LO_INF.indexOf(lowered) >= 0) {
        return { text: "-∞", hasConstant: false, hasOperation: false, hasHex: false };
      }
      if (!lower && HI_INF.indexOf(lowered) >= 0) {
        return { text: "+∞", hasConstant: false, hasOperation: false, hasHex: false };
      }
      const evaluated = tryEvaluate(bound);
      if (!evaluated) return null;
      return {
        text: numberText(evaluated.value),
        hasConstant: evaluated.hasConstant,
        hasOperation: evaluated.hasOperation,
        hasHex: evaluated.hasHex
      };
    }
    function resolveLabeledInterval(text) {
      const trimmed = text.trim();
      if (trimmed.length < 4) return null;
      const last = trimmed.charAt(trimmed.length - 1);
      if (last !== "]" && last !== ")") return null;
      let depth = 0;
      let openIdx = -1;
      for (let i = trimmed.length - 2; i >= 0; i--) {
        const ch = trimmed.charAt(i);
        if (ch === ")" || ch === "]") {
          depth++;
        } else if (ch === "(" || ch === "[") {
          if (depth === 0) {
            openIdx = i;
            break;
          }
          depth--;
        }
      }
      if (openIdx <= 0) return null;
      const label = trimmed.slice(0, openIdx).trim();
      const interval = resolveBareInterval(trimmed.slice(openIdx));
      if (!interval) return null;
      return {
        valueText: interval.valueText,
        numericValue: null,
        hasConstant: interval.hasConstant,
        hasOperation: interval.hasOperation,
        hasHex: interval.hasHex,
        label,
        singleConst: null
      };
    }
    function splitLeadingOperator(text) {
      for (const entry of OP_PREFIXES) {
        const canonical = entry[0];
        const prefixes = entry[1];
        for (const prefix of prefixes) {
          if (text.indexOf(prefix) === 0) {
            return { canonical, rest: text.slice(prefix.length).trim() };
          }
        }
      }
      return null;
    }
    function resolveOperand(text, requireConst) {
      const strategies = [
        () => resolveBareInterval(text),
        () => resolveLabeledInterval(text),
        () => resolveMagicList(text, requireConst),
        () => resolveAtom(text)
      ];
      for (const strategy of strategies) {
        const cell = strategy();
        if (cell && passesGate(cell, requireConst)) return cell;
      }
      return null;
    }
    function resolveRelational(text, requireConst) {
      const split = splitLeadingOperator(text);
      if (!split || !split.rest) return null;
      const rest = resolveOperand(split.rest, requireConst);
      if (!rest) return null;
      return {
        valueText: split.canonical + " " + rest.valueText,
        numericValue: null,
        hasConstant: rest.hasConstant,
        hasOperation: rest.hasOperation,
        hasHex: rest.hasHex,
        label: rest.label,
        singleConst: rest.singleConst
      };
    }
    function resolveMagicList(text, requireConst) {
      const parts = splitTopLevel(text, /[,、，]/).map((part) => part.trim()).filter((part) => part.length > 0);
      if (parts.length <= 1) return null;
      const cells = [];
      for (const part of parts) {
        const cell = resolveAtom(part);
        if (!cell) return null;
        cells.push(cell);
      }
      const aggregate = {
        valueText: cells.map((cell) => cell.valueText).join(", "),
        numericValue: null,
        hasConstant: cells.some((cell) => cell.hasConstant),
        hasOperation: cells.some((cell) => cell.hasOperation),
        hasHex: cells.some((cell) => cell.hasHex),
        label: "",
        singleConst: null
      };
      return passesGate(aggregate, requireConst) ? aggregate : null;
    }
    function resolveAtom(text) {
      const directAttempt = attemptEvaluate(text);
      if (directAttempt.evaluated) return evalCell(directAttempt.evaluated);
      if (directAttempt.hard) return null;
      const match = LABEL_EXPR_RE.exec(text);
      if (!match) return null;
      const label = match[1].trim();
      const innerText = match[2].trim();
      if (!innerText) return null;
      let inner = resolveBareInterval(innerText);
      if (!inner) inner = resolveRelational(innerText, false);
      if (!inner) {
        const evaluated = tryEvaluate(innerText);
        if (evaluated) inner = evalCell(evaluated);
      }
      if (!inner) return null;
      return {
        valueText: inner.valueText,
        numericValue: inner.numericValue,
        hasConstant: inner.hasConstant,
        hasOperation: inner.hasOperation,
        hasHex: inner.hasHex,
        label,
        singleConst: inner.singleConst
      };
    }
    function resolveGated(text, requireConst) {
      const strategies = [
        () => resolveBareInterval(text),
        () => resolveLabeledInterval(text),
        () => resolveRelational(text, requireConst),
        () => resolveMagicList(text, requireConst),
        () => resolveAtom(text)
      ];
      for (const strategy of strategies) {
        const cell = strategy();
        if (cell && passesGate(cell, requireConst)) return cell;
      }
      return null;
    }
    function resolve(raw, opts) {
      if (typeof raw !== "string") return null;
      const rawTrimmed = raw.trim();
      const normalized = normalizeExpr(raw);
      if (!normalized || normalized === "-") return null;
      const requireConst = Boolean(opts && opts.requireConst);
      if (opts && opts.asArgs) {
        const argParts = splitTopLevel(rawTrimmed, /[,，、\n\r]/).map((part) => part.trim()).filter((part) => part.length > 0);
        if (argParts.length > 1) {
          const joined = [];
          let hasConstant = false;
          let hasOperation = false;
          let hasHex = false;
          for (const part of argParts) {
            const resolved = resolve(part, { requireConst, asArgs: false });
            if (resolved) {
              joined.push(resolved.valueText);
              hasConstant = hasConstant || resolved.hasConstant;
              hasOperation = hasOperation || resolved.hasOperation;
              hasHex = hasHex || resolved.hasHex;
            } else {
              joined.push(part);
            }
          }
          const result = {
            valueText: joined.join(", "),
            numericValue: null,
            hasConstant,
            hasOperation,
            hasHex,
            label: "",
            singleConst: null
          };
          if (!passesGate(result, requireConst)) return null;
          return { raw: rawTrimmed, ...result };
        }
      }
      const cell = resolveGated(normalized, requireConst);
      if (!cell) return null;
      return { raw: rawTrimmed, ...cell };
    }
    function formatTooltip(raw, opts) {
      const resolved = resolve(raw, opts);
      if (!resolved) return null;
      const lines = [resolved.raw, "真实值: " + resolved.valueText];
      if (resolved.singleConst) {
        if (resolved.singleConst.jname && normalizeExpr(resolved.label) !== normalizeExpr(resolved.singleConst.jname)) {
          lines.push("和名: " + resolved.singleConst.jname);
        }
        if (resolved.singleConst.note) lines.push(resolved.singleConst.note);
      }
      return lines.join("\n");
    }
    function resolveConstantValue(name) {
      if (typeof name !== "string") return null;
      const key = name.trim();
      if (!key || !constants.has(key)) return null;
      const result = resolveConstantInternal(key, /* @__PURE__ */ new Set(), 1);
      return result.ok && Number.isFinite(result.value) ? result.value : null;
    }
    function resolveConstantText(name) {
      const value = resolveConstantValue(name);
      if (value === null) return null;
      try {
        return numberText(value);
      } catch (_err) {
        return null;
      }
    }
    return {
      get size() {
        return constants.size;
      },
      resolve,
      formatTooltip,
      resolveConstantValue,
      resolveConstantText
    };
  }
  window.LMConstDisplay = { createConstResolver };
})();
