import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { setImmediate } from 'node:timers/promises';
import { runInNewContext } from 'node:vm';

const source = readFileSync(new URL('../docsweep/server/static/edit.js', import.meta.url), 'utf8');
const digest = async (algorithm, data) => createHash(algorithm).update(data).digest();

async function editor(crypto = { subtle: { digest } }) {
  const raw = { content: 'A', mtime: 1 };
  const ta = {}, label = {}, handlers = {};
  const posts = [], prompts = [], alerts = [];
  const fields = Object.create(null);
  const section = { querySelector: s => (fields[s] ??= {}) };
  const owner = section.querySelector("[data-bind='owner']");
  const addEventListener = (type, fn) => { handlers[type] = fn; };
  const document = {
    body: { dataset: {} }, addEventListener,
    querySelector: s => ({
      '.ep-textarea': ta, '.ep-mtime': label, '.ep-okf': section, ".ep-okf [data-bind='owner']": owner,
    })[s],
  };
  const window = {
    addEventListener, alert: msg => alerts.push(msg),
    confirm(msg) { prompts.push(msg); return msg !== 'discard_confirm'; },
  };
  function fetch(url, options) {
    if (options.method !== 'POST') return raw.pending || Response.json(raw);
    return new Promise((resolve, reject) => {
      posts.push({ url, form: new URLSearchParams(options.body), resolve, reject });
    });
  }
  runInNewContext(source, { window, document, fetch, crypto, TextEncoder, URLSearchParams, DS_T: k => k });
  const open = path => window.__docsweepLoadEditPane({ dataset: { path } });
  await open('one.md');
  return {
    ta, label, posts, prompts, alerts, open, window, raw, owner,
    click: action => handlers.click({
      target: { closest: s => s === `[data-action='${action}']` }, preventDefault() {},
    }),
    save: () => handlers.keydown({ ctrlKey: true, key: 's', target: { closest: () => ({}) }, preventDefault() {} }),
    dirty() {
      const e = new Event('beforeunload', { cancelable: true });
      handlers.beforeunload(e);
      return e.defaultPrevented;
    },
  };
}

async function reply(post, text, mtime = 2) {
  const hash = createHash('sha256').update(text).digest('hex');
  post.resolve(Response.json({ new_mtime: mtime, new_sha256: hash }));
  await setImmediate();
}

test('保存中の追記は未保存のまま残り、次の保存は更新後の mtime を使う', async () => {
  const e = await editor();
  e.ta.value = 'B\nx';
  e.save();
  e.ta.value += '追記';
  assert.equal(e.posts[0].form.get('content'), 'B\nx');
  await reply(e.posts[0], 'B\r\nx');
  assert.equal(e.dirty(), true);
  assert.equal(e.label.textContent, 'mtime_label');
  await e.open('two.md');
  assert.equal(e.prompts.at(-1), 'discard_confirm');
  assert.equal(e.ta.value, 'B\nx追記');
  e.save();
  assert.match(e.prompts.at(-1), /- x\n\+ x追記/);
  assert.equal(e.posts[1].form.get('expected_mtime'), '2');
  assert.equal(e.posts[1].form.get('content'), 'B\nx追記');
  await reply(e.posts[1], 'B\r\nx追記', 3);
  assert.equal(e.dirty(), false);
  assert.equal(e.label.textContent, 'saved_mtime');
});

test('同じカードを開き直しても古い応答は新しい保存を解除しない', async () => {
  const e = await editor();
  e.ta.value = 'B';
  e.save();
  e.ta.value = 'A';
  assert.equal(e.dirty(), true);
  e.window.confirm = () => true;
  await e.open('one.md');
  e.ta.value = 'C';
  e.save();
  await reply(e.posts[0], 'B', 9);
  e.save();
  assert.equal(e.posts.length, 2);
  await reply(e.posts[1], 'C');
  assert.equal(e.dirty(), false);
});

test('競合とハッシュ不一致では保存基準も mtime も進めず、再試行できる', async () => {
  const e = await editor();
  e.ta.value = 'B';
  e.save();
  e.posts[0].resolve(Response.json({}, { status: 409 }));
  await setImmediate();
  e.save();
  await reply(e.posts[1], 'other');
  assert.deepEqual(e.alerts, ['save_conflict', 'save_unconfirmed']);
  assert.equal(e.dirty(), true);
  e.save();
  assert.equal(e.posts[2].form.get('expected_mtime'), '1');
  e.posts[2].reject(new TypeError('offline'));
  await setImmediate();
  assert.equal(e.dirty(), true);
  e.save();
  await reply(e.posts[3], 'B');
  assert.equal(e.dirty(), false);
});

test('Web Crypto がなければ読み返した本文と mtime を確認し、編集中の値を守る', async () => {
  const e = await editor(null);
  e.ta.value = 'B\n';
  e.save();
  await reply(e.posts[0], 'B\r\n');
  assert.equal(e.dirty(), true);
  assert.equal(e.ta.value, 'B\n');
  e.save();
  Object.assign(e.raw, { content: 'B\r\n', mtime: 2 });
  await reply(e.posts[1], 'B\r\n');
  assert.equal(e.dirty(), false);
});

for (const action of ['save-okf', 'claim']) {
  test(`${action}で再読込まで本文入力と二重送信を止め、完了後に解除する`, async () => {
    const e = await editor();
    e.click(action);
    assert.equal(e.ta.readOnly, true);
    e.save();
    e.click('claim');
    e.click('save-okf');
    assert.equal(e.posts.length, 1);
    const count = action === 'save-okf' ? 4 : 1;
    let finishRead;
    e.raw.pending = new Promise(resolve => { finishRead = resolve; });
    for (let i = 0; i < count; i++) {
      assert.equal(e.ta.readOnly, true);
      assert.equal(e.posts[i].form.get('expected_mtime'), String(i + 1));
      await reply(e.posts[i], 'updated', i + 2);
    }
    assert.equal(e.ta.readOnly, true);
    assert.equal(e.ta.value, 'A');
    finishRead(Response.json({ content: 'updated', mtime: count + 1 }));
    await setImmediate();
    assert.equal(e.ta.value, 'updated');
    assert.equal(e.ta.readOnly, false);
    e.ta.value += '追記';
    e.save();
    assert.equal(e.posts[count].url, '/api/cards/content');
    assert.equal(e.posts[count].form.get('expected_mtime'), String(count + 1));
    assert.equal(e.ta.readOnly, false);
  });

  test(`${action}の応答は別カードと同じカードの再選択後に破棄する`, async () => {
    for (const path of ['two.md', 'one.md']) {
      const e = await editor();
      e.click(action);
      e.raw.mtime = 7;
      await e.open(path);
      e.ta.value = 'draft';
      e.owner.value = 'new';
      await reply(e.posts[0], 'old', 9);
      assert.equal(e.posts.length, 1);
      assert.equal(e.ta.value, 'draft');
      assert.equal(e.owner.value, 'new');
      e.save();
      assert.equal(e.posts[1].form.get('expected_mtime'), '7');
    }
  });

  test(`${action}の古い失敗で新しい操作を解除せず、通信断でも再試行できる`, async () => {
    const e = await editor();
    e.click(action);
    await e.open('one.md');
    e.click(action);
    e.posts[0].resolve(Response.json({}, { status: 409 }));
    await setImmediate();
    assert.deepEqual(e.alerts, []);
    assert.equal(e.ta.readOnly, true);
    e.posts[1].reject(new TypeError('offline'));
    await setImmediate();
    assert.equal(e.ta.readOnly, false);
    e.click(action);
    assert.equal(e.posts.length, 3);
  });
}
