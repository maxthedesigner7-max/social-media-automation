import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { HIDDEN, hideSessionKeys, holdsKeys } from '../quiet_keys.mjs';

class SessionEntry {           // named like libsignal's, which is what it prints when a session opens or closes
  constructor() {
    this.currentRatchet = { rootKey: Buffer.alloc(32, 1), ephemeralKeyPair: { privKey: Buffer.alloc(32, 2) } };
  }
}

function fakeConsole() {
  const seen = [];
  const target = {};
  for (const level of ['log', 'info', 'warn', 'error', 'debug']) target[level] = (...args) => seen.push([level, ...args]);
  hideSessionKeys(target);
  return { target, seen };
}

describe('session keys never reach the log', () => {
  it('replaces a session printed by the encryption library, keeping the message', () => {
    const { target, seen } = fakeConsole();
    target.info('Closing session:', new SessionEntry());
    target.warn('Session already closed', { indexInfo: { baseKey: Buffer.alloc(33) } });
    assert.deepEqual(seen, [['info', 'Closing session:', HIDDEN], ['warn', 'Session already closed', HIDDEN]]);
  });

  it('finds keys nested a few levels down, but leaves everything else alone', () => {
    assert.equal(holdsKeys({ a: { b: { privKey: 'x' } } }), true);
    const { target, seen } = fakeConsole();
    const plain = { state: 'connected', groups: 3 };
    target.log('2026-09-23T12:00:00Z', 'Linked as', '971500000000', plain, Buffer.from('hello'));
    assert.deepEqual(seen, [['log', '2026-09-23T12:00:00Z', 'Linked as', '971500000000', plain, Buffer.from('hello')]]);
  });
});
