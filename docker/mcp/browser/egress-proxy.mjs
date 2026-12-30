/*
 * Egress filter for the browser in mcp-browser (issue #272).
 *
 * The browser sits on ai-workstation, where it can reach openhands, the
 * loadout-manager, Qdrant, Grafana, n8n and the host's LAN. A page the model
 * opens runs JavaScript, so a prompt-injected page could POST to any of them.
 * Playwright's --blocked-origins is no help: it matches origins, not
 * addresses, and Playwright documents that it is not a security boundary and
 * does not apply to redirects.
 *
 * So Chromium is pointed at this forward proxy (auth-proxy.mjs starts it on
 * loopback and appends `--proxy-server` to Playwright's command line), and
 * every request the browser makes goes through it: page loads, fetch/XHR,
 * redirects (each hop is a new request), and WebSockets and https (CONNECT).
 * Playwright adds `<-loopback>` to Chromium's bypass list, so loopback goes
 * through the proxy too. For each request the proxy resolves the host itself
 * and refuses it if ANY address it resolves to is private, loopback,
 * link-local, CGNAT, multicast or otherwise not public; otherwise it connects
 * to the address it checked, so a second DNS answer cannot swap in another
 * (DNS rebinding). Container names resolve to the Docker networks' private
 * addresses and are refused like any other private address.
 *
 * WebRTC does not use the HTTP proxy for UDP: egress-browser.json, which
 * auth-proxy.mjs forces on Playwright MCP, turns non-proxied UDP off, so its
 * TCP connections come through here like any other.
 *
 * Since #68 the browser's container has no route out of its own. With `upstream`
 * set, allowed requests go on through that proxy (mcp-egress, which runs this
 * same code without an upstream). What can be judged here still is: an IP address,
 * and a name that resolves here. A public name does not resolve on an internal
 * network, so it is passed on as a name, and mcp-egress resolves and checks it.
 *
 * Every connection it opens, to a site or to the upstream proxy, must be open within
 * CONNECT_TIMEOUT_MS. A site that never answers the connection attempt otherwise
 * keeps the browser waiting until the kernel gives up, minutes later; with the limit
 * the client gets 504 and a text that names the site.
 * Stdlib only.
 */

import dns from 'node:dns/promises';
import http from 'node:http';
import net from 'node:net';

// Everything that is not a public unicast address. For IPv6 only 2000::/3 is
// public unicast, so all else is refused (loopback, unique local, link-local,
// site-local, multicast, IPv4-mapped/-compatible, NAT64, ...) and the IPv6
// entries below are the exceptions inside that block. 6to4 and Teredo forms
// carry an IPv4 address, so they are refused whole.
const BLOCKED = [
  ['0.0.0.0', 8, 'ipv4'],         // "this network"
  ['10.0.0.0', 8, 'ipv4'],        // RFC1918
  ['100.64.0.0', 10, 'ipv4'],     // CGNAT
  ['127.0.0.0', 8, 'ipv4'],       // loopback
  ['169.254.0.0', 16, 'ipv4'],    // link-local, cloud metadata
  ['172.16.0.0', 12, 'ipv4'],     // RFC1918 (Docker networks)
  ['192.0.0.0', 24, 'ipv4'],      // IETF protocol assignments
  ['192.0.2.0', 24, 'ipv4'],      // documentation
  ['192.88.99.0', 24, 'ipv4'],    // 6to4 relay
  ['192.168.0.0', 16, 'ipv4'],    // RFC1918 (the LAN)
  ['198.18.0.0', 15, 'ipv4'],     // benchmarking
  ['198.51.100.0', 24, 'ipv4'],   // documentation
  ['203.0.113.0', 24, 'ipv4'],    // documentation
  ['224.0.0.0', 4, 'ipv4'],       // multicast
  ['240.0.0.0', 4, 'ipv4'],       // reserved, broadcast
  ['2001::', 23, 'ipv6'],         // IETF protocol assignments, Teredo
  ['2001:db8::', 32, 'ipv6'],     // documentation
  ['2002::', 16, 'ipv6'],         // 6to4
  ['3fff::', 20, 'ipv6'],         // documentation
];

// One list per family: a BlockList matches IPv4 queries against IPv4-mapped
// IPv6 rules, so a single list with ::ffff:0:0/96 would block every IPv4 address.
const blockLists = { ipv4: new net.BlockList(), ipv6: new net.BlockList() };
for (const [address, prefix, type] of BLOCKED) blockLists[type].addSubnet(address, prefix, type);
const globalUnicast6 = new net.BlockList();
globalUnicast6.addSubnet('2000::', 3, 'ipv6');

/** True unless `address` is a public unicast IP address. Anything that is not an IP is blocked. */
export function isBlockedAddress(address) {
  const family = net.isIP(address);
  if (family === 0) return true;
  const type = family === 4 ? 'ipv4' : 'ipv6';
  if (family === 6 && !globalUnicast6.check(address, type)) return true;
  return blockLists[type].check(address, type);
}

/**
 * The address to connect to for `host`. Throws when the host is an IP
 * that is blocked or resolves to one (any of its addresses), or does not resolve.
 */
export async function resolveAllowed(host, isBlocked = isBlockedAddress) {
  const bare = host.startsWith('[') && host.endsWith(']') ? host.slice(1, -1) : host;
  let addresses;
  if (net.isIP(bare)) {
    addresses = [bare];
  } else {
    try {
      addresses = (await dns.lookup(bare, { all: true, verbatim: true })).map((a) => a.address);
    } catch {
      throw Object.assign(new Error(`${host} does not resolve`), { unresolved: true });
    }
  }
  const blocked = addresses.filter((a) => isBlocked(a));
  if (addresses.length === 0 || blocked.length > 0) {
    // The addresses are for the log only: whoever asked is not told what a name is here.
    throw Object.assign(new Error(`${host} resolves to a private, loopback or link-local address`),
      { detail: ` (${blocked.join(', ')})` });
  }
  return addresses[0];
}

/** Refuse `host` when that can be told here; a name that does not resolve is left to the upstream proxy. */
async function checkBeforeUpstream(host, isBlocked) {
  try {
    await resolveAllowed(host, isBlocked);
  } catch (err) {
    if (err.unresolved !== true) throw err;
  }
}

/** "host:port" or "[v6]:port" from a CONNECT request line. */
export function splitAuthority(authority) {
  const m = /^(\[[^\]]+\]|[^:]+):(\d{1,5})$/.exec(authority ?? '');
  if (!m) return null;
  const port = Number(m[2]);
  return port >= 1 && port <= 65535 ? { host: m[1], port } : null;
}

/** How long a connection to a site or to the upstream proxy may take to open. */
export const CONNECT_TIMEOUT_MS = 10_000;

/**
 * `connect(port, host)`, destroyed with an error marked `connectTimedOut` unless it is
 * open within `ms`. Once it is open the limit is gone: a long download is not cut.
 */
function connectWithin(connect, port, host, ms) {
  const socket = connect(port, host);
  const timer = setTimeout(() => {
    socket.destroy(Object.assign(new Error(`no connection within ${ms / 1000} s`), { connectTimedOut: true }));
  }, ms);
  socket.once('connect', () => clearTimeout(timer));
  socket.once('close', () => clearTimeout(timer));
  return socket;
}

/** The text a client gets when `what` did not accept a connection in time. */
function timedOutText(name, what, ms) {
  return `${name} egress proxy: ${what} did not accept a connection within ${ms / 1000} s\n`;
}

/** A complete answer to CONNECT, with a short text for whoever shows it. */
function connectAnswer(status, text = '') {
  return `HTTP/1.1 ${status}\r\nConnection: close\r\n` +
    (text ? `Content-Type: text/plain\r\nContent-Length: ${Buffer.byteLength(text)}\r\n` : '') +
    `\r\n${text}`;
}

const HOP_BY_HOP = ['proxy-connection', 'proxy-authorization', 'connection', 'keep-alive', 'te', 'trailer', 'upgrade'];

/** Answer 502 (or `status` with `text`) if nothing was sent yet, else cut the connection. */
function badGateway(res, name, status = 502, text = `${name} egress proxy: upstream unreachable or invalid response\n`) {
  if (res.writableEnded) return;              // already answered (a 502 from an earlier event)
  if (res.headersSent || res.destroyed) {
    res.destroy();
    return;
  }
  try {
    res.writeHead(status, { 'content-type': 'text/plain', connection: 'close' });
    res.end(text);
  } catch {
    res.destroy();
  }
}

/**
 * Pass an upstream response on. A response Node's parser accepts can still make
 * writeHead throw (a status below 100, a reason phrase with control characters);
 * thrown in this callback it would end the whole process, so it is checked and
 * caught here and answered with 502. The upstream reason phrase is not passed on.
 */
export function relayResponse(up, res, upstream, name = 'mcp-browser') {
  const status = up.statusCode;
  if (!Number.isInteger(status) || status < 200 || status > 599) {
    up.resume();
    badGateway(res, name);
    upstream.destroy();
    return;
  }
  try {
    res.writeHead(status, up.headers);
  } catch {
    up.resume();
    badGateway(res, name);
    upstream.destroy();
    return;
  }
  up.on('error', () => res.destroy());
  up.pipe(res);
}

function message(name, reason) {
  return `Blocked by the ${name} egress policy (#272): ${reason}. ` +
         'Only public internet addresses can be reached.\n';
}

/**
 * `name` is used in the log and in refusals. `upstream` ({host, port}): send what
 * is allowed on through that proxy instead of connecting to the site.
 * `connectTimeoutMs` and `connect` (net.connect's (port, host) form) are for the tests.
 */
export function createEgressProxy({
  isBlocked = isBlockedAddress, log = console.error, name = 'mcp-browser', upstream: next = null,
  connectTimeoutMs = CONNECT_TIMEOUT_MS, connect = net.connect,
} = {}) {
  const refuse = (what, reason) => log(`${name} egress: refused ${what}: ${reason}`);
  const open = (port, host) => connectWithin(connect, Number(port), host, connectTimeoutMs);
  // What did not answer: the site, or the upstream proxy on the way to it.
  const silent = (site) => (next ? `the upstream proxy (on the way to ${site})` : site);
  const timedOut = (site) => {
    log(`${name} egress: ${silent(site)} did not accept a connection within ${connectTimeoutMs / 1000} s`);
    return timedOutText(name, silent(site), connectTimeoutMs);
  };

  // Plain http: an absolute-URI request, forwarded to the checked address.
  async function forward(req, res) {
    req.on('error', () => res.destroy());
    res.on('error', () => res.destroy());
    let url;
    try {
      url = new URL(req.url);
    } catch {
      url = null;
    }
    if (!url || url.protocol !== 'http:') {
      req.resume();
      res.writeHead(400, { 'content-type': 'text/plain', connection: 'close' });
      res.end(`${name} egress proxy: absolute http:// URLs only\n`);
      return;
    }
    let address;
    try {
      if (next) await checkBeforeUpstream(url.hostname, isBlocked);
      else address = await resolveAllowed(url.hostname, isBlocked);
    } catch (err) {
      refuse(url.host, err.message + (err.detail ?? ''));
      req.resume();
      const body = message(name, err.message);
      res.writeHead(403, { 'content-type': 'text/plain', 'content-length': Buffer.byteLength(body), connection: 'close' });
      res.end(body);
      return;
    }
    // The client may have left during the lookup. Its 'close' has been and gone, so
    // a connection opened now would never be destroyed by the listeners below.
    if (!req.socket.writable) return;
    const headers = { ...req.headers };
    for (const h of HOP_BY_HOP) delete headers[h];
    headers.host = url.host;
    const path = url.pathname + url.search;
    const [host, port] = next ? [next.host, next.port] : [address, url.port || 80];
    // No agent: each request gets a connection of its own, opened by createConnection.
    const upstream = http.request({
      host, port, path: next ? `http://${url.host}${path}` : path,
      method: req.method, headers, setHost: false, createConnection: () => open(port, host),
    }, (up) => relayResponse(up, res, upstream, name));
    upstream.on('error', (err) => {
      if (err.connectTimedOut) badGateway(res, name, 504, timedOut(url.host));
      else badGateway(res, name);
    });
    req.on('error', () => upstream.destroy());
    res.on('error', () => upstream.destroy());
    res.on('close', () => upstream.destroy());
    req.pipe(upstream);
  }

  // Until the 200 is sent, a client that closes its side with nothing sent has nothing
  // to put through a tunnel: hang up, which also stops a connect under way. `head` holds
  // what came with the request; 'end' does not come while later bytes wait to be read,
  // and may have come during the lookup. Returns what sends the 200: from then on a
  // half-close is passed on.
  function untilEstablished(client, head) {
    const giveUp = () => client.destroy();
    if (!head.length) {
      if (client.readableEnded) giveUp();
      else client.once('end', giveUp);
    }
    return () => {
      client.off('end', giveUp);
      client.write('HTTP/1.1 200 Connection Established\r\n\r\n');
    };
  }

  // https and WebSockets: CONNECT host:port, then a raw tunnel to the checked address.
  async function tunnel(req, client, head) {
    client.on('error', () => client.destroy());
    const target = splitAuthority(req.url);
    if (!target) {
      client.end('HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n');
      return;
    }
    let address;
    try {
      if (next) await checkBeforeUpstream(target.host, isBlocked);
      else address = await resolveAllowed(target.host, isBlocked);
    } catch (err) {
      refuse(req.url, err.message + (err.detail ?? ''));
      client.end('HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n');
      return;
    }
    const establish = untilEstablished(client, head);
    if (client.destroyed) return;   // left during the lookup, as in forward()
    if (next) {
      tunnelThrough(req.url, client, head, establish);
      return;
    }
    let connected = false;
    const upstream = open(target.port, address);
    upstream.once('connect', () => {
      connected = true;
      establish();
      if (head && head.length) upstream.write(head);
      upstream.pipe(client);
      client.pipe(upstream);
    });
    upstream.on('error', (err) => {
      if (!connected && client.writable) {
        client.end(err.connectTimedOut ? connectAnswer('504 Gateway Timeout', timedOut(req.url))
          : connectAnswer('502 Bad Gateway'));
      } else {
        client.destroy();
      }
    });
    client.on('close', () => upstream.destroy());
  }

  // The same through the upstream proxy: its CONNECT, then the tunnel it opened.
  function tunnelThrough(authority, client, head, establish) {
    const request = http.request({
      host: next.host, port: next.port, method: 'CONNECT', path: authority,
      headers: { host: authority }, createConnection: () => open(next.port, next.host),
    });
    const answer = (status, text) => client.end(connectAnswer(status, text));
    request.on('connect', (up, socket, early) => {
      socket.on('error', () => client.destroy());
      if (up.statusCode !== 200) {
        socket.destroy();
        if (up.statusCode === 403) {
          refuse(authority, 'the upstream proxy refused it');
          answer('403 Forbidden');
        } else if (up.statusCode === 504) {
          // The site did not answer the upstream proxy in time; its own text is not passed on.
          answer('504 Gateway Timeout', `${name} egress proxy: ${authority} did not accept a connection ` +
                 'from the upstream proxy in time\n');
        } else {
          answer('502 Bad Gateway');
        }
        return;
      }
      if (client.destroyed) {
        socket.destroy();
        return;
      }
      establish();
      if (early.length) client.write(early);
      if (head && head.length) socket.write(head);
      socket.pipe(client);
      client.pipe(socket);
      client.on('close', () => socket.destroy());
    });
    // A proxy answers CONNECT with a tunnel or a refusal; both arrive as 'connect'.
    request.on('response', (up) => {
      up.resume();
      answer('502 Bad Gateway');
    });
    request.on('error', (err) => {
      if (!client.writable) client.destroy();
      // The reason phrase tells a client that sees only the status line (mcp-fetch) whose fault it is.
      else if (err.connectTimedOut) answer('504 Upstream Proxy Timeout', timedOut(authority));
      else answer('502 Bad Gateway');
    });
    client.on('close', () => request.destroy());
    request.end();
  }

  const server = http.createServer((req, res) => forward(req, res).catch(() => res.destroy()));
  server.on('connect', (req, client, head) => tunnel(req, client, head).catch(() => client.destroy()));

  // Chromium tunnels ws:// through CONNECT; a plain-HTTP upgrade is never forwarded.
  server.on('upgrade', (req, socket) => socket.destroy());
  server.on('clientError', (err, socket) => socket.destroy());
  server.requestTimeout = 0;
  return server;
}
