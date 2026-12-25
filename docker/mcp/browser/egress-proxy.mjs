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
 * TCP connections come through here like any other. Stdlib only.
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
      throw new Error(`${host} does not resolve`);
    }
  }
  const blocked = addresses.filter((a) => isBlocked(a));
  if (addresses.length === 0 || blocked.length > 0) {
    throw new Error(`${host} resolves to a private, loopback or link-local address (${blocked.join(', ')})`);
  }
  return addresses[0];
}

/** "host:port" or "[v6]:port" from a CONNECT request line. */
function splitAuthority(authority) {
  const m = /^(\[[^\]]+\]|[^:]+):(\d{1,5})$/.exec(authority ?? '');
  if (!m) return null;
  const port = Number(m[2]);
  return port >= 1 && port <= 65535 ? { host: m[1], port } : null;
}

const HOP_BY_HOP = ['proxy-connection', 'proxy-authorization', 'connection', 'keep-alive', 'te', 'trailer', 'upgrade'];

/** Answer 502 if nothing was sent yet, else cut the connection. */
function badGateway(res) {
  if (res.writableEnded) return;              // already answered (a 502 from an earlier event)
  if (res.headersSent || res.destroyed) {
    res.destroy();
    return;
  }
  try {
    res.writeHead(502, { 'content-type': 'text/plain', connection: 'close' });
    res.end('mcp-browser egress proxy: upstream unreachable or invalid response\n');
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
export function relayResponse(up, res, upstream) {
  const status = up.statusCode;
  if (!Number.isInteger(status) || status < 200 || status > 599) {
    up.resume();
    badGateway(res);
    upstream.destroy();
    return;
  }
  try {
    res.writeHead(status, up.headers);
  } catch {
    up.resume();
    badGateway(res);
    upstream.destroy();
    return;
  }
  up.on('error', () => res.destroy());
  up.pipe(res);
}

function message(reason) {
  return `Blocked by the mcp-browser egress policy (#272): ${reason}. ` +
         'The browser may only reach public internet addresses.\n';
}

export function createEgressProxy({ isBlocked = isBlockedAddress, log = console.error } = {}) {
  const refuse = (what, reason) => log(`mcp-browser egress: refused ${what}: ${reason}`);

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
      res.end('mcp-browser egress proxy: absolute http:// URLs only\n');
      return;
    }
    let address;
    try {
      address = await resolveAllowed(url.hostname, isBlocked);
    } catch (err) {
      refuse(url.host, err.message);
      req.resume();
      const body = message(err.message);
      res.writeHead(403, { 'content-type': 'text/plain', 'content-length': Buffer.byteLength(body), connection: 'close' });
      res.end(body);
      return;
    }
    const headers = { ...req.headers };
    for (const h of HOP_BY_HOP) delete headers[h];
    headers.host = url.host;
    const upstream = http.request({
      host: address, port: url.port || 80, method: req.method, path: url.pathname + url.search,
      headers, agent: false, setHost: false,
    }, (up) => relayResponse(up, res, upstream));
    upstream.on('error', () => badGateway(res));
    req.on('error', () => upstream.destroy());
    res.on('error', () => upstream.destroy());
    res.on('close', () => upstream.destroy());
    req.pipe(upstream);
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
      address = await resolveAllowed(target.host, isBlocked);
    } catch (err) {
      refuse(req.url, err.message);
      client.end('HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n');
      return;
    }
    let connected = false;
    const upstream = net.connect(target.port, address, () => {
      connected = true;
      client.write('HTTP/1.1 200 Connection Established\r\n\r\n');
      if (head && head.length) upstream.write(head);
      upstream.pipe(client);
      client.pipe(upstream);
    });
    upstream.on('error', () => {
      if (!connected && client.writable) {
        client.end('HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n');
      } else {
        client.destroy();
      }
    });
    client.on('close', () => upstream.destroy());
  }

  const server = http.createServer((req, res) => forward(req, res).catch(() => res.destroy()));
  server.on('connect', (req, client, head) => tunnel(req, client, head).catch(() => client.destroy()));

  // Chromium tunnels ws:// through CONNECT; a plain-HTTP upgrade is never forwarded.
  server.on('upgrade', (req, socket) => socket.destroy());
  server.on('clientError', (err, socket) => socket.destroy());
  server.requestTimeout = 0;
  return server;
}
