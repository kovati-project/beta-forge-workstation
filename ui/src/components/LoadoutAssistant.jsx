import { useEffect, useRef, useState } from 'react';
import { Btn } from './Btn';
import {
  assistantChat,
  confirmAssistantAction,
  discoverAssistantServers,
  dismissAssistantAction,
  getAssistantConfig,
  saveAssistantConfig,
  testAssistantBackend,
} from '../utils/loadoutAPI';
import './LoadoutAssistant.css';

const ACTION_LABELS = {
  create_loadout: 'Created',
  update_loadout: 'Updated',
  activate_loadout: 'Proposed: activate',
  stop_loadouts: 'Proposed: stop all',
};

function ActionChip({ action }) {
  const target = action.args?.name ? ` ${action.args.name}` : '';
  const label = `${ACTION_LABELS[action.tool] || action.tool}${target}`;
  return (
    <div className={`la-action ${action.ok ? 'ok' : 'fail'}`}>
      {action.ok ? '✓' : '✗'} {label}
      {!action.ok && action.result?.error && (
        <div className="la-action-error">{action.result.error}</div>
      )}
      {action.ok && action.result?.warnings?.length > 0 && (
        <div className="la-action-warn">{action.result.warnings.join(' · ')}</div>
      )}
    </div>
  );
}

// A switch or stop the assistant asked for. Nothing has happened yet: the text
// comes from the server's record of the proposal, and only this button runs it.
function Proposal({ proposal, onResolved }) {
  const [state, setState] = useState({ phase: 'pending', message: null });

  const confirm = async () => {
    setState({ phase: 'working', message: null });
    try {
      const r = await confirmAssistantAction(proposal.id);
      setState({ phase: 'done', message: r.message });
      onResolved(true);
    } catch (e) {
      setState({ phase: 'failed', message: e.message });
    }
  };

  const dismiss = async () => {
    setState({ phase: 'dismissed', message: null });
    try { await dismissAssistantAction(proposal.id); } catch { /* it expires on its own */ }
  };

  return (
    <div className={`la-proposal ${state.phase}`}>
      <div className="la-proposal-text">{proposal.summary}</div>
      {(state.phase === 'pending' || state.phase === 'failed') && (
        <div className="la-row">
          <Btn variant="cyan" size="sm" onClick={confirm}>Confirm</Btn>
          <Btn variant="gray" size="sm" onClick={dismiss}>Dismiss</Btn>
        </div>
      )}
      {state.phase === 'working' && <div className="la-muted">Working…</div>}
      {state.phase === 'done' && <div className="la-action ok">✓ {state.message}</div>}
      {state.phase === 'dismissed' && <div className="la-muted">Dismissed</div>}
      {state.phase === 'failed' && <div className="la-action-error">{state.message}</div>}
    </div>
  );
}

function Settings({ config, onSaved }) {
  const [baseUrl, setBaseUrl] = useState(config.base_url);
  const [model, setModel] = useState(config.model);
  const [apiKey, setApiKey] = useState('');
  const [runsOn, setRunsOn] = useState(config.runs_on);
  const [servers, setServers] = useState(null);
  const [note, setNote] = useState(null);

  useEffect(() => {
    discoverAssistantServers().then((r) => setServers(r.servers)).catch(() => setServers([]));
  }, []);

  const test = async () => {
    setNote('Testing…');
    try {
      const r = await testAssistantBackend({ base_url: baseUrl, ...(apiKey ? { api_key: apiKey } : {}) });
      setNote(r.ok ? `OK — models: ${r.models.join(', ') || 'none'}` : r.error);
    } catch (e) {
      setNote(e.message);
    }
  };

  const save = async () => {
    try {
      const update = { base_url: baseUrl, model, runs_on: runsOn };
      if (apiKey) update.api_key = apiKey;
      onSaved(await saveAssistantConfig(update));
    } catch (e) {
      setNote(e.message);
    }
  };

  return (
    <div className="la-settings">
      <div className="la-muted">Any OpenAI-compatible server: local vLLM, LAN, or hosted.</div>
      {servers && servers.length > 0 && (
        <div className="la-servers">
          {servers.map((s) => (
            <button key={s.service} className={`la-server ${s.reachable ? 'up' : 'down'}`}
                    disabled={!s.reachable}
                    onClick={() => { setBaseUrl(s.base_url); setModel(s.models[0] || ''); setRunsOn('auto'); }}>
              {s.reachable ? '●' : '○'} {s.service}
              {s.models[0] && <span className="la-muted"> {s.models[0]}</span>}
            </button>
          ))}
        </div>
      )}
      <label>Base URL<input value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} /></label>
      <label>Model (empty = server's first)<input value={model} onChange={(e) => setModel(e.target.value)} /></label>
      <label>
        API key {config.api_key_set ? '(set — leave empty to keep)' : '(optional)'}
        <input type="password" value={apiKey} onChange={(e) => setApiKey(e.target.value)} />
      </label>
      <label>
        Runs on
        <select value={runsOn} onChange={(e) => setRunsOn(e.target.value)}>
          <option value="auto">auto-detect</option>
          <option value="external">outside the managed stacks</option>
          {config.managed_services.map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
      </label>
      {note && <div className="la-muted la-note">{note}</div>}
      <div className="la-row">
        <Btn variant="gray" size="sm" onClick={test}>Test</Btn>
        <Btn variant="cyan" size="sm" onClick={save}>Save</Btn>
      </div>
    </div>
  );
}

export function LoadoutAssistant({ onChanged }) {
  const [config, setConfig] = useState(null);
  const [showSettings, setShowSettings] = useState(false);
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const logRef = useRef(null);

  useEffect(() => {
    getAssistantConfig().then(setConfig).catch((e) => setError(e.message));
  }, []);

  useEffect(() => {
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [messages, busy]);

  const send = async () => {
    const text = input.trim();
    if (!text || busy) return;
    const next = [...messages, { role: 'user', content: text }];
    setMessages(next);
    setInput('');
    setBusy(true);
    setError(null);
    try {
      const r = await assistantChat(next.map(({ role, content }) => ({ role, content })));
      setMessages([...next, { role: 'assistant', content: r.reply, actions: r.actions,
                              proposals: r.proposals }]);
      if (r.actions?.some((a) => a.ok)) onChanged?.();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="loadout-assistant">
      <div className="la-header">
        <div>
          <div className="la-title">Loadout assistant</div>
          {config && (
            <div className="la-muted">
              {config.model || 'auto model'} @ {config.base_url}
              {' · '}
              <span className={config.can_switch ? 'la-ok' : 'la-warn'}
                    title={config.switch_refusal || config.self?.reason}>
                {config.can_switch ? 'can propose switches (you confirm)' : `edit-only (runs on ${config.self?.service})`}
              </span>
            </div>
          )}
        </div>
        <Btn variant="gray" size="sm" onClick={() => setShowSettings((s) => !s)}>
          {showSettings ? 'Close' : 'Server'}
        </Btn>
      </div>

      {showSettings && config && (
        <Settings config={config} onSaved={(c) => { setConfig(c); setShowSettings(false); }} />
      )}

      <div className="la-log" ref={logRef}>
        {messages.length === 0 && (
          <div className="la-muted">
            e.g. “make a loadout with the Huihui coder on pair B and ComfyUI on GPU0”
          </div>
        )}
        {messages.map((m, i) => (
          <div key={i} className={`la-msg la-${m.role}`}>
            <div className="la-content">{m.content}</div>
            {m.actions?.map((a, j) => <ActionChip key={j} action={a} />)}
            {m.proposals?.map((p) => (
              <Proposal key={p.id} proposal={p} onResolved={(ok) => ok && onChanged?.()} />
            ))}
          </div>
        ))}
        {busy && <div className="la-muted">Thinking…</div>}
        {error && <div className="la-error">{error}</div>}
      </div>

      <div className="la-input">
        <textarea rows={2} value={input} placeholder="Ask about or change loadouts…"
                  onChange={(e) => setInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); }
                  }} />
        <Btn variant="cyan" onClick={send} disabled={busy || !input.trim()}>Send</Btn>
      </div>
    </div>
  );
}
