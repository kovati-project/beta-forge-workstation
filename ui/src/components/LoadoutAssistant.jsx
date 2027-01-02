import { useEffect, useRef, useState } from 'react';
import { flushSync } from 'react-dom';
import { Btn } from './Btn';
import { AssistantSettings } from './AssistantSettings';
import { LiveStatus } from './LiveStatus';
import { NoAnswerYet } from './NoAnswerYet';
import { RefreshButton } from './RefreshButton';
import { HOSTED_NOTICE, PROVIDER_LABELS } from '../utils/assistantProviders';
import { asSentence, busyText, errorNotice, noAnswer, noticeKind } from '../utils/apiErrors';
import { useDialogs } from '../hooks/useDialogs';
import {
  activateAssistantConfig,
  assistantChat,
  confirmAssistantAction,
  dismissAssistantAction,
  getAssistantConfig,
  MAX_MESSAGE_CHARS,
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
  const outcomeRef = useRef(null);
  const { notifyIfGone } = useDialogs();

  // The answer takes the buttons with it. Had the pressed one still the focus,
  // the line that replaces them gets it: otherwise it falls to the top of the page.
  const finish = (next, button) => {
    const hadFocus = document.activeElement === button;
    flushSync(() => setState(next));
    if (hadFocus) outcomeRef.current?.focus();
  };

  const confirm = async ({ currentTarget }) => {
    if (workingRef.current) return;
    workingRef.current = true;
    setState({ phase: 'working', message: null });
    try {
      const r = await confirmAssistantAction(proposal.id);
      finish({ phase: 'done', message: r.message }, currentTarget);
      onResolved(true);
    } catch (e) {
      const busy = busyText(e);
      // No answer: the switch or stop may have started. Not said to have failed,
      // and what the page shows of the loadouts is read again.
      const unknown = noAnswer(e);
      const said = unknown ? errorNotice(`running "${proposal.summary}"`, e) : e.message;
      setState({ phase: 'failed', message: said, busy });
      // The chat goes with the page: say it where the user is now.
      notifyIfGone(unknown ? said : `Assistant action failed (${proposal.summary}): ${busy || e.message}`,
        { kind: busy ? 'warning' : noticeKind(e) });
      if (unknown) onResolved(true);
    } finally {
      workingRef.current = false;
    }
  };

  const dismiss = async ({ currentTarget }) => {
    finish({ phase: 'dismissed', message: null }, currentTarget);
    try { await dismissAssistantAction(proposal.id); } catch { /* it expires on its own */ }
  };

  const working = state.phase === 'working';
  return (
    <div className={`la-proposal ${state.phase}`}>
      <div className="la-proposal-text">{proposal.summary}</div>
      {(state.phase === 'pending' || working || state.phase === 'failed') && (
        <div className="la-row">
          <Btn variant="cyan" size="sm" onClick={confirm} busy={working}>Confirm</Btn>
          <Btn variant="gray" size="sm" onClick={dismiss} disabled={working}>Dismiss</Btn>
        </div>
      )}
      {working && <div className="la-muted">Working…</div>}
      {/* given up on after 60 s (utils/saveLimit.js) */}
      <NoAnswerYet waiting={working} />
      {state.phase === 'done' && <div ref={outcomeRef} tabIndex={-1} className="la-action ok">✓ {state.message}</div>}
      {state.phase === 'dismissed' && <div ref={outcomeRef} tabIndex={-1} className="la-muted">Dismissed</div>}
      <LiveStatus className="la-action-warn">{state.busy}</LiveStatus>
      {state.phase === 'failed' && !state.busy && (
        <div role="alert" className="la-action-error">{state.message}</div>
      )}
    </div>
  );
}

export function LoadoutAssistant({ onChanged }) {
  const [config, setConfig] = useState(null);
  const [configError, setConfigError] = useState(null);  // why it could not be read
  const [retrying, setRetrying] = useState(false);
  const headerRef = useRef(null);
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
    getAssistantConfig().then(setConfig).catch((e) => setConfigError(e.message));
  }, []);

  const retryConfig = async ({ currentTarget }) => {
    setRetrying(true);
    setConfigError(null);  // so that the same failure is announced again
    try {
      const state = await getAssistantConfig();
      // Retry goes now. Had it still the focus, Configs, which now works, gets it.
      const hadFocus = document.activeElement === currentTarget;
      flushSync(() => { setConfig(state); setRetrying(false); });
      if (hadFocus) headerRef.current?.querySelector('[data-configs]')?.focus();
    } catch (e) {
      setConfigError(e.message);
      setRetrying(false);
    }
  };

  // Characters as the server counts them (not UTF-16 units).
  const length = [...input.trim()].length;
  const tooLong = length > MAX_MESSAGE_CHARS;

  useEffect(() => {
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [messages, busy]);

  const activate = async (name) => {
    setError(null);
    try {
      setConfig(await activateAssistantConfig(name));
    } catch (e) {
      const said = errorNotice(`switching the assistant to config "${name}"`, e);
      setError(noAnswer(e) ? said : e.message);
      notifyIfGone(said, { kind: noticeKind(e) });
      // It may have been switched: the picker shows what the server has.
      if (noAnswer(e)) getAssistantConfig().then(setConfig, () => {});
    }
  };

  const send = async () => {
    const text = input.trim();
    if (!text || tooLong || busyRef.current) return;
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
      // The server names what was already done with its reason. No answer at all
      // (a lost connection, a gateway's own 502) says nothing about it.
      const unknown = noAnswer(e);
      setError(unknown
        ? `No answer came (${e.message}). The assistant may already have changed a loadout: check the loadouts before you ask again.`
        : e.message);
      // it may have used its tools before the answer failed
      onChanged?.();
      notifyIfGone(unknown
        ? `The loadout assistant: no answer came (${e.message}). It may already have changed a loadout.`
        : `The loadout assistant did not answer: ${asSentence(e.message)} It may already have changed a loadout.`,
      { kind: noticeKind(e) });
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  };

  return (
    <div className="loadout-assistant">
      <div className="la-header" ref={headerRef}>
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
          <Btn data-configs variant="gray" size="sm" disabled={!config} onClick={() => setShowSettings((s) => !s)}>
            {showSettings ? 'Close' : 'Configs'}
          </Btn>
        </div>
      </div>

      {!config && (retrying || configError !== null) && (
        <div className="la-load-failed">
          {configError !== null && (
            <div role="alert" className="la-error">Could not read the assistant configuration: {configError}</div>
          )}
          <RefreshButton retry what="assistant configuration" refreshing={retrying} onClick={retryConfig} />
        </div>
      )}

      {config?.hosted && !showSettings && <div className="la-muted la-hosted-note">{HOSTED_NOTICE}</div>}
      {/* A chat goes without it, which fails where the server wants a key. AWS credentials use none. */}
      {config?.api_key_unusable && config.auth !== 'aws' && !showSettings && (
        <div className="la-muted la-action-warn">The stored API key cannot be used. Open Configs to replace or remove it.</div>
      )}
      {config?.problems?.length > 0 && !showSettings && (
        <div className="la-muted la-action-warn">The active config has a saved setting that is not valid, so it is not used. Open Configs to fix it.</div>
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
        {/* no limit here: a model can take minutes, and the server gives up on it (api/assistant.py) */}
        <NoAnswerYet waiting={busy} />
        {error && <div role="alert" className="la-error">{error}</div>}
      </div>

      {length > MAX_MESSAGE_CHARS - 1000 && (
        <div id="la-length" className={`la-muted${tooLong ? ' la-action-warn' : ''}`}>
          {length} / {MAX_MESSAGE_CHARS} characters
        </div>
      )}
      <LiveStatus className="la-muted la-action-warn">
        {tooLong ? `The message is too long to send: shorten it to ${MAX_MESSAGE_CHARS} characters.` : null}
      </LiveStatus>

      <div className="la-input">
        <textarea ref={inputRef} rows={2} value={input} placeholder="Ask about or change loadouts…"
                  aria-label="Message to the loadout assistant"
                  aria-invalid={tooLong || undefined}
                  aria-describedby={length > MAX_MESSAGE_CHARS - 1000 ? 'la-length' : undefined}
                  onChange={(e) => setInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); }
                  }} />
        {/* Send empties the field, which disables this button: focus goes to the field. */}
        <Btn variant="cyan" disabled={busy || !input.trim() || tooLong}
             onClick={(e) => { if (document.activeElement === e.currentTarget) inputRef.current.focus(); send(); }}>
          Send
        </Btn>
      </div>
    </div>
  );
}
