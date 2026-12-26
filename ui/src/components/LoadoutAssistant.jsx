import { useEffect, useRef, useState } from 'react';
import { Btn } from './Btn';
import { AssistantSettings } from './AssistantSettings';
import { LiveStatus } from './LiveStatus';
import { HOSTED_NOTICE, PROVIDER_LABELS } from '../utils/assistantProviders';
import { asSentence, busyText, errorNotice } from '../utils/apiErrors';
import { useDialogs } from '../hooks/useDialogs';
import {
  activateAssistantConfig,
  assistantChat,
  confirmAssistantAction,
  dismissAssistantAction,
  getAssistantConfig,
} from '../utils/loadoutAPI';
import './LoadoutAssistant.css';

const ACTION_LABELS = {
  create_loadout: 'Created',
  update_loadout: 'Updated',
  activate_loadout: 'Proposed: activate',
  stop_loadouts: 'Proposed: stop all',
};

// The notice for an answer that arrives after the page was left: the reply and
// its Confirm buttons are gone, so it says what was changed and what was not.
function lateAnswer({ actions = [], proposals = [] }) {
  const names = (tool) => [...new Set(actions.filter((a) => a.ok && a.tool === tool).map((a) => a.args?.name))];
  const created = names('create_loadout');
  const updated = names('update_loadout').filter((n) => !created.includes(n));
  const list = (verb, of) => of.length > 0
    && `It ${verb} loadout${of.length > 1 ? 's' : ''} ${of.map((n) => `"${n}"`).join(', ')}.`;
  const dropped = [...new Set(proposals.map((p) => (p.action === 'stop' ? 'stopping every service' : `switching to loadout "${p.name}"`)))];
  const facts = [
    list('created', created),
    list('updated', updated),
    actions.some((a) => !a.ok) && 'Something it tried to do failed.',
    dropped.length > 0
      && `Not done without your confirmation: ${dropped.join(', ')}. Ask the assistant again if you still want it.`,
  ].filter(Boolean);
  return {
    message: ['The loadout assistant answered after you left the page, and its answer was not kept.', ...facts].join(' '),
    kind: facts.length ? 'warning' : 'info',
  };
}

function ActionChip({ action }) {
  const target = action.args?.name ? ` ${action.args.name}` : '';
  const label = `${ACTION_LABELS[action.tool] || action.tool}${target}`;
  return (
    <div className={`la-action ${action.ok ? 'ok' : 'fail'}`}>
      {action.ok ? '✓' : '✗'} {label}
      {!action.ok && action.result?.error && (
        <div role="alert" className="la-action-error">{action.result.error}</div>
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
  const workingRef = useRef(false);  // two clicks in one tick both see 'pending'
  const { notifyIfGone } = useDialogs();

  const confirm = async () => {
    if (workingRef.current) return;
    workingRef.current = true;
    setState({ phase: 'working', message: null });
    try {
      const r = await confirmAssistantAction(proposal.id);
      setState({ phase: 'done', message: r.message });
      onResolved(true);
    } catch (e) {
      const busy = busyText(e);
      setState({ phase: 'failed', message: e.message, busy });
      // The chat goes with the page: say it where the user is now.
      notifyIfGone(`Assistant action failed (${proposal.summary}): ${busy || e.message}`, { kind: busy ? 'warning' : 'error' });
    } finally {
      workingRef.current = false;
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
      <LiveStatus className="la-action-warn">{state.busy}</LiveStatus>
      {state.phase === 'failed' && !state.busy && (
        <div role="alert" className="la-action-error">{state.message}</div>
      )}
    </div>
  );
}

export function LoadoutAssistant({ onChanged }) {
  const [config, setConfig] = useState(null);
  const [showSettings, setShowSettings] = useState(false);
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState('');
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);  // Enter + click in one tick both see busy === false
  const [error, setError] = useState(null);
  const logRef = useRef(null);
  const inputRef = useRef(null);
  const { notifyIfGone } = useDialogs();

  useEffect(() => {
    getAssistantConfig().then(setConfig).catch((e) => setError(e.message));
  }, []);

  useEffect(() => {
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [messages, busy]);

  const activate = async (name) => {
    setError(null);
    try {
      setConfig(await activateAssistantConfig(name));
    } catch (e) {
      setError(e.message);
      notifyIfGone(errorNotice(`switching the assistant to config "${name}"`, e), { kind: 'error' });
    }
  };

  const send = async () => {
    const text = input.trim();
    if (!text || busyRef.current) return;
    busyRef.current = true;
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
      const late = lateAnswer(r);
      notifyIfGone(late.message, { kind: late.kind });
    } catch (e) {
      setError(e.message);
      // it may have used its tools before the answer failed
      notifyIfGone(`The loadout assistant did not answer: ${asSentence(e.message)} It may already have changed a loadout.`,
        { kind: 'error' });
    } finally {
      busyRef.current = false;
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
              {PROVIDER_LABELS[config.provider]?.split(' (')[0] ?? config.provider}
              {' · '}{config.model || 'auto model'} @ {config.endpoint}
              {' · '}
              <span className={config.can_switch ? 'la-ok' : 'la-warn'}
                    title={config.switch_refusal || config.self?.reason}>
                {config.can_switch ? 'can propose switches (you confirm)' : `edit-only (runs on ${config.self?.service})`}
              </span>
            </div>
          )}
        </div>
        <div className="la-row la-header-actions">
          {config && config.configs.length > 1 && (
            <select aria-label="Active config" className="la-picker" value={config.name}
                    onChange={(e) => activate(e.target.value)}>
              {config.configs.map((c) => <option key={c.name} value={c.name}>{c.name}</option>)}
            </select>
          )}
          {/* The settings are built from the config: without it there is nothing to open. */}
          <Btn variant="gray" size="sm" disabled={!config} onClick={() => setShowSettings((s) => !s)}>
            {showSettings ? 'Close' : 'Configs'}
          </Btn>
        </div>
      </div>

      {config?.hosted && !showSettings && <div className="la-muted la-hosted-note">{HOSTED_NOTICE}</div>}
      {/* A chat goes without it, which fails where the server wants a key. AWS credentials use none. */}
      {config?.api_key_unusable && config.auth !== 'aws' && !showSettings && (
        <div className="la-muted la-action-warn">The stored API key cannot be used. Open Configs to replace or remove it.</div>
      )}

      {showSettings && config && <AssistantSettings config={config} onState={setConfig} />}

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
        {error && <div role="alert" className="la-error">{error}</div>}
      </div>

      <div className="la-input">
        <textarea ref={inputRef} rows={2} value={input} placeholder="Ask about or change loadouts…"
                  aria-label="Message to the loadout assistant"
                  onChange={(e) => setInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); }
                  }} />
        {/* Send empties the field, which disables this button: focus goes to the field. */}
        <Btn variant="cyan" disabled={busy || !input.trim()}
             onClick={(e) => { if (document.activeElement === e.currentTarget) inputRef.current.focus(); send(); }}>
          Send
        </Btn>
      </div>
    </div>
  );
}
