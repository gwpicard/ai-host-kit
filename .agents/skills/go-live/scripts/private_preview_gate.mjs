import http from 'node:http';
import { scryptSync, timingSafeEqual } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { pathToFileURL } from 'node:url';

export function configuration(value) {
  const parsed = new URL(value.origin);
  if (parsed.protocol !== 'https:' || value.origin !== parsed.origin
    || !/^[a-z0-9-]+\.[a-z0-9-]+\.ts\.net$/.test(parsed.hostname)
    || !/^[a-z0-9-]+$/.test(value.upstream) || value.username !== 'reviewer'
    || !/^[0-9a-f]{32}$/.test(value.salt) || !/^[0-9a-f]{128}$/.test(value.verifier)) {
    throw Error('Invalid private preview gate configuration.');
  }
  return Object.freeze({ ...value, host: parsed.host });
}
function reply(response, code) {
  const headers = { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' };
  if (code === 401) headers['WWW-Authenticate'] = 'Basic realm="Private preview", charset="UTF-8"';
  response.writeHead(code, headers);
  response.end(JSON.stringify({ access: code === 401 ? 'sign-in-required' : 'unavailable' }));
}
function authorized(header, config) {
  if (typeof header !== 'string' || header.length > 2048 || !/^Basic [A-Za-z0-9+/]+={0,2}$/.test(header)) return false;
  const value = Buffer.from(header.slice(6), 'base64').toString('utf8');
  const separator = value.indexOf(':');
  if (separator < 0 || value.slice(0, separator) !== config.username) return false;
  const password = value.slice(separator + 1);
  if (password.length < 24 || password.length > 256) return false;
  const actual = scryptSync(password, Buffer.from(config.salt, 'hex'), 64, { N: 16384, r: 8, p: 1 });
  return timingSafeEqual(actual, Buffer.from(config.verifier, 'hex'));
}
function safeHeaders(request, config) {
  const headers = {};
  for (const [key, value] of Object.entries(request.headers)) {
    if (!['authorization', 'connection', 'host', 'forwarded', 'upgrade', 'proxy-authorization', 'proxy-connection', 'transfer-encoding', 'te', 'trailer'].includes(key)
      && !key.startsWith('x-forwarded-') && !key.startsWith('x-preview-')) headers[key] = value;
  }
  return { ...headers, host: config.host, 'x-forwarded-host': config.host, 'x-forwarded-proto': 'https' };
}
export function server(config, send = http.request) {
  return http.createServer((request, response) => {
    try {
      if (request.headers.host !== config.host || !['GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'].includes(request.method)) return reply(response, 403);
      if (request.headers.origin && request.headers.origin !== config.origin) return reply(response, 403);
      const target = new URL(request.url, config.origin);
      if (target.origin !== config.origin || request.url.length > 8192) return reply(response, 403);
      // This authority belongs to Host Kit and never consults code from the preview image.
      if (!authorized(request.headers.authorization, config)) return reply(response, 401);
      const proxy = send({ hostname: config.upstream, port: 3000, method: request.method,
        path: target.pathname + target.search, headers: safeHeaders(request, config), timeout: 10000 }, upstream => {
        const headers = { ...upstream.headers, 'cache-control': 'no-store' };
        delete headers.connection;
        delete headers['transfer-encoding'];
        response.writeHead(upstream.statusCode, headers);
        upstream.pipe(response);
      });
      proxy.on('timeout', () => proxy.destroy());
      proxy.on('error', () => { if (!response.headersSent) reply(response, 503); else response.destroy(); });
      request.on('aborted', () => proxy.destroy());
      request.pipe(proxy);
    } catch { if (!response.headersSent) reply(response, 503); else response.destroy(); }
  });
}
if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    const config = configuration(JSON.parse(await readFile('/run/preview-gate/config.json', 'utf8')));
    server(config).listen(3000, '0.0.0.0');
  } catch { process.stderr.write('Private preview gate configuration is invalid.\n'); process.exitCode = 1; }
}
