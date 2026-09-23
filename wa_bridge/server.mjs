// The bridge's HTTP layer: what may be asked of the WhatsApp link, and nothing more.
//
// It only ever talks to the dashboard's Python code on this Mac. Every request must carry the shared secret,
// must not come from a web page (no Origin header), and must use a localhost Host header (DNS-rebinding).
// It can send to WhatsApp GROUPS only, and can attach only poster images from the posters folder.
import crypto from 'node:crypto';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';

const GROUP_JID = /^\d{8,30}(-\d{8,30})?@g\.us$/;
const HOST = /^(127\.0\.0\.1|localhost)(:\d{1,5})?$/i;
const IMAGE_EXT = new Set(['.png', '.jpg', '.jpeg']);
export const MAX_BODY_BYTES = 64 * 1024;
export const MAX_IMAGE_BYTES = 10 * 1024 * 1024;
export const MAX_TEXT_CHARS = 4000;

class HttpError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}
export { HttpError };

function sameSecret(given, expected) {
  // Hash both so the comparison is constant-time whatever the lengths are.
  const a = crypto.createHash('sha256').update(String(given ?? '')).digest();
  const b = crypto.createHash('sha256').update(String(expected)).digest();
  return crypto.timingSafeEqual(a, b);
}

async function readJson(req) {
  const chunks = [];
  let size = 0;
  for await (const chunk of req) {
    size += chunk.length;
    if (size > MAX_BODY_BYTES) throw new HttpError(413, 'request too large');
    chunks.push(chunk);
  }
  try {
    const value = JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}');
    if (value === null || typeof value !== 'object' || Array.isArray(value)) throw new Error('not an object');
    return value;
  } catch {
    throw new HttpError(400, 'body must be a JSON object');
  }
}

/** The poster path if it is a real image file inside `postersDir`, else an HttpError. */
export function checkedImage(postersDir, imagePath) {
  if (typeof imagePath !== 'string' || !imagePath) throw new HttpError(400, 'image_path must be a path');
  let real;
  let root;
  try {
    root = fs.realpathSync(postersDir);
    real = fs.realpathSync(imagePath);
  } catch {
    throw new HttpError(400, 'image not found');
  }
  if (real !== root && !real.startsWith(root + path.sep)) throw new HttpError(400, 'image must be in the posters folder');
  if (!IMAGE_EXT.has(path.extname(real).toLowerCase())) throw new HttpError(400, 'image must be a png or jpg');
  const stat = fs.statSync(real);
  if (!stat.isFile() || stat.size > MAX_IMAGE_BYTES) throw new HttpError(400, 'image is not a file or is too large');
  return real;
}

/**
 * @param {{wa: object, token: string, postersDir: string}} options
 *   wa: { status(), groups(), sendGroup({jid, text, imagePath}), logout() }
 */
export function createServer({ wa, token, postersDir }) {
  if (!token || token.length < 16) throw new Error('a token of at least 16 characters is required');

  return http.createServer(async (req, res) => {
    const reply = (status, body) => {
      const data = JSON.stringify(body);
      res.writeHead(status, {
        'Content-Type': 'application/json; charset=utf-8',
        'Content-Length': Buffer.byteLength(data),
        'Cache-Control': 'no-store',
        'X-Content-Type-Options': 'nosniff',
      });
      res.end(data);
    };

    try {
      if (req.headers.origin !== undefined) throw new HttpError(403, 'browser requests are not allowed');
      if (!HOST.test(req.headers.host ?? '')) throw new HttpError(403, 'unexpected Host header');
      if (!sameSecret(req.headers['x-bridge-token'], token)) throw new HttpError(401, 'missing or wrong token');

      const pathname = new URL(req.url, 'http://localhost').pathname;
      const allowed = { '/status': 'GET', '/groups': 'GET', '/send': 'POST', '/logout': 'POST' }[pathname];
      if (!allowed) throw new HttpError(404, 'not found');
      if (req.method !== allowed) throw new HttpError(405, `use ${allowed} for ${pathname}`);

      if (pathname === '/status') return reply(200, await wa.status());
      if (pathname === '/groups') return reply(200, { groups: await wa.groups() });
      if (pathname === '/logout') {
        await wa.logout();
        return reply(200, { ok: true });
      }
      const body = await readJson(req);
      if (typeof body.jid !== 'string' || !GROUP_JID.test(body.jid)) {
        throw new HttpError(400, 'jid must be a WhatsApp group id (ending @g.us); this bridge never messages individuals');
      }
      if (typeof body.text !== 'string' || !body.text.trim() || body.text.length > MAX_TEXT_CHARS) {
        throw new HttpError(400, `text must be 1 to ${MAX_TEXT_CHARS} characters`);
      }
      const imagePath = body.image_path === undefined || body.image_path === null ? null : checkedImage(postersDir, body.image_path);
      return reply(200, { ok: true, ...(await wa.sendGroup({ jid: body.jid, text: body.text, imagePath })) });
    } catch (error) {
      const status = error instanceof HttpError ? error.status : 500;
      // Never leak stack traces; the message is enough for the dashboard to show.
      reply(status, { ok: false, error: status === 500 ? `unexpected error: ${error?.message ?? error}` : error.message });
    }
  });
}
