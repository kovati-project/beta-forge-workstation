import { useEffect, useRef, useState } from 'react';
import { flushSync } from 'react-dom';
import { Btn } from './Btn';
import { LiveStatus } from './LiveStatus';
import { useDialogs } from '../hooks/useDialogs';
import {
  createAssistantConfig,
  deleteAssistantConfig,
  discoverAssistantServers,
  getAssistantConfig,
  testAssistantConfig,
  updateAssistantConfig,
} from '../utils/loadoutAPI';
import { HOSTED_NOTICE, PROVIDER_LABELS, isHosted } from '../utils/assistantProviders';
import { errorNotice, noAnswer, noticeKind } from '../utils/apiErrors';

const NEW = '__new__';
// Settings every provider has: a bad one stays when the provider changes.
const REPLACEABLE_ANYWHERE = ['model', 'runs_on', 'timeout_s'];
// The settings a stored key belongs to. While one of them is invalid, a save or
// Test does not keep the stored key: only a key entered in the form is used.
const ENDPOINT_FIELDS = ['base_url', 'region', 'auth'];
const FIELD_LABELS = { base_url: 'Base URL', region: 'Region', auth: 'Authentication' };
const isMissing = (p) => p.kind === 'missing';

// What is wrong with the saved settings, by kind: a value of the wrong type, or none at all.
function problemSummary(problems) {
  const missing = problems.filter(isMissing).length;
  const invalid = problems.length - missing;
  if (missing && invalid) return 'some saved settings are missing and some have a value of the wrong type';
  if (missing) return missing > 1 ? 'some settings are missing from the saved config' : 'a setting is missing from the saved config';
  return invalid > 1 ? 'some saved settings have a value of the wrong type' : 'a saved setting has a value of the wrong type';
}

const keyState = (problems) => {
  const missing = problems.filter(isMissing).length;
  if (!missing) return 'invalid';
  return missing === problems.length ? 'missing' : 'invalid or missing';
};
const DEFAULT_URLS = { openai: 'http://vllm-4gpu:8000/v1', anthropic: 'https://api.anthropic.com' };

function initialFields(cfg, provider) {
  const same = cfg && cfg.provider === provider;
  return {
    baseUrl: same ? cfg.base_url ?? '' : DEFAULT_URLS[provider] ?? '',
    model: same ? cfg.model ?? '' : '',
    region: same ? cfg.region ?? '' : '',
    auth: same ? cfg.auth ?? 'aws' : 'aws',
    runsOn: same ? cfg.runs_on ?? 'auto' : 'auto',
  };
}

// One config's form. `cfg` is a saved config's public form (never a key), or null
// for a new one. Remounted (key) when another config is picked. `opening` is the
// note it starts with: what the form before it, for a new config, had done.
function ConfigForm({ cfg, services, onState, onCreated, onDeleted, onReread, canDelete, opening }) {
  const isNew = !cfg;
  const [name, setName] = useState('');
  const [provider, setProvider] = useState(cfg?.provider ?? 'openai');
  const [f, setF] = useState(() => initialFields(cfg, cfg?.provider ?? 'openai'));
  const [apiKey, setApiKey] = useState('');
  const [clearKey, setClearKey] = useState(false);
  const [servers, setServers] = useState(null);
  const [note, setNote] = useState(opening ? { text: opening } : null);  // { text, failed }
  const [busy, setBusy] = useState(null);  // 'test', 'save', 'delete' or 'forget'
  // The guard (#286): two clicks in one tick both see busy === null.
  const busyRef = useRef(false);
  const { confirm, notify, notifyIfGone } = useDialogs();
  const hosted = isHosted(provider, f.baseUrl);
  const problems = cfg?.problems ?? [];
  const keyProblems = problems.filter((p) => ENDPOINT_FIELDS.includes(p.field));
  const storedKey = !!(cfg?.api_key_set && keyProblems.length);
  const usesKey = provider !== 'bedrock' || f.auth === 'api_key';
  const set = (k) => (e) => setF((prev) => ({ ...prev, [k]: e.target.value }));

  useEffect(() => {
    if (provider !== 'openai') return;
    discoverAssistantServers().then((r) => setServers(r.servers)).catch(() => setServers([]));
  }, [provider]);

  const pickProvider = (p) => {
    setProvider(p);
    setF(initialFields(cfg, p));
    setApiKey('');
    setClearKey(false);
    setNote(null);
  };

  // Only the fields this provider uses. An empty key is left out (keep the stored one).
  const payload = () => {
    const body = { provider, model: f.model };
    if (provider === 'bedrock') {
      body.region = f.region;
      body.auth = f.auth;
    } else {
      body.base_url = f.baseUrl;
    }
    if (provider !== 'bedrock' && !hosted) body.runs_on = f.runsOn;
    if (usesKey && apiKey) body.api_key = apiKey;
    else if (usesKey && clearKey) body.api_key = '';
    // A stored setting the server could not read is shown as its default; a save
    // sends that, which replaces it, even where the form has no field for it.
    for (const { field } of problems) {
      const kept = provider === cfg.provider || REPLACEABLE_ANYWHERE.includes(field);
      if (!(field in body) && kept && cfg[field] !== undefined) body[field] = cfg[field];
    }
    return body;
  };

  const run = async (kind, fn) => {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(kind);
    try {
      await fn();
    } catch (e) {
      // With no answer, it may have been done: not said to have failed. A test
      // given up on (utils/saveLimit.js) says itself that nothing was saved.
      const given = kind === 'test' && e.unanswered;
      setNote({ text: noAnswer(e) && !given ? errorNotice(RUN_DOING[kind], e) : e.message, failed: true });
      // The configs as the server has them now: the change may have been made.
      // Not awaited: the button is free again whether or not this read is answered.
      if (noAnswer(e) && kind !== 'test') onReread();
    } finally {
      busyRef.current = false;
      setBusy(null);
    }
  };

  const test = () => run('test', async () => {
    setNote({ text: 'Testing…' });
    const r = await testAssistantConfig(cfg?.name ?? null, payload(), cfg?.timeout_s);
    if (!r.ok) setNote({ text: r.error, failed: true });
    else if (provider === 'bedrock') setNote({ text: `OK \u2014 ${r.models[0]} answered` });
    else setNote({ text: `OK \u2014 models: ${r.models.join(', ') || 'none'}` });
  });

  const save = ({ currentTarget }) => run('save', async () => {
    const saved = isNew ? name.trim() : cfg.name;
    setNote({ text: isNew ? 'Creating…' : 'Saving…' });
    try {
      const state = await (isNew ? createAssistantConfig({ name: saved, ...payload() })
        : updateAssistantConfig(saved, payload()));
      (isNew ? onCreated : onState)(state, saved, document.activeElement === currentTarget);
    } catch (e) {
      notifyIfGone(errorNotice(`saving assistant config "${saved}"`, e), { kind: noticeKind(e) });
      throw e;
    }
    setApiKey('');
    setClearKey(false);
    setNote({ text: 'Saved' });
  });

  // A stored key that the server cannot send. Only the key goes: nothing else is
  // sent, so the saved settings and unsaved edits in the form both stay.
  const removeKey = ({ currentTarget }) => run('forget', async () => {
    setNote({ text: 'Removing the stored key…' });
    let state;
    try {
      state = await updateAssistantConfig(cfg.name, { api_key: '' });
    } catch (e) {
      notifyIfGone(errorNotice(`removing the stored key of assistant config "${cfg.name}"`, e), { kind: noticeKind(e) });
      throw e;
    }
    setNote({ text: 'Stored key removed' });
    // The button goes with the warning. The next step is a new key, or, for AWS
    // credentials, none.
    onState(state, cfg.name, document.activeElement === currentTarget,
            usesKey ? 'input[type="password"]' : '[aria-label="Authentication"]');
  });

  const remove = async ({ currentTarget }) => {
    if (busyRef.current) return;
    if (!(await confirm({
      title: `Delete assistant config "${cfg.name}"?`,
      message: `Its saved provider, model and connection settings${cfg.api_key_set || cfg.api_key_unusable ? ', and its stored API key,' : ''} are removed. This cannot be undone.`,
      confirmLabel: 'Delete',
      danger: true,
    }))) return;
    await run('delete', async () => {
      setNote({ text: 'Deleting…' });
      try {
        const state = await deleteAssistantConfig(cfg.name);
        onDeleted(state, document.activeElement === currentTarget);
      } catch (e) {
        // With no answer, the configs are read again, and this form goes with a
        // config that is gone: the notice stays where the user is.
        (noAnswer(e) ? notify : notifyIfGone)(
          errorNotice(`deleting assistant config "${cfg.name}"`, e, `Could not delete assistant config "${cfg.name}"`),
          { kind: noticeKind(e) });
        throw e;
      }
    });
  };

  const keySet = !isNew && cfg.provider === provider && cfg.api_key_set && !storedKey;
  const endpointChanged = !isNew && cfg.provider === provider && (
    provider === 'bedrock' ? f.region !== cfg.region || f.auth !== cfg.auth : f.baseUrl !== cfg.base_url);
  const keyLabel = provider === 'bedrock' ? 'Bedrock API key' : 'API key';

  return (
    <div className="la-form">
      {isNew && (
        <label>Name
          <input aria-label="Config name" value={name} placeholder="e.g. claude, bedrock-eu"
                 onChange={(e) => setName(e.target.value)} />
        </label>
      )}
      <label>Provider
        <select aria-label="Provider" value={provider} onChange={(e) => pickProvider(e.target.value)}>
          {Object.entries(PROVIDER_LABELS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
      </label>

      {provider === 'openai' && servers && servers.length > 0 && (
        <div className="la-servers">
          {servers.map((s) => (
            <button key={s.service} className={`la-server ${s.reachable ? 'up' : 'down'}`}
                    disabled={!s.reachable}
                    onClick={() => setF((p) => ({ ...p, baseUrl: s.base_url, model: s.models[0] || '', runsOn: 'auto' }))}>
              {s.reachable ? '●' : '○'} {s.service}
              {s.models[0] && <span className="la-muted"> {s.models[0]}</span>}
            </button>
          ))}
        </div>
      )}

      {provider !== 'bedrock' && (
        <label>Base URL
          <input aria-label="Base URL" value={f.baseUrl} onChange={set('baseUrl')} />
        </label>
      )}
      {provider === 'bedrock' && (
        <>
          <label>Region
            <input aria-label="Region" value={f.region} placeholder="e.g. us-east-1" onChange={set('region')} />
          </label>
          <div className="la-muted">The endpoint is derived from the region (bedrock-runtime.&lt;region&gt;.amazonaws.com).</div>
          <label>Authentication
            <select aria-label="Authentication" value={f.auth} onChange={set('auth')}>
              <option value="aws">AWS credentials (environment, ~/.aws or role; SigV4)</option>
              <option value="api_key">Bedrock API key</option>
            </select>
          </label>
        </>
      )}

      <label>
        {provider === 'bedrock' ? 'Model or inference profile ID' : provider === 'openai' ? "Model (empty = server's first)" : 'Model (empty = first listed)'}
        <input aria-label="Model" value={f.model} onChange={set('model')}
               placeholder={provider === 'anthropic' ? 'e.g. claude-sonnet-5-5'
                 : provider === 'bedrock' ? 'e.g. us.anthropic.<model>-v1:0 (required, no default)' : ''} />
      </label>

      {usesKey && (
        <label>
          {keyLabel} {keySet ? '(set \u2014 leave empty to keep)' : provider === 'openai' ? '(optional)' : ''}
          <input type="password" aria-label={keyLabel} autoComplete="off" value={apiKey}
                 onChange={(e) => setApiKey(e.target.value)} />
        </label>
      )}
      {keySet && usesKey && (
        <label className="la-check">
          <input type="checkbox" checked={clearKey} onChange={(e) => setClearKey(e.target.checked)} />
          Clear the stored key
        </label>
      )}
      {cfg?.api_key_unusable && (
        <div className="la-bad-key">
          <div className="la-muted la-action-warn">
            The stored API key cannot be used and is not sent: it holds a character that an HTTP request cannot carry.{' '}
            {usesKey ? 'Enter a new key and save, or remove the stored one.' : 'You can remove it.'}
          </div>
          <Btn variant="gray" size="sm" onClick={removeKey} busy={busy === 'forget'} disabled={busy !== null}>Remove stored key</Btn>
        </div>
      )}
      {problems.length > 0 && (
        <div className="la-bad-settings">
          <div className="la-muted la-action-warn">
            This config is not used until it is fixed: {problemSummary(problems)}.
            The form shows the default in its place; saving stores that, or what you enter.
          </div>
          <ul className="la-muted la-action-warn">
            {problems.map((p) => <li key={p.field}>{p.message}</li>)}
          </ul>
          {storedKey && (
            <div className="la-muted la-action-warn la-key-again">
              While {keyProblems.map((p) => FIELD_LABELS[p.field]).join(' and ')} {keyProblems.length > 1 ? 'are' : 'is'} {keyState(keyProblems)},
              the stored key is not kept: saving removes it, and Test does not use it. Enter the key again to keep using one
              {provider === 'bedrock' ? ' (for a Bedrock API key, choose it under Authentication first)' : ''}.
            </div>
          )}
        </div>
      )}
      {endpointChanged && keySet && !apiKey && (
        <div className="la-muted la-warn">
          The stored key only goes to the endpoint it was saved for: changing it removes the key. Enter the new one to keep using this config.
        </div>
      )}

      {provider !== 'bedrock' && !hosted && (
        <label>
          Runs on
          <select aria-label="Runs on" value={f.runsOn} onChange={set('runsOn')}>
            <option value="auto">auto-detect</option>
            <option value="external">outside the managed stacks</option>
            {services.map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
        </label>
      )}
      {hosted && <div className="la-muted la-hosted-note">{HOSTED_NOTICE}</div>}

      {note?.failed && <div className="la-muted la-note" role="alert">{note.text}</div>}
      <LiveStatus className="la-muted la-note">{note?.failed ? null : note?.text}</LiveStatus>
      <div className="la-row">
        {!isNew && canDelete && <Btn variant="gray" size="sm" onClick={remove} busy={busy === 'delete'} disabled={busy !== null}>Delete</Btn>}
        <Btn variant="gray" size="sm" onClick={test} busy={busy === 'test'} disabled={busy !== null}>Test</Btn>
        <Btn data-save variant="cyan" size="sm" onClick={save} busy={busy === 'save'} disabled={busy !== null || (isNew && !name.trim())}>
          {isNew ? 'Create' : 'Save'}
        </Btn>
      </div>
    </div>
  );
}

// What run() was doing, for a request that got no answer (errorNotice).
const RUN_DOING = { test: 'testing the connection', save: 'saving', forget: 'removing the stored key', delete: 'deleting' };

// The config editor: pick a saved config (or a new one) and edit it. Activation
// is the picker in the panel header.
export function AssistantSettings({ config, onState }) {
  // After an action that got no answer: what the server has. A read that fails
  // leaves the configs as they were; the note already says it is not known.
  const reread = async () => {
    try { onState(await getAssistantConfig()); } catch { /* the note stands */ }
  };
  const [picked, setPicked] = useState(config.name);
  // A config that was deleted or renamed falls back to the active one.
  const selected = picked === NEW || config.configs.some((c) => c.name === picked) ? picked : config.name;
  const cfg = selected === NEW ? null : config.configs.find((c) => c.name === selected);
  const root = useRef(null);
  const [created, setCreated] = useState(null);  // the config Create has just made
  // Create and Delete rebuild the form, and the pressed button goes with it (as
  // Remove stored key does with its warning). Had it still the focus, `next` gets
  // it: otherwise it falls to the top of the page.
  const show = (state, name, hadFocus, next, isNew = false) => {
    flushSync(() => { onState(state); setPicked(name); setCreated(isNew ? name : null); });
    if (hadFocus) root.current?.querySelector(next)?.focus();
  };
  return (
    <div className="la-settings" ref={root}>
      <label>Saved config
        <select aria-label="Edit config" value={selected}
                onChange={(e) => { setCreated(null); setPicked(e.target.value); }}>
          {config.configs.map((c) => (
            <option key={c.name} value={c.name}>{c.name}{c.active ? ' (active)' : ''}</option>
          ))}
          <option value={NEW}>+ New config…</option>
        </select>
      </label>
      <ConfigForm key={selected} cfg={cfg} services={config.managed_services}
                  canDelete={cfg ? !cfg.active : false}
                  opening={selected === created ? 'Saved' : null}
                  onState={(state, name, hadFocus, next = '[data-save]') => show(state, name, hadFocus, next)}
                  onCreated={(state, name, hadFocus) => show(state, name, hadFocus, '[data-save]', true)}
                  onDeleted={(state, hadFocus) => show(state, state.name, hadFocus, '[aria-label="Edit config"]')}
                  onReread={reread} />
    </div>
  );
}
