export interface ConstRow {
  const_name?: any;
  const_value?: any;
  const_jname?: any;
  const_note?: any;
}

export interface ConstMeta {
  name: string;
  rawValue: string;
  jname: string;
  note: string;
}

export interface ResolvedCell {
  raw: string;
  valueText: string;
  numericValue: number | null;
  hasConstant: boolean;
  hasOperation: boolean;
  hasHex: boolean;
  label: string;
  singleConst: ConstMeta | null;
}

export interface ResolveOptions {
  requireConst?: boolean;
  asArgs?: boolean;
}

export interface ConstResolver {
  readonly size: number;
  resolve(raw: any, opts?: ResolveOptions): ResolvedCell | null;
  formatTooltip(raw: any, opts?: ResolveOptions): string | null;
  resolveConstantValue(name: string): number | null;
  resolveConstantText(name: string): string | null;
}

interface CellResult {
  valueText: string;
  numericValue: number | null;
  hasConstant: boolean;
  hasOperation: boolean;
  hasHex: boolean;
  label: string;
  singleConst: ConstMeta | null;
}

interface EvalNode {
  value: number;
  hasConstant: boolean;
  hasHex: boolean;
  hasOperation: boolean;
  bareDecimalLiteral: boolean;
}

interface EvalResult {
  value: number;
  hasConstant: boolean;
  hasOperation: boolean;
  hasHex: boolean;
  bareIdentName: string | null;
}

interface Token {
  kind: string;
  text: string;
}

type ConstantLookup =
  | { ok: true; value: number }
  | { ok: false; depthExceeded?: boolean };

const TWO_POW_32 = 4294967296;
const MAX_LENGTH = 512;
const MAX_TOKENS = 96;
const MAX_DEPTH = 32;
const DEPTH_EXCEEDED = {};

const TOKEN_RE = /(0[xX][0-9a-fA-F]+)|((?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)|([A-Za-z_][A-Za-z0-9_]*)|(<<|>>|\*\*|\/\/|[()+\-*/%&|^~])/y;
const LABEL_EXPR_RE = /^([^()（）]+)[(（]([\s\S]+)[)）]$/;

const OP_PREFIXES: ReadonlyArray<readonly [string, ReadonlyArray<string>]> = [
  [">=", [">=", "=>", "≥", "≧", "＞＝", "＞="]],
  ["<=", ["<=", "=<", "≤", "≦", "＜＝", "＜="]],
  ["!=", ["!=", "≠", "<>", "＜＞", "！＝", "！="]],
  ["==", ["==", "＝＝", "=", "＝"]],
  [">", [">", "＞"]],
  ["<", ["<", "＜"]],
];

const LO_INF = ["-inf", "-∞", "∞-"];
const HI_INF = ["inf", "+inf", "∞", "+∞"];

function trimValue(value: any): string {
  return value == null ? "" : String(value).trim();
}

function hardError(message: string): Error {
  const err = new Error(message);
  (err as any).__constHard = true;
  return err;
}

function normalizeExpr(text: string): string {
  return String(text).normalize("NFKC").replace(/\u2212/g, "-").trim();
}

function assertSafeInt(value: number): number {
  if (!Number.isSafeInteger(value)) {
    throw hardError("integer out of safe range");
  }
  return value;
}

function splitSafeInt(value: number): readonly [number, number] {
  assertSafeInt(value);
  const hi = Math.floor(value / TWO_POW_32);
  const lo = value - hi * TWO_POW_32;
  return [hi, lo] as const;
}

function bitwiseAnd(left: number, right: number): number {
  const a = splitSafeInt(left);
  const b = splitSafeInt(right);
  return assertSafeInt((a[0] & b[0]) * TWO_POW_32 + ((a[1] & b[1]) >>> 0));
}

function bitwiseOr(left: number, right: number): number {
  const a = splitSafeInt(left);
  const b = splitSafeInt(right);
  return assertSafeInt((a[0] | b[0]) * TWO_POW_32 + ((a[1] | b[1]) >>> 0));
}

function bitwiseXor(left: number, right: number): number {
  const a = splitSafeInt(left);
  const b = splitSafeInt(right);
  return assertSafeInt((a[0] ^ b[0]) * TWO_POW_32 + ((a[1] ^ b[1]) >>> 0));
}

function bitNot(value: number): number {
  assertSafeInt(value);
  return assertSafeInt(-value - 1);
}

function shiftLeft(left: number, right: number): number {
  assertSafeInt(left);
  assertSafeInt(right);
  if (right < 0 || right > 4096) throw hardError("shift out of range");
  if (left === 0) return 0;
  if (right > 53) throw hardError("shift out of range");
  return assertSafeInt(left * (2 ** right));
}

function shiftRight(left: number, right: number): number {
  assertSafeInt(left);
  assertSafeInt(right);
  if (right < 0) throw hardError("shift out of range");
  if (right > 53) return left >= 0 ? 0 : -1;
  return assertSafeInt(Math.floor(left / (2 ** right)));
}

function finiteResult(value: number): number {
  if (!Number.isFinite(value)) throw hardError("non-finite result");
  return value;
}

function powerValue(left: number, right: number): number {
  if (!Number.isFinite(left) || !Number.isFinite(right)) {
    throw hardError("non-finite operand");
  }
  if (Math.abs(left) > 1 && right > 0 && Math.log2(Math.abs(left)) * right > 1024) {
    throw hardError("exponent out of range");
  }
  return finiteResult(left ** right);
}

function numberText(value: number): string {
  if (!Number.isFinite(value)) throw new Error("non-finite result");
  if (Object.is(value, -0)) return "0";
  if (Number.isInteger(value)) return String(value);
  return String(Number(value.toPrecision(15)));
}

function parseNumber(text: string): number {
  const value = /^0[xX]/.test(text) ? Number.parseInt(text, 16) : Number(text);
  if (!Number.isFinite(value)) throw hardError("invalid number");
  return value;
}

function tokenize(source: string): Token[] {
  const tokens: Token[] = [];
  let pos = 0;
  while (pos < source.length) {
    while (pos < source.length && /\s/.test(source.charAt(pos))) pos++;
    if (pos >= source.length) break;
    TOKEN_RE.lastIndex = pos;
    const match = TOKEN_RE.exec(source);
    if (!match) throw new Error("unsupported expression");
    let token: Token;
    if (match[1] !== undefined) token = { kind: "number", text: match[1] };
    else if (match[2] !== undefined) token = { kind: "number", text: match[2] };
    else if (match[3] !== undefined) token = { kind: "name", text: match[3] };
    else token = { kind: match[4], text: match[4] };
    tokens.push(token);
    if (tokens.length > MAX_TOKENS) throw new Error("expression too long");
    pos = TOKEN_RE.lastIndex;
  }
  if (tokens.length === 0) throw new Error("empty expression");
  return tokens;
}

function evaluateExpression(text: string, lookup: (name: string) => number): EvalResult {
  const source = normalizeExpr(text);
  if (!source || source.length > MAX_LENGTH) throw new Error("unsupported expression");
  const tokens = tokenize(source);
  let index = 0;
  let depth = 0;

  const peek = (): string => (index < tokens.length ? tokens[index].kind : "");
  const take = (kind: string): string => {
    if (peek() !== kind) throw new Error("unexpected token");
    return tokens[index++].text;
  };

  const applyBinary = (left: EvalNode, right: EvalNode, op: string): EvalNode => {
    let value: number;
    switch (op) {
      case "+": value = finiteResult(left.value + right.value); break;
      case "-": value = finiteResult(left.value - right.value); break;
      case "*": value = finiteResult(left.value * right.value); break;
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
      case "**": value = powerValue(left.value, right.value); break;
      case "&": value = bitwiseAnd(left.value, right.value); break;
      case "|": value = bitwiseOr(left.value, right.value); break;
      case "^": value = bitwiseXor(left.value, right.value); break;
      case "<<": value = shiftLeft(left.value, right.value); break;
      case ">>": value = shiftRight(left.value, right.value); break;
      default: throw new Error("unsupported operator");
    }
    return {
      value,
      hasConstant: left.hasConstant || right.hasConstant,
      hasHex: left.hasHex || right.hasHex,
      hasOperation: true,
      bareDecimalLiteral: false,
    };
  };

  const primary = (): EvalNode => {
    const kind = peek();
    if (kind === "number") {
      const raw = take("number");
      const isHex = /^0[xX]/.test(raw);
      return {
        value: parseNumber(raw),
        hasConstant: false,
        hasHex: isHex,
        hasOperation: false,
        bareDecimalLiteral: !isHex,
      };
    }
    if (kind === "name") {
      const name = take("name");
      return {
        value: finiteResult(lookup(name)),
        hasConstant: true,
        hasHex: false,
        hasOperation: false,
        bareDecimalLiteral: false,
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
        bareDecimalLiteral: false,
      };
    }
    throw new Error("expected value");
  };

  const power = (): EvalNode => {
    const left = primary();
    if (peek() === "**") {
      take("**");
      const right = unary();
      return {
        value: powerValue(left.value, right.value),
        hasConstant: left.hasConstant || right.hasConstant,
        hasHex: left.hasHex || right.hasHex,
        hasOperation: true,
        bareDecimalLiteral: false,
      };
    }
    return left;
  };

  const unary = (): EvalNode => {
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
          bareDecimalLiteral: false,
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
          bareDecimalLiteral: false,
        };
      }
      return power();
    } finally {
      depth--;
    }
  };

  const multiplicative = (): EvalNode => {
    let value = unary();
    while (peek() === "*" || peek() === "/" || peek() === "//" || peek() === "%") {
      const op = take(peek());
      const right = unary();
      value = applyBinary(value, right, op);
    }
    return value;
  };

  const additive = (): EvalNode => {
    let value = multiplicative();
    while (peek() === "+" || peek() === "-") {
      const op = take(peek());
      const right = multiplicative();
      value = applyBinary(value, right, op);
    }
    return value;
  };

  const shifts = (): EvalNode => {
    let value = additive();
    while (peek() === "<<" || peek() === ">>") {
      const op = take(peek());
      const right = additive();
      value = applyBinary(value, right, op);
    }
    return value;
  };

  const bitAndExpr = (): EvalNode => {
    let value = shifts();
    while (peek() === "&") {
      const op = take("&");
      const right = shifts();
      value = applyBinary(value, right, op);
    }
    return value;
  };

  const bitXorExpr = (): EvalNode => {
    let value = bitAndExpr();
    while (peek() === "^") {
      const op = take("^");
      const right = bitAndExpr();
      value = applyBinary(value, right, op);
    }
    return value;
  };

  function bitOrExpr(): EvalNode {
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
    bareIdentName: tokens.length === 1 && tokens[0].kind === "name" ? tokens[0].text : null,
  };
}

function splitTopLevel(text: string, sepRe: RegExp): string[] {
  const separator = new RegExp("^(?:" + sepRe.source + ")$");
  const parts: string[] = [];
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

function passesGate(
  cell: Pick<CellResult, "hasConstant" | "hasOperation" | "hasHex">,
  requireConst: boolean,
): boolean {
  return requireConst
    ? cell.hasConstant
    : (cell.hasConstant || cell.hasOperation || cell.hasHex);
}

function copyMeta(meta: ConstMeta): ConstMeta {
  return { name: meta.name, rawValue: meta.rawValue, jname: meta.jname, note: meta.note };
}

export function createConstResolver(rows?: ConstRow[] | null): ConstResolver {
  const constants = new Map<string, ConstMeta>();
  if (Array.isArray(rows)) {
    for (const row of rows) {
      if (!row) continue;
      const name = trimValue(row.const_name);
      if (!name) continue;
      constants.set(name, {
        name,
        rawValue: trimValue(row.const_value),
        jname: trimValue(row.const_jname),
        note: trimValue(row.const_note),
      });
    }
  }

  const memo = new Map<string, { ok: true; value: number } | { ok: false }>();

  function resolveConstantInternal(name: string, stack: Set<string>, depth: number): ConstantLookup {
    const cached = memo.get(name);
    if (cached) return cached;
    const meta = constants.get(name);
    if (!meta) return { ok: false };
    if (stack.has(name)) return { ok: false };
    if (depth > MAX_DEPTH) return { ok: false, depthExceeded: true };
    const nextStack = new Set<string>(stack);
    nextStack.add(name);
    try {
      const evaluated = evaluateExpression(meta.rawValue, (childName) => {
        const child = resolveConstantInternal(childName, nextStack, depth + 1);
        if (child.ok) return child.value;
        if (child.depthExceeded) throw DEPTH_EXCEEDED;
        throw new Error("unresolved constant");
      });
      const okResult: { ok: true; value: number } = { ok: true, value: evaluated.value };
      memo.set(name, okResult);
      return okResult;
    } catch (err) {
      if (err === DEPTH_EXCEEDED) return { ok: false, depthExceeded: true };
      const failed: { ok: false } = { ok: false };
      memo.set(name, failed);
      return failed;
    }
  }

  function lookupConstant(name: string): number {
    const result = resolveConstantInternal(name, new Set<string>(), 1);
    if (!result.ok) throw new Error("unresolved constant");
    return result.value;
  }

  function tryEvaluate(text: string): EvalResult | null {
    return attemptEvaluate(text).evaluated;
  }

  function attemptEvaluate(text: string): { evaluated: EvalResult | null; hard: boolean } {
    try {
      return { evaluated: evaluateExpression(text, lookupConstant), hard: false };
    } catch (err) {
      const hard = typeof err === "object" && err !== null
        && Boolean((err as { __constHard?: boolean }).__constHard);
      return { evaluated: null, hard };
    }
  }

  function evalCell(evaluated: EvalResult): CellResult {
    let singleConst: ConstMeta | null = null;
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
      singleConst,
    };
  }

  function resolveBareInterval(text: string): CellResult | null {
    if (text.length < 2) return null;
    const first = text.charAt(0);
    const last = text.charAt(text.length - 1);
    if ((first !== "[" && first !== "(") || (last !== "]" && last !== ")")) return null;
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
      singleConst: null,
    };
  }

  function resolveIntervalBound(raw: string, lower: boolean): {
    text: string;
    hasConstant: boolean;
    hasOperation: boolean;
    hasHex: boolean;
  } | null {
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
      hasHex: evaluated.hasHex,
    };
  }

  function resolveLabeledInterval(text: string): CellResult | null {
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
      singleConst: null,
    };
  }

  function splitLeadingOperator(text: string): { canonical: string; rest: string } | null {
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

  function resolveOperand(text: string, requireConst: boolean): CellResult | null {
    const strategies: Array<() => CellResult | null> = [
      () => resolveBareInterval(text),
      () => resolveLabeledInterval(text),
      () => resolveMagicList(text, requireConst),
      () => resolveAtom(text),
    ];
    for (const strategy of strategies) {
      const cell = strategy();
      if (cell && passesGate(cell, requireConst)) return cell;
    }
    return null;
  }

  function resolveRelational(text: string, requireConst: boolean): CellResult | null {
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
      singleConst: rest.singleConst,
    };
  }

  function resolveMagicList(text: string, requireConst: boolean): CellResult | null {
    const parts = splitTopLevel(text, /[,、，]/)
      .map((part) => part.trim())
      .filter((part) => part.length > 0);
    if (parts.length <= 1) return null;
    const cells: CellResult[] = [];
    for (const part of parts) {
      const cell = resolveAtom(part);
      if (!cell) return null;
      cells.push(cell);
    }
    const aggregate: CellResult = {
      valueText: cells.map((cell) => cell.valueText).join(", "),
      numericValue: null,
      hasConstant: cells.some((cell) => cell.hasConstant),
      hasOperation: cells.some((cell) => cell.hasOperation),
      hasHex: cells.some((cell) => cell.hasHex),
      label: "",
      singleConst: null,
    };
    return passesGate(aggregate, requireConst) ? aggregate : null;
  }

  function resolveAtom(text: string): CellResult | null {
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
      singleConst: inner.singleConst,
    };
  }

  function resolveGated(text: string, requireConst: boolean): CellResult | null {
    const strategies: Array<() => CellResult | null> = [
      () => resolveBareInterval(text),
      () => resolveLabeledInterval(text),
      () => resolveRelational(text, requireConst),
      () => resolveMagicList(text, requireConst),
      () => resolveAtom(text),
    ];
    for (const strategy of strategies) {
      const cell = strategy();
      if (cell && passesGate(cell, requireConst)) return cell;
    }
    return null;
  }

  function resolve(raw: any, opts?: ResolveOptions): ResolvedCell | null {
    if (typeof raw !== "string") return null;
    const rawTrimmed = raw.trim();
    const normalized = normalizeExpr(raw);
    if (!normalized || normalized === "-") return null;
    const requireConst = Boolean(opts && opts.requireConst);

    if (opts && opts.asArgs) {
      const argParts = splitTopLevel(rawTrimmed, /[,，、\n\r]/)
        .map((part) => part.trim())
        .filter((part) => part.length > 0);
      if (argParts.length > 1) {
        const joined: string[] = [];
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
        const result: CellResult = {
          valueText: joined.join(", "),
          numericValue: null,
          hasConstant,
          hasOperation,
          hasHex,
          label: "",
          singleConst: null,
        };
        if (!passesGate(result, requireConst)) return null;
        return { raw: rawTrimmed, ...result };
      }
    }

    const cell = resolveGated(normalized, requireConst);
    if (!cell) return null;
    return { raw: rawTrimmed, ...cell };
  }

  function formatTooltip(raw: any, opts?: ResolveOptions): string | null {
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

  function resolveConstantValue(name: string): number | null {
    if (typeof name !== "string") return null;
    const key = name.trim();
    if (!key || !constants.has(key)) return null;
    const result = resolveConstantInternal(key, new Set<string>(), 1);
    return result.ok && Number.isFinite(result.value) ? result.value : null;
  }

  function resolveConstantText(name: string): string | null {
    const value = resolveConstantValue(name);
    if (value === null) return null;
    try {
      return numberText(value);
    } catch (_err) {
      return null;
    }
  }

  return {
    get size(): number {
      return constants.size;
    },
    resolve,
    formatTooltip,
    resolveConstantValue,
    resolveConstantText,
  };
}
