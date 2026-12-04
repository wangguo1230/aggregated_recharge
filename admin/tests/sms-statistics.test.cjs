const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const ts = require('typescript');
const vue = require('vue');

const component = fs.readFileSync(path.join(__dirname, '../src/components/SmsStatisticsPanel.vue'), 'utf8');
let source = component.match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1];
const parsed = ts.createSourceFile('SmsStatisticsPanel.ts', source, ts.ScriptTarget.Latest, true);
for (const declaration of [...parsed.statements].reverse().filter(ts.isImportDeclaration)) {
  source = source.slice(0, declaration.getStart(parsed)) + source.slice(declaration.end);
}
const script = ts.transpileModule(source + `
globalThis.view = { stats, loading, error, bucket, sort, period, periodLabel, untestedLabel, minimumSamples, page, search, appliedSearch, loadStatistics, chooseBucket, applySearch, resetAndLoad };`, { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText;

function harness(t) {
  t.mock.timers.enable({ apis: ['setInterval'] });
  const pending = [], mounted = [], cleanups = [];
  const document = { visibilityState: 'visible' };
  const context = vm.createContext({
    ref: vue.ref, computed: vue.computed, onMounted: fn => mounted.push(fn),
    onBeforeUnmount: fn => cleanups.push(fn), defineEmits: () => () => {},
    getNumberStatistics: (options, signal) => new Promise((resolve, reject) => pending.push({ options, signal, resolve, reject })),
    AbortController, setInterval, clearInterval, document,
    window: { innerWidth: 1440, addEventListener() {}, removeEventListener() {} },
  });
  vm.runInContext(script, context);
  t.after(() => cleanups.forEach(fn => fn()));
  return { view: context.view, pending, document, mount: () => mounted.forEach(fn => fn()), unmount: () => cleanups.forEach(fn => fn()) };
}

const result = (count = 0) => ({ ok: true, summary: { totalNumbers: count }, items: [], leaders: [], attention: [], total: count, minimumSamples: 3, generatedAt: '2026-12-04T04:00:00Z' });
const flush = async () => { await Promise.resolve(); await Promise.resolve(); };

test('statistics start with no fabricated counters and default to three samples', async t => {
  const h = harness(t);
  assert.equal(h.view.stats.value, null);
  const pending = h.view.loadStatistics();
  assert.equal(h.pending[0].options.minimumSamples, 3);
  assert.equal(h.pending[0].options.bucket, 'all');
  h.pending[0].resolve(result()); await pending;
  assert.equal(h.view.stats.value.summary.totalNumbers, 0);
  assert.equal(h.view.error.value, '');
});

test('changing number category resets pagination and aborts the old result', async t => {
  const h = harness(t); h.view.page.value = 3;
  const old = h.view.loadStatistics(); h.view.chooseBucket('no_code');
  assert.equal(h.pending[0].signal.aborted, true);
  assert.equal(h.pending[1].options.bucket, 'no_code');
  assert.equal(h.pending[1].options.offset, 0);
  h.pending[1].resolve(result(4)); await flush();
  h.pending[0].resolve(result(100)); await old;
  assert.equal(h.view.stats.value.summary.totalNumbers, 4);
});

test('a failed refresh preserves the previous result and explains it', async t => {
  const h = harness(t); const first = h.view.loadStatistics();
  h.pending[0].resolve(result(17)); await first;
  const refresh = h.view.loadStatistics(); h.pending[1].reject(new Error('服务暂时不可用')); await refresh;
  assert.equal(h.view.stats.value.summary.totalNumbers, 17);
  assert.match(h.view.error.value, /保留上次/);
  assert.equal(h.view.loading.value, false);
});

test('unmount aborts the request and prevents a late result from writing state', async t => {
  const h = harness(t); const first = h.view.loadStatistics(); h.unmount();
  assert.equal(h.pending[0].signal.aborted, true);
  h.pending[0].resolve(result(100)); await first;
  assert.equal(h.view.stats.value, null);
});

test('auto-refresh skips hidden pages and in-flight requests', async t => {
  const h = harness(t); h.mount(); t.mock.timers.tick(30000);
  assert.equal(h.pending.length, 1);
  h.pending[0].resolve(result(1)); await flush();
  h.document.visibilityState = 'hidden'; t.mock.timers.tick(30000);
  assert.equal(h.pending.length, 1);
  h.document.visibilityState = 'visible'; t.mock.timers.tick(30000);
  assert.equal(h.pending.length, 2);
});

test('phone search and sample threshold are sent to the statistics API', async t => {
  const h = harness(t); h.view.search.value = '+15550001111'; h.view.minimumSamples.value = 10;
  h.view.applySearch();
  assert.equal(h.pending[0].options.q, '+15550001111');
  assert.equal(h.pending[0].options.minimumSamples, 10);
  assert.equal(h.pending[0].options.limit, 50);
  h.pending[0].resolve(result()); await flush();
});


test('period changes reset pagination and preserve the loaded period label on failure', async t => {
  const h = harness(t); const first = h.view.loadStatistics();
  assert.equal(h.pending[0].options.period, 'all');
  h.pending[0].resolve({ ...result(10), period: 'all' }); await first;
  h.view.page.value = 3; h.view.period.value = '7d'; h.view.resetAndLoad();
  assert.equal(h.pending[1].options.period, '7d');
  assert.equal(h.pending[1].options.offset, 0);
  h.pending[1].reject(new Error('网络异常')); await flush();
  assert.equal(h.view.periodLabel.value, '全部累计');
  assert.equal(h.view.untestedLabel.value, '尚未使用');
  const retry = h.view.loadStatistics();
  h.pending[2].resolve({ ...result(10), period: '7d' }); await retry;
  assert.equal(h.view.periodLabel.value, '近 7 天');
  assert.equal(h.view.untestedLabel.value, '本期无记录');
});
