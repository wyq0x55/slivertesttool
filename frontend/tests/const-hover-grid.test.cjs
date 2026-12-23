const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const rootDir = path.resolve(__dirname, '../..');
const constDisplayPath = path.join(rootDir, 'app/static/js/lanmatrix/const_display.js');
const gridPath = path.join(rootDir, 'app/static/js/lanmatrix/grid.js');
const editorPath = path.join(rootDir, 'app/static/js/lanmatrix/editor.js');
const editorHtmlPath = path.join(rootDir, 'app/templates/lanmatrix/editor.html');

function read(file) {
  return fs.readFileSync(file, 'utf8');
}

function makeElement(tag) {
  return {
    tagName: String(tag).toUpperCase(),
    className: '',
    style: { position: '' },
    children: [],
    appendChild() {},
    replaceChildren() {},
    remove() {},
    setAttribute() {},
    addEventListener() {},
  };
}

function makeHost() {
  return {
    _html: '',
    style: {},
    set innerHTML(value) { this._html = value; },
    get innerHTML() { return this._html; },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    appendChild() {},
    replaceChildren() {},
  };
}

function loadRuntime() {
  const sandbox = {
    document: {
      addEventListener() {},
      createElement: makeElement,
      getElementById() { return null; },
    },
    getComputedStyle() { return { position: 'static' }; },
    console,
    addEventListener() {},
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(read(constDisplayPath), sandbox, { filename: constDisplayPath });
  vm.runInContext(read(gridPath), sandbox, { filename: gridPath });
  return sandbox;
}

function makeRows() {
  return [
    { const_name: 'BASE', const_value: '0x10', const_jname: 'ベース', const_note: '基本値' },
    { const_name: 'SIX', const_value: '0x6', const_jname: '六', const_note: '六値' },
    { const_name: 'LIMIT', const_value: 'BASE + SIX * 2', const_jname: '上限', const_note: '最大値' },
  ];
}

function makeResolver(sandbox) {
  assert.equal(typeof sandbox.LMConstDisplay?.createConstResolver, 'function');
  return sandbox.LMConstDisplay.createConstResolver(makeRows());
}

function makeCell(key, text, extraClasses) {
  const classes = new Set(['lm-cell'].concat(extraClasses || []));
  return {
    dataset: { key },
    title: 'old title',
    textContent: text,
    classList: {
      contains(name) { return classes.has(name); },
    },
  };
}

function makeRow(id, cells) {
  return {
    dataset: { id: String(id) },
    querySelectorAll(selector) {
      return selector === 'td.lm-cell[data-key]' ? cells : [];
    },
  };
}

function findCell(html, key) {
  const chunks = html.split('<td ').slice(1);
  const chunk = chunks.find((part) => {
    const gt = part.indexOf('>');
    return gt >= 0 && part.slice(0, gt).includes(`data-key="${key}"`);
  });
  assert.ok(chunk, `expected a cell for ${key}`);
  const head = chunk.slice(0, chunk.indexOf('</td>'));
  const gt = head.indexOf('>');
  const tag = head.slice(0, gt + 1);
  const text = head.slice(gt + 1);
  const title = /\btitle="([^"]*)"/.exec(tag);
  return { tag, text, title: title ? title[1] : null };
}

test('FallbackGrid keeps authored text and shows resolver tooltips with help text', () => {
  const sandbox = loadRuntime();
  const resolver = makeResolver(sandbox);
  const fields = [
    { field_key: 'expr', display_name: '表达式', data_type: 'text', is_readonly: false, help_text: '可用常量名' },
    { field_key: 'memo', display_name: '备注', data_type: 'text', is_readonly: true, help_text: '只读说明' },
  ];
  const grid = new sandbox.LMGrid.FallbackGrid({
    host: makeHost(),
    fields,
    cellTooltip: (raw, _item, field) => resolver.formatTooltip(raw, {
      requireConst: field.field_key !== 'const_value',
    }),
  });

  grid.setData([{ id: 1, version: 1, expr: 'SIX', memo: 'LIMIT' }]);
  const html = grid.host.innerHTML;

  const expr = findCell(html, 'expr');
  assert.equal(expr.text, 'SIX', 'free-text cell keeps the authored constant name');
  assert.notEqual(expr.text, '6', 'free-text cell is not replaced by the resolved number');
  assert.ok(expr.tag.includes('contenteditable="plaintext-only"'));
  assert.equal(
    expr.title,
    '可用常量名\n' + resolver.formatTooltip('SIX', { requireConst: true })
  );
  assert.ok(expr.title.includes('真实值: 6'));

  const memo = findCell(html, 'memo');
  assert.equal(memo.text, 'LIMIT', 'read-only cell keeps the authored constant name');
  assert.ok(!memo.tag.includes('contenteditable'), 'read-only cell stays static text');
  assert.equal(
    memo.title,
    '只读说明\n' + resolver.formatTooltip('LIMIT', { requireConst: true })
  );

  assert.equal(grid.displayValue, undefined, 'legacy displayValue hook stays removed');
  assert.equal(typeof grid.refreshTooltips, 'function');
});

test('FallbackGrid _reflect updates the tooltip while keeping raw stored text', () => {
  const sandbox = loadRuntime();
  const resolver = makeResolver(sandbox);
  const fields = [
    { field_key: 'expr', display_name: '表达式', data_type: 'text', is_readonly: false, help_text: '可用常量名' },
  ];
  const grid = new sandbox.LMGrid.FallbackGrid({
    host: makeHost(),
    fields,
    cellTooltip: (raw) => resolver.formatTooltip(raw, { requireConst: true }),
  });
  grid.items = [{ id: 7, version: 1, expr: 'SIX' }];
  const row = { dataset: { id: '7' } };
  const td = {
    dataset: { key: 'expr', type: 'text' },
    title: 'stale title',
    textContent: 'SIX',
    closest(selector) { return selector === 'tr[data-id]' ? row : null; },
  };

  grid._reflect(td, null, 'BASE + SIX');
  assert.equal(td.textContent, 'BASE + SIX', 'raw stored text is reflected verbatim');
  assert.equal(
    td.title,
    '可用常量名\n' + resolver.formatTooltip('BASE + SIX', { requireConst: true })
  );
  assert.ok(td.title.includes('真实值: 22'));

  grid._reflect(td, null, 'LIMIT');
  assert.equal(td.textContent, 'LIMIT');
  assert.equal(
    td.title,
    '可用常量名\n' + resolver.formatTooltip('LIMIT', { requireConst: true })
  );
});

test('FallbackGrid refreshTooltips updates normal cells and skips error cells', () => {
  const sandbox = loadRuntime();
  const resolver = makeResolver(sandbox);
  let tipCalls = 0;
  const fields = [
    { field_key: 'expr', display_name: '表达式', data_type: 'text', help_text: '帮助A' },
    { field_key: 'memo', display_name: '备注', data_type: 'text', help_text: '帮助B' },
  ];
  const grid = new sandbox.LMGrid.FallbackGrid({
    host: makeHost(),
    fields,
    cellTooltip: (raw, _item, field) => {
      tipCalls++;
      return resolver.formatTooltip(raw, { requireConst: field.field_key === 'expr' });
    },
  });
  grid.items = [{ id: 11, version: 1, expr: 'SIX', memo: 'LIMIT' }];

  const normalExpr = makeCell('expr', 'SIX');
  const normalMemo = makeCell('memo', 'LIMIT');
  const collabError = makeCell('expr', 'SIX', ['lm-cell-collab-error']);
  collabError.title = '服务器校验未通过';
  const saveError = makeCell('memo', 'LIMIT', ['lm-cell-error']);
  saveError.title = '保存失败';
  const row = makeRow(11, [normalExpr, normalMemo, collabError, saveError]);
  grid.host = {
    querySelectorAll(selector) {
      return selector === 'tbody tr[data-id]' ? [row] : [];
    },
  };

  grid.refreshTooltips();

  assert.equal(
    normalExpr.title,
    '帮助A\n' + resolver.formatTooltip('SIX', { requireConst: true })
  );
  assert.equal(
    normalMemo.title,
    '帮助B\n' + resolver.formatTooltip('LIMIT', { requireConst: false })
  );
  assert.equal(normalExpr.textContent, 'SIX', 'refreshTooltips never rewrites cell text');
  assert.equal(normalMemo.textContent, 'LIMIT');
  assert.equal(collabError.title, '服务器校验未通过', 'materialize errors keep their title');
  assert.equal(saveError.title, '保存失败', 'save errors keep their title');
  assert.equal(tipCalls, 2, 'tooltip callback runs only for non-error cells');
});

test('editor wires const tooltips through the resolver instead of rewriting cells', () => {
  const source = read(editorPath);
  for (const legacy of ['displayCellValue', 'updateConstDisplay', 'loadConstantDisplay', 'displayValue:', 'constDisplay']) {
    assert.ok(!source.includes(legacy), `editor.js no longer contains ${legacy}`);
  }
  assert.ok(source.includes('createConstResolver'));
  assert.ok(source.includes('formatTooltip'));

  const createAt = source.indexOf('grid = LMGrid.create({');
  assert.ok(createAt >= 0, 'LMGrid.create is called');
  const tooltipAt = source.indexOf('cellTooltip:', createAt);
  const selectionAt = source.indexOf('onSelectionChange:', createAt);
  assert.ok(tooltipAt > createAt, 'cellTooltip is passed to LMGrid.create');
  assert.ok(tooltipAt < selectionAt, 'cellTooltip sits inside the LMGrid.create options');
  assert.ok(source.includes('cellTooltip: (raw, item, field) => formatCellTooltip(raw, item, field)'));
});

test('syncFromCollab refreshes the const resolver before skipping other sheets', () => {
  const source = read(editorPath);
  const start = source.indexOf('function syncFromCollab(sheet) {');
  assert.ok(start >= 0);
  const end = source.indexOf('// Try to bring up real-time collaboration', start);
  assert.ok(end > start);
  const body = source.slice(start, end);
  const updateAt = body.indexOf('if (!sheet || sheet === "const") updateConstResolver(collab.getItems("const"));');
  const skipAt = body.indexOf('if (sheet && sheet !== currentSheet) return;');
  assert.ok(updateAt >= 0, 'cross-sheet const edits refresh the resolver');
  assert.ok(skipAt >= 0, 'other-tab early return remains');
  assert.ok(updateAt < skipAt, 'resolver refresh happens before the other-sheet early return');
});

test('editor.html loads const_display.js before grid.js and editor.js', () => {
  const html = read(editorHtmlPath);
  const constAt = html.indexOf('js/lanmatrix/const_display.js');
  const gridAt = html.indexOf('js/lanmatrix/grid.js');
  const editorAt = html.indexOf('js/lanmatrix/editor.js');
  assert.ok(constAt >= 0, 'const_display.js is loaded');
  assert.ok(gridAt > constAt, 'const_display.js loads before grid.js');
  assert.ok(editorAt > constAt, 'const_display.js loads before editor.js');
  assert.ok(editorAt > gridAt, 'grid.js loads before editor.js');
});

test('FallbackGrid _commit updates cached items so refreshTooltips reflects saved values', async () => {
  const sandbox = loadRuntime();
  sandbox.setTimeout = () => 1;
  const resolver = makeResolver(sandbox);
  const fields = [{ field_key: 'expr', display_name: '表达式', data_type: 'text', help_text: '说明' }];
  const item = { id: 19, version: 1, expr: 'SIX' };
  const grid = new sandbox.LMGrid.FallbackGrid({
    host: makeHost(),
    fields,
    onSave: async (target, changes) => ({ id: target.id, version: 2, expr: changes.expr }),
    cellTooltip: (raw) => resolver.formatTooltip(raw, { requireConst: true }),
  });
  grid.items = [item];

  const classes = new Set(['lm-cell']);
  const td = {
    dataset: { key: 'expr', type: 'text' },
    title: '',
    textContent: 'LIMIT',
    classList: {
      add(name) { classes.add(name); },
      remove(name) { classes.delete(name); },
      contains(name) { return classes.has(name); },
    },
    closest(selector) { return selector === 'tr' || selector === 'tr[data-id]' ? row : null; },
  };
  const row = {
    dataset: { id: '19', version: '1' },
    querySelectorAll(selector) { return selector === 'td.lm-cell[data-key]' ? [td] : []; },
  };
  grid.host = {
    querySelectorAll(selector) { return selector === 'tbody tr[data-id]' ? [row] : []; },
  };

  await grid._commit(td, 'LIMIT', 'SIX', null);
  assert.equal(item.expr, 'LIMIT');
  assert.equal(item.version, 2);
  td.title = 'stale';
  grid.refreshTooltips();
  assert.equal(td.title, '说明\n' + resolver.formatTooltip('LIMIT', { requireConst: true }));
});

test('editor saveCell updates cached const rows before refreshing tooltips', () => {
  const source = read(editorPath);
  assert.ok(source.includes('function patchCachedRow(sheet, updated) {'));
  const start = source.indexOf('async function saveCell(item, changes) {');
  assert.ok(start >= 0);
  const end = source.indexOf('async function loadItems(', start);
  assert.ok(end > start);
  const body = source.slice(start, end);
  const collabRefreshAt = body.indexOf('if (currentSheet === "const") updateConstResolver(collab.getItems("const"));');
  const restPatchAt = body.indexOf('patchCachedRow(currentSheet, data.item);');
  const restRefreshAt = body.indexOf('if (currentSheet === "const") updateConstResolver(sheetItems.const || []);');
  assert.ok(collabRefreshAt >= 0, 'collab save refreshes from collab.getItems("const")');
  assert.ok(restPatchAt >= 0, 'REST save patches the cached row in sheetItems');
  assert.ok(restRefreshAt > restPatchAt, 'REST save refreshes tooltips after patching sheetItems');
});
