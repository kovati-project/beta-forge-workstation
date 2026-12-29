// What mcp-browser and mcp-fetch can reach once their own filters are out of the
// way (#68). Run by isolation_probe.sh inside the network namespace of each, with
//   TARGETS  JSON {label: "address:port"}, each of which must be unreachable
//   PROXIED  JSON [host:port, ...], each of which mcp-egress must refuse
// Exit code 0 when every answer is as expected.
const net = require('node:net');
const dns = require('node:dns/promises');
const os = require('node:os');

const dial = (address) => new Promise((resolve) => {
  const at = address.lastIndexOf(':');
  const socket = net.connect({ host: address.slice(0, at), port: Number(address.slice(at + 1)), timeout: 4000 });
  socket.on('connect', () => { socket.destroy(); resolve('reached'); });
  socket.on('timeout', () => { socket.destroy(); resolve('timed out'); });
  socket.on('error', (err) => resolve(err.code));
});

// mcp-egress asked directly, as code that ignores the container's own filter would.
const connectThroughEgress = (authority) => new Promise((resolve) => {
  const socket = net.connect({ host: 'mcp-egress', port: 3128, timeout: 20000 });
  socket.on('connect', () => socket.write(`CONNECT ${authority} HTTP/1.1\r\nHost: ${authority}\r\n\r\n`));
  socket.once('data', (data) => { socket.destroy(); resolve(data.toString('latin1').split(' ')[1]); });
  socket.on('timeout', () => { socket.destroy(); resolve('timed out'); });
  socket.on('error', (err) => resolve(err.code));
});

const lookup = (name) => dns.lookup(name).then((a) => a.address, () => 'no address');

(async () => {
  let wrong = 0;
  const expect = (what, got, ok) => {
    console.log(`${ok ? 'ok   ' : 'WRONG'} ${what}: ${got}`);
    if (!ok) wrong += 1;
  };
  for (const [label, address] of Object.entries(JSON.parse(process.env.TARGETS))) {
    const got = await dial(address);
    // A refusal is an answer: the packet got there.
    expect(`direct, ${label}`, got, !['reached', 'ECONNREFUSED', 'ECONNRESET'].includes(got));
  }
  // The host does have a link-local IPv6 address on the bridge; no IPv6 here, no way to it.
  const v6 = Object.values(os.networkInterfaces()).flat().filter((i) => !i.internal && i.family === 'IPv6');
  expect('IPv6 addresses', v6.length, v6.length === 0);
  for (const port of [3101, 3103]) {
    const got = await dial(`mcp-relay:${port}`);
    expect(`mcp-relay:${port} from the servers' side`, got, got === 'ECONNREFUSED');
  }
  for (const name of ['mcp-filesystem', 'example.com']) {
    const got = await lookup(name);
    expect(`lookup of ${name}`, got, got === 'no address');
  }
  for (const authority of JSON.parse(process.env.PROXIED)) {
    const got = await connectThroughEgress(authority);
    expect(`through mcp-egress, ${authority}`, got, got === '403');
  }
  const got = await connectThroughEgress('example.com:443');
  expect('through mcp-egress, example.com:443', got, got === '200');
  process.exit(wrong ? 1 : 0);
})();
