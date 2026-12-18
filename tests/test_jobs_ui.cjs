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
    this.events = {};
    this.dataset = {};
  }
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) { this.children = items; }
  setAttribute(k, v) { this.dataset[k] = v; }
  addEventListener(k, fn) { this.events[k] = fn; }
}

const calls = [];
const api = async (url, method = 'GET') => {
  calls.push({ url, method });
  if (url === '/jobs') return [{ id: 'job 1', kind: 'extract', state: 'done', attempts: 1, error: '' }];
  if (url === '/jobs/job%201/trace') return [{ event: 'ok' }];
  if (url === '/config') return { values: { aux: {} } };
  throw Error(url);
};
const context = {
  state: {}, views: {}, render() {},
  node: (...args) => new Element(...args),
  card: (title, description) => { const c = new Element('div', '', 'card'); c.append(new Element('h2', title), new Element('p', description)); return c; },
  button: (label, fn) => { const b = new Element('button', label); b.click = fn; return b; },
  jsonBox: value => new Element('pre', JSON.stringify(value, null, 2)),
  settingsEditor: async () => {},
  api,
};
vm.createContext(context);
const source = fs.readFileSync(path.join(__dirname, '../core/web/app.js'), 'utf8');
vm.runInContext(source.slice(source.indexOf('views.jobs=async'), source.indexOf('// Poll pending')), context);
const all = e => [e, ...e.children.flatMap(all)];

(async () => {
  const host = new Element('div');
  await context.views.jobs(host);
  const details = all(host).find(e => e.tag === 'details');
  assert.ok(details);
  assert.equal(calls.some(c => c.url.endsWith('/trace')), false, 'trace must not load with list');
  details.open = true;
  await details.events.toggle();
  assert.equal(calls.some(c => c.url === '/jobs/job%201/trace'), true);
  assert.ok(all(details).some(e => e.textContent.includes('"ok"')));
  assert.ok(!all(host).some(e => e.textContent.includes('"trace"')));
  console.log('Lazy background-job trace UI checks passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
