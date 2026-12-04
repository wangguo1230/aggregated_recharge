const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const ts = require('typescript');

function harness() {
  const posts = [], finishes = [];
  const context = vm.createContext({
    exports: {},
    require: () => ({ createApiClient: () => ({ post: async (...args) => {
      posts.push(args); return { data: { ok: true, phone: 'PHONE_A', hasSms: true, code: '123456', content: '验证码 123456', isNew: false } };
    } }) }),
    fetch: async (...args) => { finishes.push(args); },
    crypto: { getRandomValues(bytes) { bytes.fill(1); return bytes; } },
    Uint8Array,
  });
  const source = fs.readFileSync(path.join(__dirname, '../src/api/sms.ts'), 'utf8');
  vm.runInContext(ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS } }).outputText, context);
  return { api: context.exports, posts, finishes };
}

test('HTTP/IP clients can create a UUID without crypto.randomUUID', () => {
  const h = harness();
  assert.match(h.api.createSmsRoundId(), /^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/);
});

test('SMS fetch sends its round ID and preserves the server duplicate flag', async () => {
  const h = harness(); const controller = new AbortController();
  const result = await h.api.fetchSms('SM-CARD-A', controller.signal, 'round-id');
  assert.equal(h.posts[0][1].roundId, 'round-id');
  assert.equal(h.posts[0][2].signal, controller.signal);
  assert.equal(result.isNew, false);
});

test('finish uses keepalive and sends only the bound code, round and reason', async () => {
  const h = harness(); await h.api.finishSmsRound('SM-CARD-A', 'round-id', 'timeout');
  assert.equal(h.finishes[0][0], '/api/sms/round/finish');
  assert.equal(h.finishes[0][1].keepalive, true);
  assert.deepEqual(JSON.parse(h.finishes[0][1].body), { cardCode: 'SM-CARD-A', roundId: 'round-id', reason: 'timeout' });
});
