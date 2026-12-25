/*
 * Authenticating reverse proxy in front of Playwright MCP (issue #164).
 *
 * Playwright MCP has no auth option, so this is the container's entry point:
 * it starts Playwright MCP bound to 127.0.0.1 on an internal port (the proxy
 * appends `--host 127.0.0.1 --port <upstream>` last, so a command line cannot
 * override it) and listens on the public port. Every request must carry
 * `Authorization: Bearer $MCP_AUTH_TOKEN`; anything else gets 401 before a
 * byte reaches Playwright, which is not reachable from the Docker network.
 *
 * Per-server tokens (#215): MCP_AUTH_TOKEN is this server's own token (compose
 * fills it from MCP_BROWSER_TOKEN, else the shared token). MCP_LEGACY_TOKEN, the
 * shared token, is accepted too unless MCP_ACCEPT_LEGACY_TOKEN is off.
 *
 *   node auth-proxy.mjs [--listen-port 3101] [--upstream-port 3102] [--egress-port 3104] -- <command> [args...]
 *
 * With --egress-port it also starts the browser's egress filter
 * (egress-proxy.mjs, #272) on 127.0.0.1:<port> before the child, and appends
 * `--proxy-server http://127.0.0.1:<port> --proxy-bypass <-loopback>` to the
 * child's command line, after the compose options, so they cannot turn the
 * filter off. It also appends `--config egress-browser.json`, which stops
 * WebRTC from sending UDP around the proxy. MCP_EGRESS_PROXY=<host>:<port> (set in
 * compose, #68) makes the filter send allowed requests on through that proxy, the
 * container's only way out. Playwright MCP takes one config
 * file, so it refuses to start if it is given another.
 *
 * Fails closed: exits at startup if the token is unset or shorter than 16
 * characters, and exits when Playwright does (the restart policy brings both
 * back). The tokens are removed from the environment before the child is spawned.
 *
 * This is the Node twin of docker/mcp/common/bearer_auth.py (the browser image
 * has node and no python): same rules, same 401 response. The tests in tests/
 * run the same accept/reject cases as the python ones. Stdlib only.
 */

import { spawn } from 'node:child_process';
import { createHash, timingSafeEqual } from 'node:crypto';
import http from 'node:http';
import { fileURLToPath } from 'node:url';

import { createEgressProxy, splitAuthority } from './egress-proxy.mjs';

const MIN_TOKEN_LENGTH = 16;
const MAX_REPORTED_CLIENTS = 32;
const BODY = '{"error":"unauthorized"}';
// Chromium arguments the egress filter depends on (WebRTC), as a Playwright MCP config.
const EGRESS_BROWSER_CONFIG = fileURLToPath(new URL('./egress-browser.json', import.meta.url));
const WS = /^[ \t\r\n\f\v]+|[ \t\r\n\f\v]+$/g;

function die(message) {
  console.error(`mcp-browser auth proxy: ${message}`);
  process.exit(1);
}

function parseArgs(argv) {
  const opts = { listenPort: 3101, upstreamPort: 3102, egressPort: null, command: [] };
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === '--') {
      opts.command = argv.slice(i + 1);
      break;
    }
    const [flag, inline] = arg.split(/=(.*)/s);
    const value = inline ?? argv[++i];
    const port = Number(value);
    if (!Number.isInteger(port) || port < 1 || port > 65535) die(`bad value for ${flag}: ${value}`);
    if (flag === '--listen-port') opts.listenPort = port;
    else if (flag === '--upstream-port') opts.upstreamPort = port;
    else if (flag === '--egress-port') opts.egressPort = port;
    else die(`unknown option ${flag}`);
  }
  if (opts.command.length === 0) die('no command given after --');
  const ports = [opts.listenPort, opts.upstreamPort, opts.egressPort].filter((p) => p !== null);
  if (new Set(ports).size !== ports.length) die('listen, upstream and egress ports must differ');
  return opts;
}

const digest = (value) => createHash('sha256').update(value).digest();

/** Same rules as bearer_auth.BearerAuthMiddleware._authorized. */
export function makeAuthorizer(token, legacyToken = '') {
  const expected = digest(token);
  const legacy = legacyToken.length >= MIN_TOKEN_LENGTH && legacyToken !== token
    ? digest(legacyToken) : null;
  const reported = new Set();
  return (header, client = 'unknown') => {
    if (typeof header !== 'string') return false;
    const space = header.indexOf(' ');
    const scheme = space < 0 ? header : header.slice(0, space);
    const credential = space < 0 ? '' : header.slice(space + 1);
    if (scheme.toLowerCase() !== 'bearer') return false;
    // Hash first: timingSafeEqual sees equal-length inputs, so neither the
    // content nor the length of the real token is observable.
    const given = digest(credential.replace(WS, ''));
    if (timingSafeEqual(given, expected)) return true;
    if (legacy === null || !timingSafeEqual(given, legacy)) return false;
    // Who still uses the shared token, once per client address. Never the token.
    if (!reported.has(client) && reported.size < MAX_REPORTED_CLIENTS) {
      reported.add(client);
      console.error(`mcp-browser auth proxy: client ${client} used the shared MCP_AUTH_TOKEN; ` +
                    "give it this server's own token, then set MCP_ACCEPT_LEGACY_TOKEN=0");
    }
    return true;
  };
}

/** The configured token, removed from `env`. Exits if it is missing or too short. */
export function tokenFromEnv(env) {
  const value = (env.MCP_AUTH_TOKEN ?? '').trim();
  delete env.MCP_AUTH_TOKEN;
  if (value.length < MIN_TOKEN_LENGTH) {
    die(`MCP_AUTH_TOKEN is unset or shorter than ${MIN_TOKEN_LENGTH} characters; refusing to start ` +
        'an unauthenticated MCP server (in docker/.env it is MCP_BROWSER_TOKEN, else ' +
        'MCP_AUTH_TOKEN; run scripts/init-secrets.sh)');
  }
  return value;
}

/** The shared token to accept besides the server's own ('' for none), removed
 * from `env`. Same rules as bearer_auth.legacy_token_from_env. */
export function legacyTokenFromEnv(env) {
  const value = (env.MCP_LEGACY_TOKEN ?? '').trim();
  delete env.MCP_LEGACY_TOKEN;
  const flag = (env.MCP_ACCEPT_LEGACY_TOKEN ?? '').trim().toLowerCase();
  if (!['', '1', 'true', 'yes', 'on'].includes(flag)) {
    if (!['0', 'false', 'no', 'off'].includes(flag)) {
      console.error(`mcp-browser auth proxy: MCP_ACCEPT_LEGACY_TOKEN=${JSON.stringify(flag)} ` +
                    'is not 0 or 1; not accepting the shared token');
    }
    return '';
  }
  return value.length >= MIN_TOKEN_LENGTH ? value : '';
}

export function createProxy(authorized, upstreamPort) {
  const server = http.createServer((req, res) => {
    if (!authorized(req.headers.authorization, req.socket.remoteAddress)) {
      req.resume();
      res.writeHead(401, {
        'content-type': 'application/json',
        'content-length': Buffer.byteLength(BODY),
        'www-authenticate': 'Bearer realm="mcp"',
        connection: 'close',
      });
      res.end(BODY);
      return;
    }

    // The upstream never sees the credential. Host is forwarded as received, so
    // Playwright's own --allowed-hosts check (DNS rebinding) still applies.
    const headers = { ...req.headers };
    delete headers.authorization;
    const upstream = http.request(
      { host: '127.0.0.1', port: upstreamPort, method: req.method, path: req.url, headers, agent: false },
      (up) => {
        try {
          res.writeHead(up.statusCode, up.statusMessage, up.headers);
        } catch {
          // A malformed upstream response must not throw out of this callback
          // and end the process; drop the request instead.
          up.resume();
          upstream.destroy();
          res.destroy();
          return;
        }
        up.pipe(res);
        up.on('error', () => res.destroy());
      });
    upstream.on('error', () => {
      if (res.headersSent || res.destroyed) {
        res.destroy();
      } else {
        const body = '{"error":"upstream unavailable"}';
        res.writeHead(502, { 'content-type': 'application/json', 'content-length': Buffer.byteLength(body) });
        res.end(body);
      }
    });
    // A client that goes away (an SSE stream, mostly) takes its upstream request with it.
    res.on('close', () => upstream.destroy());
    req.pipe(upstream);
  });
  // No protocol upgrades: nothing may tunnel past the auth check.
  server.on('upgrade', (req, socket) => socket.destroy());
  server.on('clientError', (err, socket) => socket.destroy());
  server.requestTimeout = 0;   // SSE responses and slow tool calls are long-lived
  return server;
}

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  const token = tokenFromEnv(process.env);
  const legacyToken = legacyTokenFromEnv(process.env);
  const [cmd, ...args] = opts.command;
  // Appended last on purpose: neither the loopback bind nor the egress filter
  // can be overridden from compose.
  const forced = ['--host', '127.0.0.1', '--port', String(opts.upstreamPort)];
  if (opts.egressPort !== null) {
    // The forced --config below would silently replace another one, or be replaced by it.
    if (args.some((a) => a === '--config' || a.startsWith('--config=')) || process.env.PLAYWRIGHT_MCP_CONFIG) {
      die('--config and PLAYWRIGHT_MCP_CONFIG cannot be used with --egress-port: ' +
          `add the settings to ${EGRESS_BROWSER_CONFIG} instead`);
    }
    const next = (process.env.MCP_EGRESS_PROXY ?? '').trim();
    const upstream = next ? splitAuthority(next) : null;
    if (next && !upstream) die(`MCP_EGRESS_PROXY must be <host>:<port>, got ${JSON.stringify(next)}`);
    const egress = createEgressProxy({ upstream });
    await new Promise((resolve, reject) => {
      egress.once('error', reject);
      egress.listen(opts.egressPort, '127.0.0.1', resolve);
    }).catch((err) => die(`cannot start the egress proxy: ${err.message}`));
    egress.on('error', (err) => die(`egress proxy failed: ${err.message}`));
    // `<-loopback>` is the whole bypass list: loopback goes through the filter
    // too (Playwright adds it anyway; explicit here so a compose
    // `--proxy-bypass` cannot route anything around the filter).
    forced.push('--proxy-server', `http://127.0.0.1:${opts.egressPort}`, '--proxy-bypass', '<-loopback>',
                '--config', EGRESS_BROWSER_CONFIG);
  }
  const child = spawn(cmd, [...args, ...forced], { stdio: 'inherit', env: process.env });
  child.on('error', (err) => die(`cannot start ${cmd}: ${err.message}`));
  child.on('exit', (code, signal) => {
    console.error(`mcp-browser auth proxy: ${cmd} exited (${signal ?? code}), stopping`);
    process.exit(code || 1);
  });
  for (const sig of ['SIGTERM', 'SIGINT']) process.on(sig, () => child.kill(sig));

  createProxy(makeAuthorizer(token, legacyToken), opts.upstreamPort).listen(opts.listenPort, '0.0.0.0');
}

if (process.argv[1] === fileURLToPath(import.meta.url)) main().catch((err) => die(err.message));
