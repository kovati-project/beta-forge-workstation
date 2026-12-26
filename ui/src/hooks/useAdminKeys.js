import { useRef, useState } from 'react';
import { adminAPI } from '../utils/adminAPI';
import { keyAccess, keyNotShown, keyUnconfirmed } from '../utils/keyScopes';
import { useDialogs } from './useDialogs';
import { errorNotice } from '../utils/apiErrors';

// The generate form and revoke of Admin > API Keys. Called by AdminPanel, not by
// the section: the new key, shown only once, stays when another tab is shown.
export function useAdminKeys({ setApiKeys, deleting, setError, failed, reloadKeys }) {
  const { confirm, notifyIfGone } = useDialogs();

  // Create-key form state
  const [newKeyName, setNewKeyName] = useState('');
  // Least privilege by default; a key without a scope would be an admin key (#269).
  const [newKeyScope, setNewKeyScope] = useState('read-only');
  const [createdKey, setCreatedKey] = useState(null);
  const [keyFormError, setKeyFormError] = useState(null);
  const [keyFormBusy, setKeyFormBusy] = useState(false);
  const generating = useRef(false); // the busy button does not stop a second submit in the same tick
  // An alert, read again on a repeat; coming back to the tab does not repeat it.
  const failKeyForm = (text) => {
    setKeyFormError(text);
    failed.deliver('keyForm');
  };

  // After no answer. Not awaited by the caller: its button unlocks at once.
  const readKeysAgain = async () => {
    if (!(await reloadKeys())) failed.deliver('keys');
  };

  const handleGenerateKey = async (e) => {
    e.preventDefault();
    if (generating.current) return;
    if (!newKeyName.trim()) {
      failKeyForm('Key name is required');
      return;
    }
    generating.current = true;
    setKeyFormBusy(true);
    setKeyFormError(null);
    setCreatedKey(null);
    const name = newKeyName.trim();
    try {
      const result = await adminAPI.generateKey(name, newKeyScope);
      setCreatedKey(result);
      notifyIfGone(keyNotShown(result.name), { kind: 'warning' });
      setApiKeys(prev => [...prev, {
        name: result.name, created: result.created, last_used: null,
        prefix: result.key.slice(0, 10) + '...',
        scope: result.scope ?? newKeyScope, access: keyAccess({ ...result, scope: result.scope ?? newKeyScope }),
      }]);
      setNewKeyName('');
    } catch (err) {
      if (err.unanswered) {
        failKeyForm(keyUnconfirmed(name, err));
        notifyIfGone(keyUnconfirmed(name, err), { kind: 'warning' });
        readKeysAgain();
      } else {
        failKeyForm(err.message);
        notifyIfGone(`Could not generate API key ${name}: ${err.message}`, { kind: 'error' });
      }
    } finally {
      generating.current = false;
      setKeyFormBusy(false);
    }
  };

  const handleDeleteKey = async (name) => {
    if (deleting.isBusy(`key:${name}`)) return;
    if (!(await confirm({
      title: `Revoke API key "${name}"?`, message: 'Anything using it loses access.',
      confirmLabel: 'Revoke', danger: true,
    }))) return;
    await deleting.run(`key:${name}`, async () => {
      setError(null);
      try {
        await adminAPI.deleteKey(name);
        setApiKeys(prev => prev.filter(k => k.name !== name));
      } catch (err) {
        const said = errorNotice(`revoking API key "${name}"`, err);
        setError(err.unanswered ? said : `Revoke key failed: ${err.message}`);
        notifyIfGone(said, { kind: err.unanswered ? 'warning' : 'error' });
        if (err.unanswered) readKeysAgain();
      }
    });
  };

  return {
    newKeyName, setNewKeyName,
    newKeyScope, setNewKeyScope,
    createdKey, keyFormError, keyFormBusy,
    handleGenerateKey, handleDeleteKey,
  };
}
