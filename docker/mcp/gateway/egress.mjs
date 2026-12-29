/*
 * The way out for mcp-browser and mcp-fetch (#68): a forward proxy.
 *
 *   node egress.mjs [port]      (default 3128)
 *
 * Both servers are on an internal network without a route out, so this is the
 * only thing they can send a request to. It resolves each name itself and only
 * connects to public addresses, with the policy of browser/egress-proxy.mjs. The
 * filters inside the two containers (#272) stop a page from steering the tools;
 * this one also holds when the container itself is taken over.
 */

import { createEgressProxy } from './egress-proxy.mjs';

const port = Number(process.argv[2] ?? 3128);

function die(message) {
  console.error(`mcp-egress: ${message}`);
  process.exit(1);
}

if (!Number.isInteger(port) || port < 1 || port > 65535) die(`bad port ${process.argv[2]}`);
const server = createEgressProxy({ name: 'mcp-egress' });
server.maxConnections = 512;
server.on('error', (err) => die(err.message));
server.listen(port, '0.0.0.0', () => console.error(`mcp-egress: listening on :${port}`));
// PID 1 gets no default signal handling.
for (const sig of ['SIGTERM', 'SIGINT']) process.on(sig, () => process.exit(0));
