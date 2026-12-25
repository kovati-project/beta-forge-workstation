// One token per MCP server (#215), against the real containers (run by
// .github/workflows/mcp-code-exec.yml from a throwaway container on
// ai-workstation). Every server is tried with every token: it must take its own,
// refuse the other three, and take the shared MCP_AUTH_TOKEN only when
// LEGACY=1. Exit code 0 when every answer is as expected.
const SERVERS = {
  MCP_FILESYSTEM_TOKEN: 'http://mcp-filesystem:3100/mcp',
  MCP_BROWSER_TOKEN: 'http://mcp-browser:3101/mcp',
  MCP_CODE_EXEC_TOKEN: 'http://mcp-code-exec:3102/mcp',
  MCP_FETCH_TOKEN: 'http://mcp-fetch:3103/mcp',
};
const TOKENS = [...Object.keys(SERVERS), 'MCP_AUTH_TOKEN'];
const body = JSON.stringify({
  jsonrpc: '2.0', id: 1, method: 'initialize',
  params: { protocolVersion: '2025-03-26', capabilities: {}, clientInfo: { name: 'ci', version: '1' } },
});

async function status(url, token) {
  const headers = { 'Content-Type': 'application/json', Accept: 'application/json, text/event-stream',
                    Authorization: `Bearer ${token}` };
  // A just-recreated server may not be listening yet.
  for (let attempt = 0; ; attempt++) {
    try {
      const r = await fetch(url, { method: 'POST', body, headers, signal: AbortSignal.timeout(10000) });
      await r.body?.cancel();
      return r.status;
    } catch (e) {
      if (attempt >= 90) return 'refused';
      await new Promise((resolve) => setTimeout(resolve, 1000));
    }
  }
}

(async () => {
  const legacy = process.env.LEGACY === '1';
  if (TOKENS.some((name) => !process.env[name])) { console.error(`set ${TOKENS.join(', ')}`); process.exit(2); }
  let wrong = 0;
  for (const [own, url] of Object.entries(SERVERS)) {
    for (const name of TOKENS) {
      const want = name === own || (name === 'MCP_AUTH_TOKEN' && legacy) ? 200 : 401;
      const got = await status(url, process.env[name]);
      if (got !== want) wrong++;
      console.log(`${got === want ? 'ok  ' : 'FAIL'} legacy=${legacy ? 1 : 0} ${url} with ${name}: ${got}`);
    }
  }
  process.exit(wrong ? 1 : 0);
})();
