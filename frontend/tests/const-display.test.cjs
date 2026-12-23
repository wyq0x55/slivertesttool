const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = fs.readFileSync(
  path.join(__dirname, "../../app/static/js/lanmatrix/const_display.js"), "utf8");
const window = {};
vm.runInNewContext(source, { window });

function createConstResolver(rows) {
  assert.equal(typeof window.LMConstDisplay?.createConstResolver, "function");
  return window.LMConstDisplay.createConstResolver(rows);
}

function makeRows() {
  return [
    { const_name: "ZERO", const_value: "0", const_jname: "ゼロ", const_note: "零" },
    { const_name: "BASE", const_value: "0x10", const_jname: "ベース", const_note: "基本値" },
    { const_name: "SIX", const_value: "0x6", const_jname: "六", const_note: "六値" },
    { const_name: "LIMIT", const_value: "BASE + SIX * 2", const_jname: "上限", const_note: "最大値" },
    { const_name: "NESTED", const_value: "(LIMIT - BASE) / 2", const_jname: "入れ子", const_note: "" },
    { const_name: "NUMBER_ROW", const_value: 42, const_jname: "数値", const_note: "" },
    { const_name: "HEX_ROW", const_value: "0x2A", const_jname: "十六進", const_note: "" },
    { const_name: "FLOAT_ROW", const_value: "10 / 4", const_jname: "小数", const_note: "" },
    { const_name: "U1G_DAT_ZERO", const_value: "0", const_jname: "データゼロ", const_note: "" },
    { const_name: "U1G_DATA_ZERO", const_value: "0", const_jname: "データゼロ2", const_note: "" },
    { const_name: "U2G_DAT_MAX", const_value: "65535", const_jname: "データ最大", const_note: "最大値" },
    { const_name: "SILS_CABIN_X_MAX", const_value: "800", const_jname: "座席最大", const_note: "" },
  ];
}

function resolveValue(resolver, raw, opts) {
  const cell = resolver.resolve(raw, opts);
  assert.ok(cell, `expected ${JSON.stringify(raw)} to resolve`);
  return cell.valueText;
}

function deepFreezeRows(rows) {
  rows.forEach((row) => Object.freeze(row));
  return Object.freeze(rows);
}

test("resolves direct and recursively defined constants", () => {
  const resolver = createConstResolver(makeRows());
  assert.equal(resolver.size, 12);
  assert.equal(resolver.resolveConstantValue(" ZERO "), 0);
  assert.equal(resolver.resolveConstantValue("BASE"), 16);
  assert.equal(resolver.resolveConstantValue("NUMBER_ROW"), 42);
  assert.equal(resolver.resolveConstantValue("HEX_ROW"), 42);
  assert.equal(resolver.resolveConstantValue("FLOAT_ROW"), 2.5);
  assert.equal(resolver.resolveConstantValue("LIMIT"), 28);
  assert.equal(resolver.resolveConstantValue("NESTED"), 6);
  assert.equal(resolver.resolveConstantValue("MISSING"), null);
  assert.equal(resolver.resolveConstantText("LIMIT"), "28");
  assert.equal(resolver.resolveConstantText("FLOAT_ROW"), "2.5");
  assert.equal(resolver.resolveConstantText("MISSING"), null);

  const zero = resolver.resolve(" ZERO ");
  assert.deepEqual(JSON.parse(JSON.stringify(zero)), {
    raw: "ZERO",
    valueText: "0",
    numericValue: 0,
    hasConstant: true,
    hasOperation: false,
    hasHex: false,
    label: "",
    singleConst: { name: "ZERO", rawValue: "0", jname: "ゼロ", note: "零" },
  });

  const base = resolver.resolve("BASE");
  assert.equal(base.valueText, "16");
  assert.equal(base.numericValue, 16);
  assert.equal(base.hasConstant, true);
  assert.equal(base.hasOperation, false);
  assert.equal(base.hasHex, false);
  assert.deepEqual(JSON.parse(JSON.stringify(base.singleConst)), {
    name: "BASE",
    rawValue: "0x10",
    jname: "ベース",
    note: "基本値",
  });

  assert.equal(resolver.resolve("NUMBER_ROW").valueText, "42");
  assert.equal(resolver.resolve("HEX_ROW").valueText, "42");
  const hexLiteral = resolver.resolve("0x2A");
  assert.equal(hexLiteral.valueText, "42");
  assert.equal(hexLiteral.hasHex, true);
  assert.equal(hexLiteral.hasConstant, false);
  assert.equal(hexLiteral.singleConst, null);
});
test("supports arithmetic operators with Python precedence and modulo semantics", () => {
  const resolver = createConstResolver(makeRows());
  const cases = [
    ["BASE + 2", "18"],
    ["BASE * 2 + 1 - 3 / 2", "31.5"],
    ["(BASE + 4) / 5", "4"],
    ["10 / 4", "2.5"],
    ["7 // 2", "3"],
    ["-7 // 2", "-4"],
    ["7 // -2", "-4"],
    ["LIMIT % 10", "8"],
    ["-3 % 2", "1"],
    ["3 % -2", "-1"],
    ["2 ** 4", "16"],
    ["-2 ** 2", "-4"],
    ["2 ** -2", "0.25"],
    ["2 ** 3 ** 2", "512"],
    ["1 + 2 * 3", "7"],
    ["--5", "5"],
    ["-(5)", "-5"],
    ["-0x10", "-16"],
  ];
  for (const [raw, expected] of cases) {
    assert.equal(resolveValue(resolver, raw), expected, raw);
  }
  const plus = resolver.resolve("BASE + 2");
  assert.equal(plus.numericValue, 18);
  assert.equal(plus.hasOperation, true);
  const hexUnary = resolver.resolve("-0x10");
  assert.equal(hexUnary.hasHex, true);
  assert.equal(hexUnary.hasOperation, true);
});

test("implements exact 53-bit two's-complement bitwise and shift semantics", () => {
  const resolver = createConstResolver(makeRows());
  assert.equal(resolveValue(resolver, "0xFFFFFFFF & 0xFFFFFFFF"), "4294967295");
  assert.equal(resolveValue(resolver, "-1 & 0xFF"), "255");
  assert.equal(resolveValue(resolver, "~0"), "-1");
  assert.equal(resolveValue(resolver, "~-1"), "0");
  assert.equal(resolveValue(resolver, "1 << 40"), "1099511627776");
  assert.equal(resolveValue(resolver, "-5 >> 1"), "-3");
  assert.equal(resolveValue(resolver, "1 << 4 | 3"), "19");
  assert.equal(resolveValue(resolver, "5 >> 100"), "0");
  assert.equal(resolveValue(resolver, "-5 >> 100"), "-1");
  assert.equal(resolveValue(resolver, "0x100000000 | 1"), "4294967297");
  assert.equal(resolveValue(resolver, "0x100000001 ^ 1"), "4294967296");
  assert.equal(resolveValue(resolver, "-4294967296 | 1"), "-4294967295");
  assert.equal(resolveValue(resolver, "0x1FFFFFFFFFFFFF & 0x1FFFFFFFFFFFFF"), "9007199254740991");
});
test("rejects malformed, unsafe, zero-division, and DoS expressions", () => {
  const resolver = createConstResolver(makeRows());
  const rejected = [
    "2 ** 1000000000",
    "2 ** 2000",
    "1 << 1000000000",
    "1 << 54",
    "1 << 53",
    "1 << -1",
    "1 >> -1",
    "1 / 0",
    "1 // 0",
    "1 % 0",
    "1 / (2 - 2)",
    "(-2) ** 0.5",
    "0 ** -1",
    "1e309",
    "(1 << 4",
    "1 <<",
    "1 +",
    "BASE + UNKNOWN",
    "",
    "   ",
    "-",
    "－",
    "(" + "1+".repeat(48) + "1)",
    "(".repeat(40) + "BASE" + ")".repeat(40),
    "1+".repeat(300) + "1",
  ];
  for (const raw of rejected) {
    assert.equal(resolver.resolve(raw), null, raw);
  }
});

test("normalizes full-width digits, operators, brackets, and Unicode minus signs", () => {
  const resolver = createConstResolver(makeRows());
  assert.equal(resolveValue(resolver, "ＢＡＳＥ＋２"), "18");
  assert.equal(resolveValue(resolver, "（１＋２）＊３"), "9");
  assert.equal(resolveValue(resolver, "１０−３"), "7");
  assert.equal(resolveValue(resolver, "０ｘ１０"), "16");
  assert.equal(resolveValue(resolver, "［ＢＡＳＥ，ＬＩＭＩＴ）"), "[16, 28)");
});

test("resolves labeled and nested-parenthesis expressions", () => {
  const resolver = createConstResolver(makeRows());
  const zero = resolver.resolve("定数ゼロ(U1G_DAT_ZERO)");
  assert.equal(zero.valueText, "0");
  assert.equal(zero.numericValue, 0);
  assert.equal(zero.label, "定数ゼロ");
  assert.equal(zero.singleConst.name, "U1G_DAT_ZERO");
  assert.equal(zero.hasConstant, true);

  const fullWidth = resolver.resolve("定数ゼロ（U1G_DAT_ZERO）");
  assert.equal(fullWidth.valueText, "0");
  assert.equal(fullWidth.label, "定数ゼロ");

  const nested = resolver.resolve("右侧座席域X-150mm((SILS_CABIN_X_MAX - 600)*10)");
  assert.equal(nested.valueText, "2000");
  assert.equal(nested.numericValue, 2000);
  assert.equal(nested.label, "右侧座席域X-150mm");
  assert.equal(nested.hasConstant, true);
  assert.equal(nested.hasOperation, true);
  assert.equal(nested.singleConst, null);

  const nestedFull = resolver.resolve("右侧座席域X-150mm（（SILS_CABIN_X_MAX − 600）＊ 10）");
  assert.equal(nestedFull.valueText, "2000");

  const labeledAtom = resolver.resolve("上限(LIMIT)");
  assert.equal(labeledAtom.valueText, "28");
  assert.equal(labeledAtom.label, "上限");
  assert.equal(labeledAtom.numericValue, 28);
  assert.equal(labeledAtom.singleConst.name, "LIMIT");
});
test("resolves bare, labeled, nested, and open-ended intervals", () => {
  const resolver = createConstResolver(makeRows());
  const cases = [
    ["[BASE, LIMIT - 1]", "[16, 27]"],
    ["カウント開始[U1G_DATA_ZERO,U2G_DAT_MAX)", "[0, 65535)"],
    ["カウント開始(U1G_DATA_ZERO,U2G_DAT_MAX)", "(0, 65535)"],
    ["[(BASE + 1) * 2, LIMIT)", "[34, 28)"],
    ["[BASE, )", "[16, )"],
    ["[-inf, LIMIT]", "[-∞, 28]"],
    ["[BASE, inf)", "[16, +∞)"],
    ["范围 ([BASE, LIMIT])", "[16, 28]"],
    ["［ＢＡＳＥ、ＬＩＭＩＴ］", "[16, 28]"],
    ["[BASE、LIMIT]", "[16, 28]"],
  ];
  for (const [raw, expected] of cases) {
    assert.equal(resolveValue(resolver, raw), expected, raw);
  }
  const bare = resolver.resolve("[BASE, LIMIT]");
  assert.equal(bare.numericValue, null);
  assert.equal(bare.label, "");
  assert.equal(bare.singleConst, null);
  const labeled = resolver.resolve("カウント開始[U1G_DATA_ZERO,U2G_DAT_MAX)");
  assert.equal(labeled.numericValue, null);
  assert.equal(labeled.label, "カウント開始");
  assert.equal(labeled.singleConst, null);
});

test("resolves labeled intervals whose bounds contain nested parentheses", () => {
  const resolver = createConstResolver(makeRows());
  const shifted = resolver.resolve("范围[(BASE + 1) * 2, LIMIT)");
  assert.equal(shifted.valueText, "[34, 28)");
  assert.equal(shifted.label, "范围");
  assert.equal(shifted.numericValue, null);
  assert.equal(shifted.hasConstant, true);
  assert.equal(shifted.hasOperation, true);
  assert.equal(shifted.singleConst, null);

  const scaled = resolver.resolve("范围(BASE + 1, (LIMIT + 2) * 3]");
  assert.equal(scaled.valueText, "(17, 90]");
  assert.equal(scaled.label, "范围");
  assert.equal(scaled.numericValue, null);
  assert.equal(scaled.hasConstant, true);
  assert.equal(scaled.hasOperation, true);
  assert.equal(scaled.singleConst, null);

  const unit = resolver.resolve("温度(℃)[BASE, LIMIT)");
  assert.equal(unit.valueText, "[16, 28)");
  assert.equal(unit.label, "温度(°C)");
  assert.equal(unit.numericValue, null);
  assert.equal(unit.singleConst, null);

  const spaced = resolver.resolve("范围 ([BASE, LIMIT])");
  assert.equal(spaced.valueText, "[16, 28]");
  assert.equal(spaced.label, "范围");
});

test("resolves leading relational operators and labeled relational expressions", () => {
  const resolver = createConstResolver(makeRows());
  const cases = [
    [">= BASE", ">= 16"],
    ["=> BASE", ">= 16"],
    ["≥ BASE", ">= 16"],
    ["≧ BASE", ">= 16"],
    ["<= LIMIT", "<= 28"],
    ["=< LIMIT", "<= 28"],
    ["≤ LIMIT", "<= 28"],
    ["≦ LIMIT", "<= 28"],
    ["!= ZERO", "!= 0"],
    ["≠ ZERO", "!= 0"],
    ["<> ZERO", "!= 0"],
    ["= ZERO", "== 0"],
    ["== ZERO", "== 0"],
    ["> BASE", "> 16"],
    ["＜ LIMIT", "< 28"],
    ["≧ 上限(LIMIT)", ">= 28"],
    ["上限以上(>= LIMIT)", ">= 28"],
    ["＞＝ BASE", ">= 16"],
    ["！＝ ZERO", "!= 0"],
  ];
  for (const [raw, expected] of cases) {
    assert.equal(resolveValue(resolver, raw), expected, raw);
  }
  const rel = resolver.resolve(">= BASE");
  assert.equal(rel.numericValue, null);
  assert.equal(rel.singleConst.name, "BASE");
  const labeledRel = resolver.resolve("≧ 上限(LIMIT)");
  assert.equal(labeledRel.numericValue, null);
  assert.equal(labeledRel.label, "上限");
  assert.equal(labeledRel.singleConst.name, "LIMIT");
  const wrappedRel = resolver.resolve("上限以上(>= LIMIT)");
  assert.equal(wrappedRel.numericValue, null);
  assert.equal(wrappedRel.label, "上限以上");
  assert.equal(wrappedRel.singleConst.name, "LIMIT");
  assert.equal(resolver.resolve(">= 10"), null);
});
test("resolves top-level MagicList cells and rejects invalid or plain lists", () => {
  const resolver = createConstResolver(makeRows());
  const list = resolver.resolve("BASE, 10");
  assert.equal(list.valueText, "16, 10");
  assert.equal(list.numericValue, null);
  assert.equal(list.hasConstant, true);
  assert.equal(list.label, "");
  assert.equal(list.singleConst, null);
  assert.equal(resolveValue(resolver, "1, BASE + 1"), "1, 17");
  assert.equal(resolveValue(resolver, "BASE, LIMIT + 1"), "16, 29");
  assert.equal(resolveValue(resolver, "BASE、LIMIT"), "16, 28");
  assert.equal(resolveValue(resolver, "上限(LIMIT), ベース(BASE)"), "28, 16");
  assert.equal(resolver.resolve("1, 2"), null);
  assert.equal(resolver.resolve("BASE, MISSING"), null);
});

test("supports argument-list mode while preserving unresolved tokens", () => {
  const resolver = createConstResolver(makeRows());
  const args = resolver.resolve("BASE, LIMIT + 1", { asArgs: true });
  assert.equal(args.valueText, "16, 29");
  assert.equal(args.numericValue, null);
  assert.equal(args.hasConstant, true);
  assert.equal(args.hasOperation, true);
  assert.equal(args.label, "");
  assert.equal(args.singleConst, null);
  const mixed = resolver.resolve("BASE, param_name", { asArgs: true });
  assert.equal(mixed.valueText, "16, param_name");
  assert.equal(mixed.hasConstant, true);
  assert.equal(resolver.resolve("1, 2", { asArgs: true }), null);
  assert.equal(resolveValue(resolver, "param_name, 0x10", { asArgs: true }), "param_name, 16");
  assert.equal(resolveValue(resolver, "(BASE + 1), LIMIT", { asArgs: true }), "17, 28");
  assert.equal(resolveValue(resolver, "ｐａｒａｍ, BASE", { asArgs: true }), "ｐａｒａｍ, 16");
  const single = resolver.resolve("BASE", { asArgs: true });
  assert.equal(single.valueText, "16");
  assert.equal(single.numericValue, 16);
});

test("leaves plain literals and non-string inputs unresolved", () => {
  const resolver = createConstResolver(makeRows());
  for (const raw of ["10", "-5", "+3.5", "0", "-", "", "   ", "OFF(0)", "[0, 10]", "1, 2"]) {
    assert.equal(resolver.resolve(raw), null, raw);
  }
  for (const raw of [null, undefined, 10, 0, {}, []]) {
    assert.equal(resolver.resolve(raw), null, String(raw));
  }
});

test("requireConst rejects literals, dates, hyphenated ids, math, and hex", () => {
  const resolver = createConstResolver(makeRows());
  assert.equal(resolver.resolve("2026-12-23").valueText, "1991");
  assert.equal(resolver.resolve("10-20").valueText, "-10");
  for (const raw of ["2026-12-23", "10-20", "1 + 2", "1 / 2", "0x10", "-5", "10"]) {
    assert.equal(resolver.resolve(raw, { requireConst: true }), null, raw);
  }
  assert.equal(resolveValue(resolver, "BASE", { requireConst: true }), "16");
  assert.equal(resolveValue(resolver, "BASE + 2", { requireConst: true }), "18");
  assert.equal(resolveValue(resolver, "定数ゼロ(U1G_DAT_ZERO)", { requireConst: true }), "0");
  assert.equal(resolveValue(resolver, "0x10 + BASE", { requireConst: true }), "32");
  const args = resolver.resolve("BASE, 10", { requireConst: true, asArgs: true });
  assert.equal(args.valueText, "16, 10");
});
test("returns null for unknown, cyclic, self-referential, and too-deep constants", () => {
  const resolver = createConstResolver([
    { const_name: "A", const_value: "B + 1" },
    { const_name: "B", const_value: "A + 1" },
    { const_name: "SELF", const_value: "SELF + 1" },
    { const_name: "VALID", const_value: "BASE + 1" },
    { const_name: "BASE", const_value: "0x10" },
  ]);
  assert.equal(resolver.resolve("A"), null);
  assert.equal(resolver.resolve("B"), null);
  assert.equal(resolver.resolve("SELF"), null);
  assert.equal(resolver.resolve("标签(A)"), null);
  assert.equal(resolver.resolve("MISSING"), null);
  assert.equal(resolver.resolveConstantValue("A"), null);
  assert.equal(resolveValue(resolver, "VALID"), "17");
  assert.equal(resolver.resolveConstantValue("VALID"), 17);

  const deepRows = [];
  for (let i = 0; i < 40; i++) {
    deepRows.push({
      const_name: "D" + i,
      const_value: i === 39 ? "1" : "D" + (i + 1) + " + 1",
    });
  }
  const deep = createConstResolver(deepRows);
  assert.equal(deep.resolve("D0"), null);
  assert.equal(deep.resolveConstantValue("D39"), 1);
});

test("formats plain-text tooltips with deduplicated Japanese names", () => {
  const resolver = createConstResolver(makeRows());
  assert.equal(
    resolver.formatTooltip("BASE"),
    ["BASE", "真实值: 16", "和名: ベース", "基本値"].join("\n"),
  );
  assert.equal(
    resolver.formatTooltip("上限(LIMIT)"),
    ["上限(LIMIT)", "真实值: 28", "最大値"].join("\n"),
  );
  assert.equal(
    resolver.formatTooltip("範囲(LIMIT)"),
    ["範囲(LIMIT)", "真实值: 28", "和名: 上限", "最大値"].join("\n"),
  );
  assert.equal(resolver.formatTooltip("BASE + 1"), "BASE + 1\n真实值: 17");
  assert.equal(resolver.formatTooltip(" LIMIT "), "LIMIT\n真实值: 28\n和名: 上限\n最大値");
  assert.equal(resolver.formatTooltip("10"), null);
  assert.equal(resolver.formatTooltip("-"), null);
});

test("deduplicates full-width Japanese names in tooltips with NFKC comparison", () => {
  const resolver = createConstResolver([
    { const_name: "LIMIT", const_value: "0x1C", const_jname: "上限１", const_note: "最大値" },
  ]);
  assert.equal(
    resolver.formatTooltip("上限1(LIMIT)"),
    ["上限1(LIMIT)", "真实值: 28", "最大値"].join("\n"),
  );
  assert.equal(
    resolver.formatTooltip("上限２(LIMIT)"),
    ["上限２(LIMIT)", "真实值: 28", "和名: 上限１", "最大値"].join("\n"),
  );
});

test("never mutates constant rows and ignores blank names while keeping unique size", () => {
  const rows = deepFreezeRows(makeRows());
  const snapshot = JSON.stringify(rows);
  const resolver = createConstResolver(rows);
  resolver.resolve("LIMIT + 1");
  resolver.resolve("[BASE, LIMIT)");
  resolver.resolve("UNKNOWN + 1");
  resolver.resolveConstantValue("NESTED");
  assert.equal(JSON.stringify(rows), snapshot);

  const duplicates = createConstResolver([
    { const_name: " ", const_value: "1" },
    { const_name: " A ", const_value: "1" },
    { const_name: "A", const_value: "2" },
    null,
  ]);
  assert.equal(duplicates.size, 1);
  assert.equal(duplicates.resolveConstantValue("A"), 2);
  assert.equal(duplicates.resolveConstantValue(" A "), 2);
  assert.equal(createConstResolver(null).size, 0);
});
