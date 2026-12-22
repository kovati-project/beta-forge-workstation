// API key scopes, shared by Expose > API Keys and Admin > API Keys so the same
// action never produces different privileges depending on the page (#269).
//
// Enforced by the backend (loadout-manager/api/keys.py ACCESS_FOR_SCOPE, checked
// by tests/test_keys_api.py): `admin` is a full operator key, every other scope
// is read-only on the Loadout API (GET only, no admin routes). A key created
// with NO scope is an admin key (legacy behaviour), so the UI always sends one.
export const KEY_SCOPES = [
  { id: 'admin', label: 'Full access (admin: change anything, manage keys)' },
  { id: 'read-only', label: 'Read-only (view status, never change)' },
  { id: 'all-inference', label: 'All Inference (read-only on this API)' },
  { id: 'vllm-4gpu', label: 'vLLM 4-GPU (Qwen3.8-27B) (read-only on this API)' },
  { id: 'vllm-embed', label: 'vLLM embeddings (read-only on this API)' },
  { id: 'vllm-pair-a', label: 'vLLM Pair A (read-only on this API)' },
];

// "admin" or "read-only" for a key as GET /api/keys reports it. Older backends
// send no `access`; a key without a scope is admin there too.
export function keyAccess(key) {
  if (key?.access) return key.access;
  return !key?.scope || key.scope === 'admin' ? 'admin' : 'read-only';
}
