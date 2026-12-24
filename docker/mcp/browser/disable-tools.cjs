/*
 * Build step of the mcp-browser image (issue #272): remove Playwright MCP tools
 * that run code in Playwright's own Node process instead of in the page.
 *
 * Code run there does not go through Chromium, so the egress filter
 * (egress-proxy.mjs) does not see its network calls, and it can reach every
 * service on the Docker networks. Playwright MCP has no option to turn a core
 * tool off, so this moves each listed tool from the "core" capability to one
 * that is never enabled; Playwright MCP then neither lists nor runs it.
 * browser_evaluate stays: it runs in the page, where the filter applies.
 *
 *   node disable-tools.cjs <app dir> <tool name>...
 *
 * Fails (exit 1) unless each tool is found exactly once, so a Playwright MCP
 * upgrade that moves the code breaks the build instead of silently keeping
 * the tool. test_browser_container.py checks the served tool list.
 */
'use strict';

const fs = require('node:fs');

const DISABLED = 'kovati-disabled';
const [appDir, ...tools] = process.argv.slice(2);
if (!appDir || tools.length === 0) {
  console.error('usage: node disable-tools.cjs <app dir> <tool name>...');
  process.exit(1);
}

const file = require.resolve('playwright-core/lib/coreBundle', { paths: [appDir] });
let source = fs.readFileSync(file, 'utf8');
for (const tool of tools) {
  const escaped = tool.replace(/[^A-Za-z0-9_]/g, '\\$&');
  const pattern = new RegExp(`capability:\\s*"core"(,\\s*schema:\\s*\\{\\s*name:\\s*"${escaped}")`, 'g');
  const matches = source.match(pattern) || [];
  if (matches.length !== 1) {
    console.error(`disable-tools: expected one definition of ${tool} in ${file}, found ${matches.length}`);
    process.exit(1);
  }
  source = source.replace(pattern, `capability: "${DISABLED}"$1`);
  console.log(`disable-tools: ${tool} disabled`);
}
fs.writeFileSync(file, source);
