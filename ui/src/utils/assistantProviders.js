// Labels and notices for the loadout assistant's providers (#249).

export const PROVIDER_LABELS = {
  openai: 'OpenAI-compatible (local vLLM, LAN, hosted)',
  anthropic: 'Anthropic API',
  bedrock: 'Amazon Bedrock',
};

// Shown whenever a hosted provider is selected or active.
export const HOSTED_NOTICE = 'Hosted providers receive your messages and what the assistant\u2019s tools '
  + 'return: loadout names, descriptions, services and GPU status. Never secrets or logs.';

// Mirrors api/assistant.py is_hosted: Bedrock always; Anthropic unless its base URL
// is this machine, the LAN or a container (a vLLM or LiteLLM serving /v1/messages).
// Such a server is handled like an OpenAI-compatible one (self-protection, no
// "hosted" notice). The server decides; this only keeps the form's hints in step.
// `host` is normally URL.hostname, which the WHATWG parser has already turned
// from 127.1, 0x7f.0.0.1 or 0177.0.0.1 into 127.0.0.1 and an IPv6 literal into
// its bracketed, compressed form. A bare string is accepted too.
function ipv4Private(a, b) {
  return a === 10 || a === 127 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168);
}

function ipv6Private(h) {
  if (h === '::1') return true;
  const mapped = /^::ffff:(?:(\d+)\.(\d+)\.\d+\.\d+|([0-9a-f]{1,4}):[0-9a-f]{1,4})$/.exec(h);
  if (mapped) {
    if (mapped[1] !== undefined) return ipv4Private(Number(mapped[1]), Number(mapped[2]));
    const hi = parseInt(mapped[3], 16);
    return ipv4Private(hi >> 8, hi & 255);
  }
  const first = /^([0-9a-f]{1,4})(?::|$)/.exec(h);
  if (!first) return false;
  const w = parseInt(first[1], 16);
  return (w & 0xfe00) === 0xfc00;      // fc00::/7; fe80::/10 and 169.254/16 are not local (as in the backend)
}

export function isPrivateHost(host) {
  let h = String(host || '').toLowerCase().replace(/\.$/, '');
  if (h.startsWith('[') && h.endsWith(']')) h = h.slice(1, -1);
  if (h.includes(':')) return ipv6Private(h.split('%')[0]);
  if (/^(?:0x[0-9a-f]*|\d+)(?:\.(?:0x[0-9a-f]*|\d+)){0,3}$/.test(h)) {
    try {
      h = new URL(`http://${h}`).hostname;          // same reading as the OS resolver
    } catch {
      return false;
    }
  }
  if (!h || h === 'localhost' || !h.includes('.') || /\.(local|lan|internal)$/.test(h)) return true;
  const m = /^(\d+)\.(\d+)\.\d+\.\d+$/.exec(h);
  return m ? ipv4Private(Number(m[1]), Number(m[2])) : false;
}

export function isHosted(provider, baseUrl) {
  if (provider === 'bedrock') return true;
  if (provider !== 'anthropic') return false;
  try {
    return !isPrivateHost(new URL(baseUrl).hostname);
  } catch {
    return true;                       // not a URL yet: show the notice
  }
}
