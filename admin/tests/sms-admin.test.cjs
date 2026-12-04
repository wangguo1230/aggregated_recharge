const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const ts = require('typescript');
const vue = require('vue');

const component = fs.readFileSync(path.join(__dirname, '../src/views/AdminView.vue'), 'utf8');
let source = component.match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1];
const parsed = ts.createSourceFile('AdminView.ts', source, ts.ScriptTarget.Latest, true);
for (const declaration of [...parsed.statements].reverse().filter(ts.isImportDeclaration)) {
  source = source.slice(0, declaration.getStart(parsed)) + source.slice(declaration.end);
}
const script = ts.transpileModule(source + `
globalThis.view = {
  authed, smsMappings, smsTotal, smsPage, smsSearch, smsSelected, smsAppliedSearch,
  loadSmsMappings, exportSmsDual, handleLogout,
};`, { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText;

function harness(t) {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const lists = [], exports = [], downloads = [], blobs = [];
  const context = vm.createContext({
    ref: vue.ref, computed: vue.computed, onMounted: () => {},
    ElMessage: { success() {}, error() {}, warning() {} }, ElMessageBox: {},
    setAdminToken() {}, Blob, setTimeout,
    listSmsMappings: (q, offset, limit) => new Promise((resolve, reject) => lists.push({ q, offset, limit, resolve, reject })),
    exportSmsMappings: q => new Promise((resolve, reject) => exports.push({ q, resolve, reject })),
    URL: { createObjectURL(blob) { blobs.push(blob); return 'blob:test'; }, revokeObjectURL() {} },
    document: {
      body: { appendChild() {} },
      createElement: () => ({ click() { downloads.push(this.download); }, remove() {} }),
    },
  });
  vm.runInContext(script, context);
  const view = context.view;
  view.authed.value = true;
  return { view, lists, exports, downloads, blobs };
}

const flush = async () => { await Promise.resolve(); await Promise.resolve(); };
const row = (id, externalCode = `SM-TEST-${id}`) => ({ id, externalCode, realCard: `15550001111----https://sms.example.invalid/${id}` });

test('list requests use page offsets and display the full count', async t => {
  const h = harness(t); h.view.smsPage.value = 2; h.view.smsSearch.value = '1555';
  const pending = h.view.loadSmsMappings();
  assert.equal(h.lists[0].q, '1555');
  assert.equal(h.lists[0].offset, 100);
  assert.equal(h.lists[0].limit, 100);
  h.lists[0].resolve({ items: [row(1)], total: 505 }); await pending;
  assert.equal(h.view.smsTotal.value, 505);
  assert.equal(h.view.smsMappings.value.length, 1);
});

test('a slower previous search cannot replace newer search results', async t => {
  const h = harness(t); h.view.smsSearch.value = 'first'; const first = h.view.loadSmsMappings();
  h.view.smsSearch.value = 'second'; const second = h.view.loadSmsMappings();
  h.lists[1].resolve({ items: [row(2)], total: 1 }); await second;
  h.lists[0].resolve({ items: [row(1)], total: 10 }); await first;
  assert.equal(h.view.smsMappings.value[0].id, 2);
  assert.equal(h.view.smsAppliedSearch.value, 'second');
  assert.equal(h.view.smsTotal.value, 1);
});

test('logout prevents in-flight lists from repopulating sensitive records', async t => {
  const h = harness(t); const pending = h.view.loadSmsMappings(); h.view.handleLogout();
  h.lists[0].resolve({ items: [row(1)], total: 1 }); await pending;
  assert.equal(h.view.smsMappings.value.length, 0);
  assert.equal(h.view.smsTotal.value, 0);
});

test('deleting the last page causes a reload of the last valid page', async t => {
  const h = harness(t); h.view.smsPage.value = 2;
  const pending = h.view.loadSmsMappings();
  h.lists[0].resolve({ items: [], total: 100 }); await flush();
  assert.equal(h.view.smsPage.value, 1);
  assert.equal(h.lists.length, 2);
  h.lists[1].resolve({ items: [row(1)], total: 100 }); await pending;
  assert.equal(h.view.smsMappings.value.length, 1);
});

test('export all uses the server with the applied filter instead of the visible page', async t => {
  const h = harness(t); h.view.smsMappings.value = [row(1)]; h.view.smsTotal.value = 505;
  h.view.smsAppliedSearch.value = 'applied'; h.view.smsSearch.value = 'unsubmitted';
  const pending = h.view.exportSmsDual();
  assert.equal(h.exports[0].q, 'applied');
  h.exports[0].resolve(new Blob(['all 505 rows'])); await pending;
  assert.equal(await h.blobs[0].text(), 'all 505 rows');
  assert.equal(h.downloads[0], 'sms-dual-all.csv');
});

test('export selected only includes selected rows and does not fetch all records', async t => {
  const h = harness(t); h.view.smsSelected.value = [row(7)]; h.view.smsMappings.value = [row(1), row(7)];
  await h.view.exportSmsDual();
  assert.equal(h.exports.length, 0);
  const text = await h.blobs[0].text();
  assert.match(text, /SM-TEST-7/);
  assert.doesNotMatch(text, /SM-TEST-1/);
  assert.equal(h.downloads[0], 'sms-dual-selected-1.csv');
});
