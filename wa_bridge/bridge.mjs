// Local WhatsApp helper for the Swiss Properties dashboard: links ONE number (QR code) and posts into groups.
// Started by the dashboard (or `npm start`). Listens on 127.0.0.1 only. Configuration comes from the environment:
//   WA_BRIDGE_PORT         default 5057
//   WA_BRIDGE_TOKEN_FILE   file holding the shared secret (created by the dashboard)
//   WA_BRIDGE_POSTERS_DIR  the only folder images may be sent from
//   WA_BRIDGE_AUTH_DIR     where the WhatsApp login lives (treat like a password; git-ignored)
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import makeWASocket, { Browsers, DisconnectReason, fetchLatestBaileysVersion, useMultiFileAuthState } from '@whiskeysockets/baileys';
import pino from 'pino';

import { hideSessionKeys } from './quiet_keys.mjs';
import { createServer, HttpError } from './server.mjs';

hideSessionKeys(); // before anything connects: the encryption library prints session keys otherwise

const here = path.dirname(fileURLToPath(import.meta.url));
const port = Number(process.env.WA_BRIDGE_PORT || 5057);
const authDir = path.resolve(process.env.WA_BRIDGE_AUTH_DIR || path.join(here, 'auth'));
const postersDir = process.env.WA_BRIDGE_POSTERS_DIR;
const tokenFile = process.env.WA_BRIDGE_TOKEN_FILE;

if (!postersDir || !tokenFile) {
  console.error('WA_BRIDGE_POSTERS_DIR and WA_BRIDGE_TOKEN_FILE are required (the dashboard sets them).');
  process.exit(2);
}
const token = fs.readFileSync(tokenFile, 'utf8').trim();

const logger = pino({ level: process.env.WA_BRIDGE_LOG_LEVEL || 'warn' });
const log = (...args) => console.log(new Date().toISOString(), ...args);

// --- connection state ---------------------------------------------------------------------------------------
let sock = null;
let state = 'disconnected'; // disconnected | connecting | qr | connected
let qr = null;
let me = null;
let generation = 0; // ignore events from sockets we've already replaced
let retryMs = 2000;
let retryTimer = null;

function wipeAuth() {
  fs.rmSync(authDir, { recursive: true, force: true });
}

async function connect() {
  clearTimeout(retryTimer);
  const mine = ++generation;
  fs.mkdirSync(authDir, { recursive: true, mode: 0o700 });
  const { state: auth, saveCreds } = await useMultiFileAuthState(authDir);
  const { version } = await fetchLatestBaileysVersion().catch(() => ({ version: undefined }));
  if (state !== 'qr') state = 'connecting';

  const socket = makeWASocket({
    auth,
    ...(version ? { version } : {}),
    logger,
    browser: Browsers.macOS('Desktop'),
    markOnlineOnConnect: false,
    syncFullHistory: false,
    generateHighQualityLinkPreview: false,
  });
  sock = socket;
  socket.ev.on('creds.update', saveCreds);
  socket.ev.on('connection.update', (update) => {
    if (mine !== generation) return;
    if (update.qr) {
      qr = update.qr;
      state = 'qr';
    }
    if (update.connection === 'open') {
      state = 'connected';
      qr = null;
      me = socket.user?.id ?? null;
      retryMs = 2000;
      log('connected as', me);
    } else if (update.connection === 'close') {
      const code = update.lastDisconnect?.error?.output?.statusCode;
      me = null;
      qr = null;
      if (code === DisconnectReason.loggedOut) {
        log('logged out from the phone: clearing the saved login');
        state = 'disconnected';
        wipeAuth();
        return;
      }
      state = 'connecting';
      log('connection closed (code', code, '), retrying in', retryMs, 'ms');
      retryTimer = setTimeout(() => connect().catch((e) => log('reconnect failed:', e.message)), retryMs);
      retryMs = Math.min(retryMs * 2, 30000);
    }
  });
}

const wa = {
  async status() {
    return { state, qr, me: me ? me.split(':')[0].split('@')[0] : null };
  },
  async groups() {
    if (state !== 'connected') throw new HttpError(409, 'WhatsApp is not connected');
    const all = await sock.groupFetchAllParticipating();
    return Object.values(all)
      .map((g) => ({ jid: g.id, name: g.subject || '', size: g.participants?.length ?? null }))
      .sort((a, b) => a.name.localeCompare(b.name));
  },
  async sendGroup({ jid, text, imagePath }) {
    if (state !== 'connected') throw new HttpError(409, 'WhatsApp is not connected');
    const content = imagePath ? { image: fs.readFileSync(imagePath), caption: text } : { text };
    const message = await sock.sendMessage(jid, content);
    return { id: message?.key?.id ?? null };
  },
  async logout() {
    generation += 1; // stop reacting to the old socket
    clearTimeout(retryTimer);
    try {
      await sock?.logout();
    } catch {
      /* not connected: the login is wiped below either way */
    }
    wipeAuth();
    state = 'disconnected';
    qr = null;
    me = null;
    sock = null;
  },
};

const server = createServer({ wa, token, postersDir });
server.listen(port, '127.0.0.1', () => log(`WhatsApp bridge listening on 127.0.0.1:${port}`));
connect().catch((e) => log('could not start the WhatsApp connection:', e.message));

for (const signal of ['SIGINT', 'SIGTERM']) {
  process.on(signal, () => {
    generation += 1;
    clearTimeout(retryTimer);
    try {
      sock?.end(undefined);
    } catch {
      /* already closed */
    }
    server.close(() => process.exit(0));
    setTimeout(() => process.exit(0), 1500).unref();
  });
}
