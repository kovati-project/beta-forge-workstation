// Test harness for egress-proxy.mjs (run by test_browser_egress_proxy.py).
//
//   node egress_harness.mjs real   the proxy with its real policy
//   node egress_harness.mjs test   the proxy with only 127.0.0.1 allowed, so a
//                                  loopback stub can stand in for a public site;
//                                  names under .stubbed.invalid get the DNS
//                                  answers in ANSWERS below
//   node egress_harness.mjs chained <port>
//                                  as "test", sending what it allows on through
//                                  an upstream proxy at 127.0.0.1:<port>
//
// The answer for slow.stubbed.invalid takes a second, announced on stderr.
// Outside "real" the connect limit is 1 s, and a connection to port SILENT (9, a
// site or the upstream proxy) never opens: it stands in for a host that drops
// the connection attempt, as a site that does not react does.
// Starts a stub HTTP server, a misbehaving raw server and the proxy on loopback
// and prints one JSON line, {"proxy": <port>, "stub": <port>, "bad": <port>},
// then runs until killed. The stub answers every request with JSON naming the
// method, path and Host it saw. The bad server answers by path with a response
// Node's client accepts but that could crash a careless proxy (/s099, /s000,
// /s700, /reason, /trailer), one it rejects (/garbage), or a reset (/reset).
// Refusals the proxy logs go to stderr.
import dns from 'node:dns/promises';
import http from 'node:http';
import net from 'node:net';
import { createEgressProxy } from '../egress-proxy.mjs';

const mode = process.argv[2];
const options = mode === 'real' ? {} : { isBlocked: (a) => a !== '127.0.0.1' };
if (mode === 'chained') options.upstream = { host: '127.0.0.1', port: Number(process.argv[3]) };
const SILENT = 9;
if (mode !== 'real') {
  options.connectTimeoutMs = 1000;
  // A socket that is still connecting: what is written waits for a 'connect' that never comes.
  const silent = () => Object.assign(new net.Socket(), { connecting: true });
  options.connect = (port, host) => (port === SILENT ? silent() : net.connect(port, host));
}

// Only the proxy's own lookup (dns/promises) sees these. The real resolver does
// not know the names, so a connection made by name instead of by the checked
// address cannot succeed.
const ANSWERS = {
  'public.stubbed.invalid': ['127.0.0.1'],
  'mixed.stubbed.invalid': ['127.0.0.1', '127.0.0.2'],     // one allowed, one not
  'empty.stubbed.invalid': [],
};
if (mode !== 'real') {
  const lookup = dns.lookup;
  dns.lookup = async (host, opts) => {
    if (host === 'slow.stubbed.invalid') {
      console.error(`looking up ${host}`);
      await new Promise((resolve) => setTimeout(resolve, 1000));
      return [{ address: '127.0.0.1', family: 4 }];
    }
    return Object.hasOwn(ANSWERS, host)
      ? ANSWERS[host].map((address) => ({ address, family: 4 })) : lookup(host, opts);
  };
}

const stub = http.createServer((req, res) => {
  req.resume();
  req.on('end', () => {
    const body = JSON.stringify({ method: req.method, path: req.url, host: req.headers.host,
                                  proxyAuth: req.headers['proxy-authorization'] ?? null });
    res.writeHead(200, { 'content-type': 'application/json', 'content-length': Buffer.byteLength(body) });
    res.end(body);
  });
});
const BAD = {
  '/s099': 'HTTP/1.1 099 Weird\r\nContent-Length: 2\r\n\r\nok',
  '/s000': 'HTTP/1.1 000 Zero\r\nContent-Length: 2\r\n\r\nok',
  '/s700': 'HTTP/1.1 700 Big\r\nContent-Length: 2\r\n\r\nok',
  '/reason': 'HTTP/1.1 200 O\x7fK\r\nContent-Length: 2\r\n\r\nok',
  '/garbage': 'NOT HTTP AT ALL\r\n\r\n',
  '/trailer': 'HTTP/1.1 200 OK\r\nTrailer: x\r\nContent-Length: 2\r\n\r\nok',   // writeHead refuses it
};
const bad = net.createServer((socket) => {
  socket.on('error', () => {});
  socket.once('data', (data) => {
    const path = data.toString('latin1').split(' ')[1];
    if (path === '/reset' || !(path in BAD)) socket.resetAndDestroy();
    else socket.end(BAD[path], 'latin1');
  });
});

stub.listen(0, '127.0.0.1', () => bad.listen(0, '127.0.0.1', () => {
  const proxy = createEgressProxy(options);
  proxy.listen(0, '127.0.0.1', () => {
    console.log(JSON.stringify({ proxy: proxy.address().port, stub: stub.address().port, bad: bad.address().port }));
  });
}));
