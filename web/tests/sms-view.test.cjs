const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const ts = require('typescript');
const vue = require('vue');
const { randomUUID } = require('node:crypto');

// 执行真实组件脚本和 Vue 响应式逻辑，仅替换网络、通知与生命周期宿主。
const component = fs.readFileSync(path.join(__dirname, '../src/views/SmsView.vue'), 'utf8');
const source = component.match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1].replace(/^import .*;$/gm, '');
const script = ts.transpileModule(source + `
globalThis.view = {
  cardCode, card, messages, listening, countdown, verifying, errorMessage,
  latestCode, currentStep, handleVerify, startListening, stopListening, resetAll,
};`, { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText;

function harness(t) {
  t.mock.timers.enable({ apis: ['setTimeout', 'setInterval', 'Date'], now: 0 });
  const fetches = [], verifications = [], notices = [], cleanups = [], finishes = [];
  const deferred = (list, code, signal) => new Promise((resolve, reject) => list.push({ code, signal, resolve, reject }));
  const listeners = new Map();
  const context = vm.createContext({
    ref: vue.ref, computed: vue.computed, watch: vue.watch,
    onBeforeUnmount: fn => cleanups.push(fn), onMounted: fn => fn(),
    window: { addEventListener: (type, fn) => listeners.set(type, fn), removeEventListener: type => listeners.delete(type) },
    useI18n: () => ({ t: key => key }),
    ElMessage: Object.fromEntries(['success', 'warning', 'error', 'info'].map(type => [type, message => notices.push({ type, message })])),
    createSmsRoundId: randomUUID,
    finishSmsRound: async (code, roundId, reason) => { finishes.push({ code, roundId, reason }); },
    fetchSms: (code, signal, roundId) => { const result = deferred(fetches, code, signal); fetches.at(-1).roundId = roundId; return result; },
    verifySmsCard: (code, signal) => deferred(verifications, code, signal),
    AbortController, setTimeout, clearTimeout, setInterval, clearInterval, Date,
  });
  vm.runInContext(script, context);
  const view = context.view;
  function bind(code = 'SM-CARD-A', phone = 'PHONE_A') {
    view.cardCode.value = code;
    view.card.value = { code, phone };
    view.currentStep.value = 1;
  }
  t.after(() => cleanups.forEach(fn => fn()));
  return { view, fetches, verifications, notices, finishes, bind, listeners, unmount: () => cleanups.forEach(fn => fn()) };
}

const flush = async () => { await Promise.resolve(); await Promise.resolve(); };
const message = (phone, code = '123456', content = `验证码 ${code}`) => ({ phone, hasSms: true, code, content });
const waiting = phone => ({ phone, hasSms: false, code: '', content: '' });

test('slow queries never overlap; next query waits until the previous response completes', async t => {
  const h = harness(t); h.bind(); h.view.startListening();
  t.mock.timers.tick(20000);
  assert.equal(h.fetches.length, 1);
  h.fetches[0].resolve(waiting('PHONE_A')); await flush();
  t.mock.timers.tick(3999); assert.equal(h.fetches.length, 1);
  t.mock.timers.tick(1); assert.equal(h.fetches.length, 2);
});

test('switching cards aborts the old request and discards its late SMS', async t => {
  const h = harness(t); h.bind(); h.view.startListening();
  const old = h.fetches[0];
  h.view.resetAll(); h.bind('SM-CARD-B', 'PHONE_B'); h.view.startListening();
  assert.equal(old.signal.aborted, true);
  old.resolve(message('PHONE_A')); await flush();
  assert.equal(h.view.messages.value.length, 0);
  assert.equal(h.view.listening.value, true);
  h.fetches[1].resolve(message('PHONE_B', '654321')); await flush();
  assert.equal(h.view.messages.value[0].code, '654321');
  assert.equal(h.view.listening.value, false);
});

test('a failed old request cannot stop the next round or display an error', async t => {
  const h = harness(t); h.bind(); h.view.startListening(); h.view.stopListening(); h.view.startListening();
  h.fetches[0].reject(new Error('old error')); await flush();
  assert.equal(h.view.listening.value, true);
  assert.equal(h.view.errorMessage.value, '');
  assert.equal(h.notices.length, 0);
});

test('stopping or unmounting prevents late updates and further polling', async t => {
  const h = harness(t); h.bind(); h.view.startListening(); h.unmount();
  assert.equal(h.fetches[0].signal.aborted, true);
  h.fetches[0].resolve(message('PHONE_A')); await flush(); t.mock.timers.tick(20000);
  assert.equal(h.view.messages.value.length, 0);
  assert.equal(h.fetches.length, 1);
  assert.equal(h.notices.length, 0);
});

test('the wall-clock deadline aborts an in-flight query and rejects its late success', async t => {
  const h = harness(t); h.bind(); h.view.startListening();
  t.mock.timers.tick(120000);
  assert.equal(h.view.listening.value, false);
  assert.equal(h.view.countdown.value, 0);
  assert.equal(h.fetches[0].signal.aborted, true);
  h.fetches[0].resolve(message('PHONE_A')); await flush();
  assert.equal(h.view.messages.value.length, 0);
  assert.equal(h.notices.filter(n => n.message === 'sms.roundTimeout').length, 1);
});

test('a new SMS without a code does not retain the previous SMS code', async t => {
  const h = harness(t); h.bind(); h.view.startListening();
  h.fetches[0].resolve(message('PHONE_A')); await flush();
  assert.equal(h.view.latestCode.value, '123456');
  h.view.startListening(); h.fetches[1].resolve(message('PHONE_A', '', '【服务提醒】服务已开通')); await flush();
  assert.equal(h.view.messages.value.length, 2);
  assert.equal(h.view.latestCode.value, '');
});

test('a supplier failure is displayed as a query failure and adds no message', async t => {
  const h = harness(t); h.bind(); h.view.startListening();
  h.fetches[0].reject(new Error('接码号码已过期，请联系管理员')); await flush();
  assert.equal(h.view.messages.value.length, 0);
  assert.equal(h.view.listening.value, false);
  assert.match(h.view.errorMessage.value, /已过期/);
});

const badResponse = (retryable = true) => Object.assign(new Error('接码供应商响应无法识别，请联系管理员'), {
  errorCode: 'SUPPLIER_BAD_RESPONSE', retryable,
});

test('a malformed supplier response retries in the same round and clears its warning after recovery', async t => {
  const h = harness(t); h.bind(); h.view.startListening();
  h.fetches[0].reject(badResponse()); await flush();
  assert.equal(h.view.listening.value, true);
  assert.equal(h.view.messages.value.length, 0);
  assert.equal(h.view.errorMessage.value, 'sms.supplierRetrying');
  assert.equal(h.finishes.length, 0);
  t.mock.timers.tick(3999); assert.equal(h.fetches.length, 1);
  t.mock.timers.tick(1); assert.equal(h.fetches[1].roundId, h.fetches[0].roundId);
  h.fetches[1].resolve(waiting('PHONE_A')); await flush();
  assert.equal(h.view.errorMessage.value, '');
  t.mock.timers.tick(4000);
  h.fetches[2].resolve(message('PHONE_A')); await flush();
  assert.equal(h.view.latestCode.value, '123456');
  assert.equal(h.view.listening.value, false);
});

test('malformed response retries stop after three errors even when waiting responses occur between them', async t => {
  const h = harness(t); h.bind(); h.view.startListening();
  for (let i = 0; i < 3; i++) {
    h.fetches.at(-1).reject(badResponse()); await flush();
    if (i < 2) {
      t.mock.timers.tick(4000); h.fetches.at(-1).resolve(waiting('PHONE_A')); await flush();
      t.mock.timers.tick(4000);
    }
  }
  assert.equal(h.view.listening.value, false);
  assert.match(h.view.errorMessage.value, /无法识别/);
  assert.equal(h.view.messages.value.length, 0);
  t.mock.timers.tick(20000); assert.equal(h.fetches.length, 5);
});

test('nonretryable bad responses stop immediately', async t => {
  const h = harness(t); h.bind(); h.view.startListening();
  h.fetches[0].reject(badResponse(false)); await flush();
  assert.equal(h.view.listening.value, false);
  t.mock.timers.tick(4000); assert.equal(h.fetches.length, 1);
});

test('switching cards during a recovery delay prevents the old retry and resets its error budget', async t => {
  const h = harness(t); h.bind(); h.view.startListening();
  h.fetches[0].reject(badResponse()); await flush();
  h.view.resetAll(); h.bind('SM-CARD-B', 'PHONE_B'); h.view.startListening();
  h.fetches[1].reject(badResponse()); await flush();
  t.mock.timers.tick(4000);
  assert.equal(h.fetches.length, 3);
  assert.equal(h.fetches[2].code, 'SM-CARD-B');
  assert.equal(h.view.listening.value, true);
});

test('a recovery delay cannot extend the original listening deadline', async t => {
  const h = harness(t); h.bind(); h.view.startListening();
  t.mock.timers.tick(119000); h.fetches[0].reject(badResponse()); await flush();
  t.mock.timers.tick(1000);
  assert.equal(h.view.listening.value, false);
  assert.equal(h.finishes[0].reason, 'timeout');
  t.mock.timers.tick(4000); assert.equal(h.fetches.length, 1);
  assert.equal(h.view.errorMessage.value, '');
});

test('a response for a different phone is rejected', async t => {
  const h = harness(t); h.bind(); h.view.startListening();
  h.fetches[0].resolve(message('PHONE_B')); await flush();
  assert.equal(h.view.messages.value.length, 0);
  assert.equal(h.view.errorMessage.value, 'sms.phoneMismatch');
});

test('editing a code during verification invalidates the old success and allows a new verification', async t => {
  const h = harness(t);
  h.view.cardCode.value = 'SM-CARD-A'; const oldVerify = h.view.handleVerify();
  h.view.cardCode.value = 'SM-CARD-B';
  assert.equal(h.verifications[0].signal.aborted, true);
  const newVerify = h.view.handleVerify();
  h.verifications[0].resolve({ code: 'SM-CARD-A', phone: 'PHONE_A' }); await oldVerify;
  assert.equal(h.view.card.value, null);
  assert.equal(h.view.verifying.value, true);
  h.verifications[1].resolve({ code: 'SM-CARD-B', phone: 'PHONE_B' }); await newVerify;
  assert.equal(h.view.card.value.phone, 'PHONE_B');
  assert.equal(h.view.verifying.value, false);
});

test('all polls in one listen share a round ID; a restarted listen gets a fresh ID', async t => {
  const h = harness(t); h.bind(); h.view.startListening();
  const firstId = h.fetches[0].roundId;
  assert.match(firstId, /^[0-9a-f-]{36}$/);
  h.fetches[0].resolve(waiting('PHONE_A')); await flush(); t.mock.timers.tick(4000);
  assert.equal(h.fetches[1].roundId, firstId);
  h.view.stopListening(); h.view.startListening();
  assert.notEqual(h.fetches[2].roundId, firstId);
  assert.equal(h.finishes[0].roundId, firstId);
  assert.equal(h.finishes[0].reason, 'cancelled');
});

test('a previously recorded SMS is labelled as history and does not end the listen or expose a new code', async t => {
  const h = harness(t); h.bind(); h.view.startListening();
  h.fetches[0].resolve({ ...message('PHONE_A'), isNew: false }); await flush();
  assert.equal(h.view.listening.value, true);
  assert.equal(h.view.messages.value[0].historical, true);
  assert.equal(h.view.latestCode.value, '');
  assert.equal(h.notices.length, 0);
  t.mock.timers.tick(4000);
  h.fetches[1].resolve({ ...message('PHONE_A', '654321'), isNew: true }); await flush();
  assert.equal(h.view.listening.value, false);
  assert.equal(h.view.latestCode.value, '654321');
});

test('timeout reports its round without cancelling the statistical timeout', async t => {
  const h = harness(t); h.bind(); h.view.startListening(); t.mock.timers.tick(120000);
  assert.equal(h.finishes.length, 1);
  assert.equal(h.finishes[0].reason, 'timeout');
  assert.equal(h.finishes[0].roundId, h.fetches[0].roundId);
});


test('ordinary SMS keeps polling in the same round until a new verification code arrives', async t => {
  const h = harness(t); h.bind(); h.view.startListening();
  h.fetches[0].resolve({ ...message('PHONE_A', '', '服务已开通'), isNew: true }); await flush();
  assert.equal(h.view.listening.value, true);
  assert.equal(h.finishes.length, 0);
  t.mock.timers.tick(4000);
  assert.equal(h.fetches[1].roundId, h.fetches[0].roundId);
  h.fetches[1].resolve({ ...message('PHONE_A', '654321'), isNew: true }); await flush();
  assert.equal(h.view.latestCode.value, '654321');
  assert.equal(h.view.listening.value, false);
});

test('pagehide cancels the active round once, aborts polling and cleans up on unmount', async t => {
  const h = harness(t); h.bind(); h.view.startListening();
  h.listeners.get('pagehide')(); h.listeners.get('pagehide')();
  assert.equal(h.finishes.length, 1);
  assert.equal(h.finishes[0].reason, 'cancelled');
  assert.equal(h.fetches[0].signal.aborted, true);
  h.fetches[0].resolve(message('PHONE_A')); await flush();
  assert.equal(h.view.messages.value.length, 0);
  h.unmount(); assert.equal(h.listeners.has('pagehide'), false);
});
