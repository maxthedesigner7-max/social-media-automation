import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { after, before, describe, it } from 'node:test';

import { createServer, HttpError, MAX_IMAGE_BYTES } from '../server.mjs';

const TOKEN = 'a-long-enough-test-token';
const GROUP = '120363012345678901@g.us';

let server, port, dir, postersDir, outside, calls;

const fakeWa = {
  async status() { return { state: 'connected', qr: null, me: '971551872442' }; },
  async groups() { return [{ jid: GROUP, name: 'Tenants', size: 12 }]; },
  async sendGroup(args) { calls.push(args); return { id: 'MSG1' }; },
  async logout() { calls.push('logout'); },
};

function call(method, url, { headers = {}, body, raw } = {}) {
  return new Promise((resolve, reject) => {
    const payload = raw ?? (body === undefined ? undefined : JSON.stringify(body));
    const req = http.request({ host: '127.0.0.1', port, method, path: url, headers: { 'X-Bridge-Token': TOKEN, ...headers } }, (res) => {
      let text = '';
      res.on('data', (c) => (text += c));
      res.on('end', () => resolve({ status: res.statusCode, json: text ? JSON.parse(text) : null, headers: res.headers }));
    });
    req.on('error', reject);
    if (payload !== undefined) req.write(payload);
    req.end();
  });
}

before(async () => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), 'wa-bridge-'));
  postersDir = path.join(dir, 'posters');
  outside = path.join(dir, 'outside');
  fs.mkdirSync(postersDir);
  fs.mkdirSync(outside);
  fs.writeFileSync(path.join(postersDir, 'ok.png'), 'png-bytes');
  fs.writeFileSync(path.join(postersDir, 'notes.txt'), 'text');
  fs.writeFileSync(path.join(outside, 'secret.png'), 'secret');
  fs.symlinkSync(path.join(outside, 'secret.png'), path.join(postersDir, 'link.png'));
  fs.writeFileSync(path.join(postersDir, 'big.png'), Buffer.alloc(MAX_IMAGE_BYTES + 1));
  server = createServer({ wa: fakeWa, token: TOKEN, postersDir });
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  port = server.address().port;
});
after(() => { server.close(); fs.rmSync(dir, { recursive: true, force: true }); });

describe('who may ask', () => {
  it('refuses a missing or wrong secret and answers the right one', async () => {
    assert.equal((await call('GET', '/status', { headers: { 'X-Bridge-Token': '' } })).status, 401);
    assert.equal((await call('GET', '/status', { headers: { 'X-Bridge-Token': 'nope' } })).status, 401);
    const ok = await call('GET', '/status');
    assert.equal(ok.status, 200);
    assert.deepEqual(ok.json, { state: 'connected', qr: null, me: '971551872442' });
    assert.equal(ok.headers['cache-control'], 'no-store');
  });

  it('refuses requests that come from a web page (Origin header)', async () => {
    const r = await call('GET', '/status', { headers: { Origin: 'https://evil.example' } });
    assert.equal(r.status, 403);
  });

  it('refuses a Host header that is not localhost (DNS rebinding)', async () => {
    const r = await call('GET', '/status', { headers: { Host: 'evil.example' } });
    assert.equal(r.status, 403);
    assert.equal((await call('GET', '/status', { headers: { Host: 'localhost:5057' } })).status, 200);
  });

  it('needs a real token to start', () => {
    assert.throws(() => createServer({ wa: fakeWa, token: 'short', postersDir }), /token/);
  });
});

describe('sending', () => {
  it('sends a poster and caption to a group', async () => {
    calls = [];
    const r = await call('POST', '/send', { body: { jid: GROUP, text: 'Hello', image_path: path.join(postersDir, 'ok.png') } });
    assert.equal(r.status, 200);
    assert.deepEqual(r.json, { ok: true, id: 'MSG1' });
    assert.deepEqual(calls, [{ jid: GROUP, text: 'Hello', imagePath: fs.realpathSync(path.join(postersDir, 'ok.png')) }]);
  });

  it('sends plain text when there is no image', async () => {
    calls = [];
    assert.equal((await call('POST', '/send', { body: { jid: GROUP, text: 'Just words' } })).status, 200);
    assert.equal(calls[0].imagePath, null);
  });

  it('never messages individuals, broadcasts or malformed ids', async () => {
    calls = [];
    for (const jid of ['971551872442@s.whatsapp.net', 'status@broadcast', '123@g.us', `${GROUP}\n`, '', null, 5, '../x@g.us']) {
      const r = await call('POST', '/send', { body: { jid, text: 'x' } });
      assert.equal(r.status, 400, String(jid));
    }
    assert.equal((await call('POST', '/send', { body: { jid: '12345678-1234567890@g.us', text: 'old style id' } })).status, 200);
    assert.equal(calls.length, 1);
  });

  it('checks the text', async () => {
    for (const text of ['', '   ', 'x'.repeat(4001), null, 7]) {
      assert.equal((await call('POST', '/send', { body: { jid: GROUP, text } })).status, 400, String(text).slice(0, 10));
    }
  });

  it('only attaches real poster images from the posters folder', async () => {
    calls = [];
    const bad = [
      path.join(outside, 'secret.png'),          // outside the folder
      path.join(postersDir, 'link.png'),         // symlink pointing outside
      path.join(postersDir, '..', 'outside', 'secret.png'),
      path.join(postersDir, 'notes.txt'),        // not an image
      path.join(postersDir, 'big.png'),          // too big
      path.join(postersDir, 'missing.png'),
      postersDir,                                // a directory
      '/etc/hosts', '', 5,
    ];
    for (const image_path of bad) {
      const r = await call('POST', '/send', { body: { jid: GROUP, text: 'x', image_path } });
      assert.equal(r.status, 400, String(image_path));
    }
    assert.equal(calls.length, 0);
  });

  it('rejects bad bodies', async () => {
    assert.equal((await call('POST', '/send', { raw: '{not json' })).status, 400);
    assert.equal((await call('POST', '/send', { raw: '[]' })).status, 400);
    assert.equal((await call('POST', '/send', { raw: 'null' })).status, 400);
    assert.equal((await call('POST', '/send', { raw: JSON.stringify({ jid: GROUP, text: 'x'.repeat(70000) }) })).status, 413);
  });
});

describe('everything else', () => {
  it('lists groups', async () => {
    const r = await call('GET', '/groups');
    assert.deepEqual(r.json, { groups: [{ jid: GROUP, name: 'Tenants', size: 12 }] });
  });

  it('logs out', async () => {
    calls = [];
    assert.equal((await call('POST', '/logout')).status, 200);
    assert.deepEqual(calls, ['logout']);
  });

  it('answers 404 for unknown paths and 405 for the wrong method', async () => {
    assert.equal((await call('GET', '/nothing')).status, 404);
    assert.equal((await call('GET', '/send')).status, 405);
    assert.equal((await call('POST', '/status')).status, 405);
  });

  it('passes on a clean error from WhatsApp and hides stack traces from unexpected ones', async () => {
    const failing = createServer({
      token: TOKEN, postersDir,
      wa: { ...fakeWa, groups: async () => { throw new HttpError(409, 'WhatsApp is not connected'); }, status: async () => { throw new Error('boom'); } },
    });
    await new Promise((r) => failing.listen(0, '127.0.0.1', r));
    const other = failing.address().port;
    const get = (p) => new Promise((resolve) => http.get({ host: '127.0.0.1', port: other, path: p, headers: { 'X-Bridge-Token': TOKEN } }, (res) => {
      let t = ''; res.on('data', (c) => (t += c)); res.on('end', () => resolve({ status: res.statusCode, json: JSON.parse(t) }));
    }));
    const conflict = await get('/groups');
    assert.equal(conflict.status, 409);
    assert.equal(conflict.json.error, 'WhatsApp is not connected');
    const broken = await get('/status');
    assert.equal(broken.status, 500);
    assert.match(broken.json.error, /boom/);
    assert.ok(!('stack' in broken.json) && !broken.json.error.includes(' at '));
    failing.close();
  });
});
