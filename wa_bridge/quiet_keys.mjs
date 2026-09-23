// libsignal (used by Baileys for WhatsApp's encryption) prints whole encryption sessions - private keys included - to
// the console when it opens or closes one ("Closing session:", SessionEntry {...}). The dashboard saves this helper's
// output to logs/wa_bridge.log, so those keys would end up in a log file. This keeps every message but replaces any
// value that holds session keys with a placeholder.

const KEY_FIELDS = new Set(['privKey', 'rootKey', 'chainKey', 'currentRatchet', 'ephemeralKeyPair', 'indexInfo',
  'pendingPreKey', 'lastRemoteEphemeralKey']);
const KEY_CLASSES = new Set(['SessionEntry', 'SessionRecord']);
export const HIDDEN = '[session keys hidden]';

export function holdsKeys(value, depth = 0) {
  if (!value || typeof value !== 'object' || depth > 4 || Buffer.isBuffer(value)) return false;
  if (KEY_CLASSES.has(value.constructor?.name)) return true;
  return Object.keys(value).some((key) => KEY_FIELDS.has(key) || holdsKeys(value[key], depth + 1));
}

export function hideSessionKeys(target = console) {
  for (const level of ['log', 'info', 'warn', 'error', 'debug']) {
    const original = target[level].bind(target);
    target[level] = (...args) => original(...args.map((arg) => (holdsKeys(arg) ? HIDDEN : arg)));
  }
}
