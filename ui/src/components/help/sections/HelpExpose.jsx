import { Panel } from '../../Panel';
import { PRODUCT_NAME } from '../../../utils/productName';

export function HelpExpose() {
  const endpoints = [
    { service: 'vLLM (4-GPU)', port: '8002', path: '/v1', desc: 'Default: Qwen3.8-27B for chat, coding agents and autocomplete (all 4 GPUs)' },
    { service: 'vLLM (embeddings)', port: '8003', path: '/v1', desc: 'nomic-embed-text for RAG and codebase search' },
    { service: 'vLLM (pair-a)', port: '8000', path: '/v1', desc: 'Optional loadout: 34B–40B models via GPU 0+3' },
    { service: 'vLLM (pair-b)', port: '8001', path: '/v1', desc: 'inference-pair-b (GPU 1+2), or the text model of image-studio' },
    { service: 'vLLM (Huihui, bf16)', port: '8014, 8015', path: '/v1', desc: 'inference-huihui-4gpu (8014) or inference-huihui-coder-4gpu (8015), on all 4 GPUs' },
    { service: 'vLLM (Huihui, FP8)', port: '8004, 8005', path: '/v1', desc: 'inference-huihui-fp8-dual: the chat model on GPU 1+2, the Coder model on GPU 0+3' },
    { service: 'Whisper STT', port: '9099', path: '/v1/audio/transcriptions', desc: 'Speech-to-text (audio → text)' },
    { service: 'Piper TTS', port: '5000', path: '/v1/audio/speech', desc: 'Text-to-speech (text → audio)' },
  ];

  const mcpServers = [
    { name: 'mcp-filesystem', port: '3100', desc: 'Read-only access to the documents, datasets, outputs and notebooks folders under /data/ on the workstation.' },
    { name: 'mcp-browser', port: '3101', desc: 'Headless browser control via Playwright. Enables web scraping and automation.' },
    { name: 'mcp-code-exec', port: '3102', desc: 'Sandboxed Python execution, with no network access.' },
    { name: 'mcp-fetch', port: '3103', desc: 'HTTP fetch; returns pages as markdown.' },
  ];

  return (
    <div className="help-section">
      <div className="help-section-header">
        <h2 className="help-section-title">Expose</h2>
        <p className="help-section-subtitle">
          The Expose page manages how {PRODUCT_NAME} makes its services available to external clients: AI tools, API consumers, and MCP-compatible agents.
        </p>
      </div>

      <Panel title="OpenAI-Compatible Endpoints">
        <div className="help-body">
          <p>All inference services expose an OpenAI-compatible <span className="help-code">/v1</span> API. Their ports are bound to the workstation&apos;s loopback (127.0.0.1). From another machine, reach the vLLM servers at one base URL, <span className="help-code">https://ai.local/v1</span>, with the API key <span className="help-code">LLM_PROXY_LAN_API_KEY</span> from <span className="help-code">docker/.env</span>, and pick the server with the model name (<span className="help-code">kovati-chat</span> is always the active loadout&apos;s chat model; embeddings work the same way). The ports below answer on the workstation itself.</p>
          <p>Whisper and Piper are not served at <span className="help-code">https://ai.local/v1</span>. From another machine, open an SSH tunnel and keep it open, for example <span className="help-code">ssh -N -L 9099:127.0.0.1:9099 &lt;user&gt;@&lt;workstation&gt;</span> for Whisper (use 5000 in both places for Piper), then use <span className="help-code">http://127.0.0.1:9099/v1/audio/transcriptions</span> on your machine.</p>
          <table className="help-table" style={{marginTop: 8}}>
            <thead>
              <tr>
                <th>Service</th>
                <th>Port</th>
                <th>Path</th>
                <th>Use</th>
              </tr>
            </thead>
            <tbody>
              {endpoints.map((e) => (
                <tr key={e.service}>
                  <td><strong>{e.service}</strong></td>
                  <td><span className="help-code">{e.port}</span></td>
                  <td><span className="help-code">{e.path}</span></td>
                  <td>{e.desc}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="help-tip" style={{marginTop: 10}}>
            <strong>How to connect:</strong> Click the copy button next to the LAN base URL and paste it as the <span className="help-code">base_url</span> in your client, with the key as its API key. The client must resolve <span className="help-code">ai.local</span> and trust Caddy&apos;s certificate. The status indicator shows whether each server is running; only the active loadout&apos;s models answer.
          </div>
        </div>
      </Panel>

      <Panel title="MCP Servers">
        <div className="help-body">
          <p>Model Context Protocol (MCP) servers extend AI agents with tool capabilities — file access, web browsing, code execution, and HTTP fetching.</p>
          <p>The MCP servers are not published on the host. Clients on the Docker network reach them as <span className="help-code">http://&lt;server&gt;:&lt;port&gt;/mcp</span> and must send <span className="help-code">Authorization: Bearer &lt;token&gt;</span>. Each server has its own token: <span className="help-code">MCP_FILESYSTEM_TOKEN</span>, <span className="help-code">MCP_BROWSER_TOKEN</span>, <span className="help-code">MCP_CODE_EXEC_TOKEN</span> or <span className="help-code">MCP_FETCH_TOKEN</span> in <span className="help-code">docker/.env</span> (the exported config has a placeholder, never the real token).</p>
          <table className="help-table" style={{marginTop: 8}}>
            <thead>
              <tr>
                <th>Server</th>
                <th>Port</th>
                <th>Capability</th>
              </tr>
            </thead>
            <tbody>
              {mcpServers.map((s) => (
                <tr key={s.name}>
                  <td><span className="help-code">{s.name}</span></td>
                  <td><span className="help-code">{s.port}</span></td>
                  <td>{s.desc}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <h3 style={{marginTop: 12}}>Adding an MCP server to Claude Code</h3>
          <p>Claude Desktop can&apos;t use these servers directly, because its config file only starts programs on the same computer.</p>
          <ol className="help-steps" style={{marginTop: 6}}>
            <li className="help-step">
              <span className="help-step-number">1</span>
              <div className="help-step-body">Ensure the MCP server is running: its card has an on/off button (the Tools page has the same switch).</div>
            </li>
            <li className="help-step">
              <span className="help-step-number">2</span>
              <div className="help-step-body">Click <strong>Test</strong> on its card to verify the server is reachable.</div>
            </li>
            <li className="help-step">
              <span className="help-step-number">3</span>
              <div className="help-step-body">The servers are not published on the host. On the workstation, publish the server&apos;s port on <span className="help-code">127.0.0.1</span> only, with a compose override as <span className="help-code">docs/runbooks/mcp-client-access.md</span> shows. For <span className="help-code">mcp-browser</span> and <span className="help-code">mcp-fetch</span> the port is published on <span className="help-code">mcp-relay</span>, not on the server itself.</div>
            </li>
            <li className="help-step">
              <span className="help-step-number">4</span>
              <div className="help-step-body">If Claude Code runs on another computer, open an SSH tunnel there and keep it open: <span className="help-code">ssh -N -L &lt;port&gt;:127.0.0.1:&lt;port&gt; &lt;user&gt;@&lt;workstation&gt;</span>, with the port from the table above.</div>
            </li>
            <li className="help-step">
              <span className="help-step-number">5</span>
              <div className="help-step-body">On the computer with Claude Code, run <span className="help-code">claude mcp add --transport http &lt;name&gt; http://127.0.0.1:&lt;port&gt;/mcp --header &quot;Authorization: Bearer &lt;token&gt;&quot;</span>, with the server&apos;s name and its token from <span className="help-code">docker/.env</span>. The token is then kept in Claude Code&apos;s own settings (<span className="help-code">~/.claude.json</span>) on that computer, and the command in your shell history: treat both like <span className="help-code">docker/.env</span>. Add <span className="help-code">--scope user</span> to have the server in every folder, not only the one you run this in.</div>
            </li>
          </ol>
          <p style={{marginTop: 8}}>You can write the entry into a project&apos;s <span className="help-code">.mcp.json</span> instead. <strong>Copy</strong> on a card copies that server&apos;s entry, and <strong>Export config for Claude Code (.mcp.json)</strong> downloads those of the running servers (<span className="help-code">kovati-mcp-config-&lt;date&gt;.json</span>). Both hold a placeholder where the token goes, and the address on the Docker network: from outside it, use <span className="help-code">http://127.0.0.1:&lt;port&gt;/mcp</span>. Keep a <span className="help-code">.mcp.json</span> with a token in it out of version control.</p>
        </div>
      </Panel>

      <Panel title="API Keys">
        <div className="help-body">
          <p>API keys give programs access to the {PRODUCT_NAME} API (port 8800). They are checked only when API enforcement (<span className="help-code">LOADOUT_REQUIRE_AUTH</span>, off by default) or appliance mode is on. They are not the key for the model endpoint: that is <span className="help-code">LLM_PROXY_LAN_API_KEY</span> (above). With enforcement on, creating, listing and deleting keys needs the admin role.</p>
          <h3>Generating a key</h3>
          <ol className="help-steps" style={{marginTop: 6}}>
            <li className="help-step">
              <span className="help-step-number">1</span>
              <div className="help-step-body">Click <strong>+ Create New Key</strong>. Enter a descriptive <strong>Key Name</strong> (e.g., <span className="help-code">monitoring-script</span>) and choose a <strong>Scope</strong>: <strong>Read-only</strong> can only read, <strong>Full access</strong> (admin) can change anything.</div>
            </li>
            <li className="help-step">
              <span className="help-step-number">2</span>
              <div className="help-step-body">Click <strong>Generate Key</strong>. The key is displayed once: click <strong>Copy Token</strong> before you close the dialog. It will not be shown again. If you leave the page before it appears, revoke that key and create a new one.</div>
            </li>
            <li className="help-step">
              <span className="help-step-number">3</span>
              <div className="help-step-body">The key appears in the keys list with its scope, creation date and last-used timestamp. <strong>Revoke</strong> deletes it after you confirm. To replace a key, create the new one and move what uses it over first, then revoke the old one.</div>
            </li>
          </ol>
          <div className="help-warn" style={{marginTop: 8}}>
            <strong>Important:</strong> If you lose a key, generate a new one, then revoke the lost one. There is no way to retrieve the full key value after the initial reveal. While API enforcement is on, the last admin key can be revoked only by an admin signed in through <span className="help-code">https://ai.local/loadout/</span>.
          </div>
        </div>
      </Panel>

      <Panel title="External Access">
        <div className="help-body">
          <p>Shows whether the Caddy reverse proxy is running and the routes it is configured to serve: host, path, target and whether Authentik sign-in applies. It is read from Caddy and cannot be changed here; to change a route, edit the Caddyfile (<span className="help-code">/data/caddy/Caddyfile</span>) on the workstation.</p>
          <div className="help-warn">
            <strong>Security note:</strong> Only expose services that require external access, and only behind TLS with Authentik sign-in or a key.
          </div>
        </div>
      </Panel>
    </div>
  );
}
