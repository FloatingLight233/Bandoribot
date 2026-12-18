const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');

class Element {
  constructor(tag, text = '', cls = '') {
    this.tag = tag;
    this.textContent = text ?? '';
    this.className = cls;
    this.children = [];
    this.dataset = {};
    this.attributes = {};
    this.hidden = false;
    this.events = {};
  }
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) { this.children = items; }
  setAttribute(k, v) { this.attributes[k] = v; }
  addEventListener(k, fn) { this.events[k] = fn; }
  focus() {}
  get text() { return [this.textContent, ...this.children.map(c => c.text)].join(' '); }
}

function makeTab(search, cores, initialSession = {}, options = {}) {
  cores = cores.slice();
  const calls = [];
  const ids = ['core-dialog', 'core-list', 'core-count', 'sidebar-core-name', 'core-info', 'core-feedback', 'core-switcher', 'core-close',
    'core-cancel', 'core-create', 'core-form', 'core-input', 'core-form-title',
    'core-submit', 'copy-field', 'copy-from', 'core-shutdown'];
  const elements = Object.fromEntries(ids.map(id => [id, new Element('div')]));
  elements['core-form'].dataset = {};
  const storage = new Map(Object.entries(initialSession));
  const location = { search, hash: '#overview', href: '' };
  const window = {
    addEventListener() {},
    __coreApiPath: null,
    __coreReady: null,
  };
  const document = {
    querySelector(selector) { return elements[selector.slice(1)] || null; },
    createElement(tag) { return new Element(tag); },
    createTextNode(text) { return new Element('#text', text); },
  };
  class Option extends Element {
    constructor(text, value) { super('option', text); this.value = value; }
  }
  const fetch = async (url, request = {}) => {
    calls.push({url, ...request});
    if (request.method === 'DELETE' && !options.failDelete) cores = cores.filter(c => url !== '/api/v1/cores/' + c.id);
    return {
    ok: !(request.method === 'DELETE' && options.failDelete),
    headers: { get: () => 'application/json' },
    async json() { return url === '/api/v1/cores' ? { cores, shared_revision: 1 } : {error: 'delete failed'}; },
  };};
  const context = {
    Element, Option, document, window, location, fetch, console, URLSearchParams,
    sessionStorage: {
      getItem: key => storage.get(key) ?? null,
      setItem: (key, value) => storage.set(key, String(value)),
    },
    setInterval() { return 1; },
    clearInterval() {},
    confirm() { return options.confirm !== false; },
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../core/web/workspace.js'), 'utf8'), context);
  return context.window.__coreReady.then(() => ({ context, elements, location, storage, calls }));
}

async function run() {
  const cores = [
    { id: 'default', name: '默认', state: 'running', launcher: 'start-默认.bat', revision: 'r1' },
    { id: 'other', name: '四宫宁月', state: 'running', launcher: 'start-四宫宁月.bat', revision: 'r1' },
  ];
  const tabA = await makeTab('', cores, { 'bandori.core': 'default' });
  const tabB = await makeTab('?core=other', cores);
  assert.equal(tabA.elements['sidebar-core-name'].textContent, '默认');
  assert.equal(tabB.elements['sidebar-core-name'].textContent, '四宫宁月');
  assert.equal(tabA.context.window.__coreApiPath('/config'), '/cores/default/config');
  assert.equal(tabB.context.window.__coreApiPath('/config'), '/cores/other/config');
  const rows = tabA.elements['core-list'].children;
  assert.equal(rows.length, 2);
  for (const row of rows) {
    assert.equal(row.className, 'core-row');
    assert.ok(!row.text.includes('start-'), 'BAT filename must not be rendered');
  }
  assert.equal(tabA.storage.get('bandori.core'), 'default');
  assert.equal(tabB.storage.get('bandori.core'), 'other');

  const deleteButton = (tab, index) => tab.elements['core-list'].children[index].children[1].children.find(b => b.textContent === '删除');
  const cancelTab = await makeTab('', cores, {}, {confirm: false});
  await deleteButton(cancelTab, 1).onclick();
  assert.ok(!cancelTab.calls.some(c => c.method === 'DELETE'));
  await deleteButton(tabA, 1).onclick();
  assert.ok(tabA.calls.some(c => c.method === 'DELETE' && c.url === '/api/v1/cores/other'));
  assert.equal(tabA.location.href, '');
  assert.equal(tabA.elements['core-list'].children.length, 1);
  assert.equal(deleteButton(tabA, 0).disabled, true);
  await deleteButton(tabB, 1).onclick();
  assert.equal(tabB.location.href, '/?core=default#overview');
  assert.equal(tabB.storage.get('bandori.core'), 'default');
  const failTab = await makeTab('', cores, {}, {failDelete: true});
  await deleteButton(failTab, 1).onclick();
  assert.equal(failTab.elements['core-feedback'].textContent, 'delete failed');
  assert.equal(failTab.elements['core-list'].children.length, 2);
  assert.equal(deleteButton(failTab, 1).disabled, false);

  const html = fs.readFileSync(path.join(__dirname, '../core/web/index.html'), 'utf8');
  assert.ok(!html.includes('停止一个核心，其他核心和管理服务仍会运行'));
  assert.ok(html.includes('id="sidebar-core-name"'));
  assert.ok(!html.includes('id="current-core"'));
  const workspaceSource = fs.readFileSync(path.join(__dirname, '../core/web/workspace.js'), 'utf8');
  assert.ok(workspaceSource.includes("q('#core-switcher').onclick"));
  assert.ok(!workspaceSource.includes('#current-core'));
  const css = fs.readFileSync(path.join(__dirname, '../core/web/workspace.css'), 'utf8');
  assert.ok(css.includes('border:1px solid #999'));
  assert.ok(css.includes('border-radius:14px'));
  console.log('Workspace UI checks passed');
}

run().catch(error => { console.error(error); process.exitCode = 1; });
