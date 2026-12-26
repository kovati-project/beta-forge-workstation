import { useCallback, useContext, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useLocation } from 'react-router-dom';
import { DialogContext, INFO_MS } from '../hooks/useDialogs';
import { Modal } from './Modal';
import { Btn } from './Btn';
import './Modal.css';

// App-wide confirm dialog and notices (#286), in place of window.confirm and
// window.alert: those block the page, cannot be styled, and a screen reader
// user gets no context. Usage:
//
//   const { confirm, notify } = useDialogs();   // hooks/useDialogs.js
//   if (!(await confirm({ title: 'Delete user "ana"?', message: 'This cannot be undone.',
//                         confirmLabel: 'Delete', danger: true }))) return;
//   notify(`Delete failed: ${err.message}`, { kind: 'error' });
//
// A question does not outlive the place that asked: it is answered "no" when the
// component that asked goes away (hooks/useDialogs.js) and when the path changes
// (CloseQuestionOnLeave below), so Back cannot leave it over another page.
//
// `typeToConfirm: 'some words'` adds a text field for the actions that need more
// than a click: the confirm button and Enter do nothing until exactly that is typed.
//
// Error notices go to an assertive live region and stay until dismissed; warnings
// (amber) and info notices each go to a polite one. Warnings stay too, and a
// repeated one replaces its earlier copy; info notices fade after INFO_MS.

let nextId = 1;

export function DialogProvider({ children }) {
  const [pending, setPending] = useState(null);
  const [notices, setNotices] = useState([]);
  const timers = useRef(new Map());
  const typeId = useId();
  const hintId = useId();
  const messageId = useId();

  const dismiss = useCallback((id) => {
    clearTimeout(timers.current.get(id));
    timers.current.delete(id);
    setNotices((cur) => cur.filter((n) => n.id !== id));
  }, []);

  useEffect(() => {
    const map = timers.current;
    return () => { map.forEach((t) => clearTimeout(t)); map.clear(); };
  }, []);

  const notify = useCallback((message, { kind = 'info' } = {}) => {
    const id = nextId++;
    const notice = { id, message: String(message), kind };
    // The same warning again (a busy control clicked repeatedly) must not stack.
    // It is replaced, not dropped, so that it is announced again.
    const repeats = (n) => kind === 'warning' && n.kind === kind && n.message === notice.message;
    setNotices((cur) => [...cur.filter((n) => !repeats(n)), notice]);
    if (kind === 'info') timers.current.set(id, setTimeout(() => dismiss(id), INFO_MS));
    return id;
  }, [dismiss]);

  const confirm = useCallback((opts = {}, owner = null) => new Promise((resolve) => {
    setPending((prev) => {
      prev?.resolve(false);  // a second question replaces the first: that one is a "no"
      return { ...opts, resolve, owner };
    });
  }), []);

  // Answer "no" for the user: the open question, or only the one `owner` asked.
  const withdraw = useCallback((owner) => {
    setPending((cur) => {
      if (!cur || (owner && cur.owner !== owner)) return cur;
      cur.resolve(false);
      return null;
    });
  }, []);

  const phrase = pending?.typeToConfirm;
  const typed = pending?.typed || '';
  const matches = !phrase || typed === phrase;
  // Not while the words are still being typed: only once they go wrong, or on Enter.
  const wrong = !matches && (!phrase.startsWith(typed) || Boolean(pending.tried));
  // Kept in the question itself, so the next one starts empty.
  const update = (change) => setPending((cur) => cur && { ...cur, ...change });

  const answer = (value) => {
    if (value && !matches) {
      update({ tried: true });  // Enter on a wrong or unfinished text
      return;
    }
    pending?.resolve(value);
    setPending(null);
  };

  const api = useMemo(() => ({ confirm, notify, withdraw }), [confirm, notify, withdraw]);
  const errors = notices.filter((n) => n.kind === 'error');
  const warnings = notices.filter((n) => n.kind === 'warning');
  const infos = notices.filter((n) => n.kind !== 'error' && n.kind !== 'warning');

  const renderNotice = (n) => (
    <div key={n.id} className={`notice notice-${n.kind}`}>
      <span className="notice-text">{n.message}</span>
      <button type="button" className="notice-dismiss" aria-label="Dismiss notice" onClick={() => dismiss(n.id)}>
        ×
      </button>
    </div>
  );

  return (
    <DialogContext.Provider value={api}>
      {children}
      {pending && (
        <Modal title={pending.title || 'Are you sure?'} onClose={() => answer(false)} className="confirm-dialog" describedBy={pending.message ? messageId : undefined}>
          {pending.message && <p id={messageId} className="confirm-message">{pending.message}</p>}
          {phrase && (
            <div className="confirm-type">
              <label htmlFor={typeId}>Type &quot;{phrase}&quot; to confirm</label>
              <input
                id={typeId}
                type="text"
                autoComplete="off"
                autoCapitalize="off"
                spellCheck={false}
                value={typed}
                aria-describedby={hintId}
                aria-invalid={wrong}
                onChange={(e) => update({ typed: e.target.value, tried: false })}
                onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); answer(true); } }}
              />
              <p id={hintId} className="confirm-hint" role="status">
                {wrong && `Does not match yet: type "${phrase}" exactly.`}
              </p>
            </div>
          )}
          <div className="confirm-actions">
            <Btn variant="gray" onClick={() => answer(false)}>{pending.cancelLabel || 'Cancel'}</Btn>
            <Btn variant={pending.danger ? 'red' : 'cyan'} onClick={() => answer(true)} disabled={!matches}>
              {pending.confirmLabel || 'Confirm'}
            </Btn>
          </div>
        </Modal>
      )}
      <div className="notice-stack">
        {/* Live regions exist before any notice so the first one is announced too.
            No role on the regions: an empty role="alert" would be a landmark of nothing. */}
        <div className="notice-region" aria-live="assertive" data-kind="error">{errors.map(renderNotice)}</div>
        <div className="notice-region" aria-live="polite" data-kind="warning">{warnings.map(renderNotice)}</div>
        <div className="notice-region" aria-live="polite" data-kind="info">{infos.map(renderNotice)}</div>
      </div>
    </DialogContext.Provider>
  );
}

// Put inside the router. A page change closes the open question also when the
// component that asked stays (the Admin tabs are one component).
export function CloseQuestionOnLeave() {
  const { pathname } = useLocation();
  const withdraw = useContext(DialogContext)?.withdraw;
  const at = useRef(pathname);
  useLayoutEffect(() => {
    if (at.current === pathname) return;
    at.current = pathname;
    withdraw?.();
  }, [pathname, withdraw]);
  return null;
}
