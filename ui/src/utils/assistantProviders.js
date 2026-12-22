// Labels and notices for the loadout assistant's providers (#249).

export const PROVIDER_LABELS = {
  openai: 'OpenAI-compatible (local vLLM, LAN, hosted)',
  anthropic: 'Anthropic API',
  bedrock: 'Amazon Bedrock',
};

// Shown whenever a hosted provider is selected or active.
export const HOSTED_NOTICE = 'Hosted providers receive your messages and what the assistant\u2019s tools '
  + 'return: loadout names, descriptions, services and GPU status. Never secrets or logs.';
