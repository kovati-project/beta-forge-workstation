// Test harness for egress-proxy.mjs (run by test_browser_egress_proxy.py).
//
//   node egress_harness.mjs real   the proxy with its real policy
//   node egress_harness.mjs test   the proxy with only 127.0.0.1 allowed, so a
//                                  loopback stub can stand in for a public site
//
// Starts a stub HTTP server, a misbehaving raw server and the proxy on loopback
// and prints one JSON line, {"proxy": <port>, "stub": <port>, "bad": <port>},
// then runs until killed. The stub answers every request with JSON naming the
// method, path and Host it saw. The bad server answers by path with a response
// Node's client accepts but that could crash a careless proxy (/s099, /s000,
// /s700, /reason), one it rejects (/garbage), or a reset (/reset). Refusals the
// proxy logs go to stderr.
import http from 'node:http';
import net from 'node:net';
import { createEgressProxy } from '../egress-proxy.mjs';

const mode = process.argv[2];
const options = mode === 'test' ? { isBlocked: (a) => a !== '127.0.0.1' } : {};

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
