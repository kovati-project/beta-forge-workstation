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
export function isPrivateHost(host) {
  const h = String(host || '').toLowerCase().replace(/\.$/, '');
  if (!h || h === 'localhost' || !h.includes('.') || /\.(local|lan|internal)$/.test(h)) return true;
  const m = /^(\d+)\.(\d+)\.\d+\.\d+$/.exec(h);
  if (!m) return false;
  const [a, b] = [Number(m[1]), Number(m[2])];
  return a === 10 || a === 127 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168);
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
