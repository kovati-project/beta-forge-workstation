// Test harness for egress-proxy.mjs (run by test_browser_egress_proxy.py).
//
//   node egress_harness.mjs real   the proxy with its real policy
//   node egress_harness.mjs test   the proxy with only 127.0.0.1 allowed, so a
//                                  loopback stub can stand in for a public site
//
// Starts a stub HTTP server and the proxy on loopback and prints one JSON line,
// {"proxy": <port>, "stub": <port>}, then runs until killed. The stub answers
// every request with JSON naming the method, path and Host it saw. Refusals the
// proxy logs go to stderr.
import http from 'node:http';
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
stub.listen(0, '127.0.0.1', () => {
  const proxy = createEgressProxy(options);
  proxy.listen(0, '127.0.0.1', () => {
    console.log(JSON.stringify({ proxy: proxy.address().port, stub: stub.address().port }));
  });
});
