/*
 * TCP relay in front of mcp-browser and mcp-fetch (#68).
 *
 *   node relay.mjs --listen=<own name or address> <listen port>=<host>:<port> [...]
 *
 * Both servers are on an internal network that clients are not on. This is the
 * only container on both networks: on ai-workstation it answers to the names
 * mcp-browser and mcp-fetch, so clients keep their URLs. It copies bytes and
 * reads none: the bearer token, the Host header and event streams pass through
 * unchanged, and the servers still check them.
 *
 * It listens on one address only, the one --listen resolves to: a name it has on
 * the clients' network and nowhere else. The servers' side cannot connect to it, so
 * neither server can reach the other through it or use up its connections. There is
 * no idle limit, because an MCP event stream may be silent for hours; a client that
 * is gone is noticed by TCP keepalive.
 *
 * It only dials the targets on its command line. A target is looked up on
 * every connection: either one may be missing (DISABLED_SERVICES) or be recreated
 * with another address. The client's connection is then reset, and the relay
 * stays up.
 *
 * The servers see the relay's address instead of the client's, so the relay logs
 * each client address once per target. Read it next to the servers' "used the
 * shared MCP_AUTH_TOKEN" lines (#215). Stdlib only.
 */

import net from 'node:net';
import { fileURLToPath } from 'node:url';

const MAX_CONNECTIONS = 256;     // per listening port
const MAX_REPORTED_CLIENTS = 64; // per target
const CONNECT_TIMEOUT_MS = 10_000;
const KEEPALIVE_MS = 30_000;

/** {port, host, targetPort} from "3101=mcp-browser-isolated:3101", or null. */
export function parseRoute(text) {
  const m = /^(\d{1,5})=([a-z0-9][a-z0-9.-]*):(\d{1,5})$/i.exec(text);
  if (!m) return null;
  const [port, targetPort] = [Number(m[1]), Number(m[3])];
  const valid = (p) => p >= 1 && p <= 65535;
  return valid(port) && valid(targetPort) ? { port, host: m[2], targetPort } : null;
}

/** "name" from "--listen=name", or null. */
export function parseListen(text) {
  return /^--listen=([a-z0-9][a-z0-9.-]*)$/i.exec(text ?? '')?.[1] ?? null;
}

export function createRelay({ host, targetPort }, { log = console.error } = {}) {
  const target = `${host}:${targetPort}`;
  const reported = new Set();
  let down = false;                // log a change, not every failed connection

  const server = net.createServer({ allowHalfOpen: true }, (client) => {
    const from = (client.remoteAddress ?? 'unknown').replace(/^::ffff:/, '');
    // its own address is the healthcheck
    if (client.remoteAddress !== client.localAddress && !reported.has(from) && reported.size < MAX_REPORTED_CLIENTS) {
      reported.add(from);
      log(`mcp-relay: client ${from} connected to ${target}`);
    }
    const upstream = net.connect({ host, port: targetPort, allowHalfOpen: true });
    const drop = () => {
      client.resetAndDestroy();
      upstream.destroy();
    };
    const timer = setTimeout(() => upstream.destroy(new Error('connect timed out')), CONNECT_TIMEOUT_MS);
    let connected = false;
    upstream.on('connect', () => {
      clearTimeout(timer);
      connected = true;
      if (down) log(`mcp-relay: ${target} is reachable again`);
      down = false;
    });
    upstream.on('error', (err) => {
      if (!connected && !down) {
        down = true;
        log(`mcp-relay: ${target} is not reachable (${err.code ?? err.message})`);
      }
      drop();
    });
    client.on('error', drop);
    // An end is passed on by pipe(); once either side is gone, so is the other.
    client.on('close', () => {
      clearTimeout(timer);
      upstream.destroy();
    });
    upstream.on('close', () => client.destroy());
    for (const socket of [client, upstream]) {
      socket.setNoDelay(true);
      socket.setKeepAlive(true, KEEPALIVE_MS);
    }
    client.pipe(upstream);
    upstream.pipe(client);
  });
  server.maxConnections = MAX_CONNECTIONS;
  return server;
}

function die(message) {
  console.error(`mcp-relay: ${message}`);
  process.exit(1);
}

function main() {
  const [first, ...args] = process.argv.slice(2);
  const listen = parseListen(first);
  if (!listen) die(`expected --listen=<own name or address> first, got: ${first ?? 'nothing'}`);
  const routes = args.map(parseRoute);
  if (routes.length === 0 || routes.includes(null)) {
    die(`expected <listen port>=<host>:<port> [...], got: ${args.join(' ') || 'nothing'}`);
  }
  if (new Set(routes.map((r) => r.port)).size !== routes.length) die('a listen port is given twice');
  for (const route of routes) {
    const server = createRelay(route);
    server.on('error', (err) => die(`port ${route.port}: ${err.message}`));
    server.listen(route.port, listen, () => {
      console.error(`mcp-relay: ${server.address().address}:${route.port} -> ${route.host}:${route.targetPort}`);
    });
  }
  // PID 1 gets no default signal handling.
  for (const sig of ['SIGTERM', 'SIGINT']) process.on(sig, () => process.exit(0));
}

if (process.argv[1] === fileURLToPath(import.meta.url)) main();
