// API key scopes, shared by Expose > API Keys and Admin > API Keys so the same
// action never produces different privileges depending on the page (#269).
//
// Enforced by the backend (loadout-manager/api/keys.py ACCESS_FOR_SCOPE, checked
// by tests/test_keys_api.py): `admin` is a full operator key, `read-only` is GET
// only, no admin routes. Model servers take no keys. A key created with NO scope
// is an admin key (legacy behaviour), so the UI always sends one.
import { asSentence, errorNotice } from './apiErrors.js';

export const KEY_SCOPES = [
  { id: 'admin', label: 'Full access (admin: change anything, manage keys)' },
  { id: 'read-only', label: 'Read-only (view status, never change)' },
];

// "admin" or "read-only" for a key as GET /api/keys reports it. Older backends
// send no `access`; a key without a scope is admin there too.
export function keyAccess(key) {
  if (key?.access) return key.access;
  return !key?.scope || key.scope === 'admin' ? 'admin' : 'read-only';
}

// For a key that was made after the user left the page that asked for it. Its value
// is not in here: it is a secret, and this is shown on whatever page is open.
export const keyNotShown = (name) => `API key "${name}" was created after you left its page, so it was not shown. `
  + 'It works, but its value cannot be shown again: refresh the key list, revoke it and create a new one.';

// For a create that got no answer (utils/saveLimit.js): the key may exist, and its
// value is lost then. Names are unique, so an older key of this name must not be
// revoked for it.
export const keyUnconfirmed = (name, error) => `${errorNotice(`creating API key "${name}"`, error)} `
  + `If it was created, its value cannot be shown again: if the key list has "${name}" with a Created `
  + 'time of just now, revoke it and create a new one.';

// For the 409 to a later try with that name: the first one may have made the key.
export const keyTakenAfterUnconfirmed = (name, error) => `${asSentence(error.message)} The earlier request `
  + 'that got no answer may have created it, and then its value cannot be shown again: if the key list '
  + `has "${name}" with a Created time of that request, revoke it and create a new one.`;
