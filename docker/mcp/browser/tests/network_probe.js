// What a real client on the Docker network sees (run by the CI workflow, see
// .github/workflows/mcp-code-exec.yml, from a throwaway container on
// ai-workstation: `node network_probe.js` with the token in $T):
// the token is required on the public ports of mcp-filesystem and mcp-browser,
// and Playwright's own port (3102 in mcp-browser) is not reachable at all.
// Exit code 0 when every answer is as expected.
const body = JSON.stringify({
  jsonrpc: '2.0', id: 1, method: 'initialize',
  params: { protocolVersion: '2025-03-26', capabilities: {}, clientInfo: { name: 'ci', version: '1' } },
});
const base = { 'Content-Type': 'application/json', Accept: 'application/json, text/event-stream' };

async function probe(url, token) {
  try {
    const headers = token ? { ...base, Authorization: `Bearer ${token}` } : base;
    const r = await fetch(url, { method: 'POST', body, headers, signal: AbortSignal.timeout(10000) });
    return r.status;
  } catch (e) {
    return 'refused';
  }
}

(async () => {
  const T = process.env.T;
  if (!T) { console.error('set T to the token'); process.exit(2); }
  const got = {
    'filesystem, no token': await probe('http://mcp-filesystem:3100/mcp'),
    'filesystem, wrong token': await probe('http://mcp-filesystem:3100/mcp', 'wrong-token-wrong-token'),
    'filesystem, token': await probe('http://mcp-filesystem:3100/mcp', T),
    'browser, no token': await probe('http://mcp-browser:3101/mcp'),
    'browser, wrong token': await probe('http://mcp-browser:3101/mcp', 'wrong-token-wrong-token'),
    'browser, token': await probe('http://mcp-browser:3101/mcp', T),
    'playwright port direct, token': await probe('http://mcp-browser:3102/mcp', T),
    'playwright port direct, no token': await probe('http://mcp-browser:3102/mcp'),
  };
  const want = {
    'filesystem, no token': 401, 'filesystem, wrong token': 401, 'filesystem, token': 200,
    'browser, no token': 401, 'browser, wrong token': 401, 'browser, token': 200,
    'playwright port direct, token': 'refused', 'playwright port direct, no token': 'refused',
  };
  console.log(got);
  process.exit(JSON.stringify(got) === JSON.stringify(want) ? 0 : 1);
})();
