import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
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
// Error notices go to an assertive live region and stay until dismissed; others go
// to a polite one. Warnings (amber) stay too; info notices fade after INFO_MS.

let nextId = 1;

export function DialogProvider({ children }) {
  const [pending, setPending] = useState(null);
  const [notices, setNotices] = useState([]);
  const timers = useRef(new Map());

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
    setNotices((cur) => [...cur, { id, message: String(message), kind }]);
    if (kind === 'info') timers.current.set(id, setTimeout(() => dismiss(id), INFO_MS));
    return id;
  }, [dismiss]);

  const confirm = useCallback((opts = {}) => new Promise((resolve) => {
    setPending((prev) => {
      prev?.resolve(false);  // a second question replaces the first: that one is a "no"
      return { ...opts, resolve };
    });
  }), []);

  const answer = (value) => {
    pending?.resolve(value);
    setPending(null);
  };

  const api = useMemo(() => ({ confirm, notify }), [confirm, notify]);
  const errors = notices.filter((n) => n.kind === 'error');
  const infos = notices.filter((n) => n.kind !== 'error');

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
        <Modal title={pending.title || 'Are you sure?'} onClose={() => answer(false)} className="confirm-dialog">
          {pending.message && <p className="confirm-message">{pending.message}</p>}
          <div className="confirm-actions">
            <Btn variant="gray" onClick={() => answer(false)}>{pending.cancelLabel || 'Cancel'}</Btn>
            <Btn variant={pending.danger ? 'red' : 'cyan'} onClick={() => answer(true)}>
              {pending.confirmLabel || 'Confirm'}
            </Btn>
          </div>
        </Modal>
      )}
      <div className="notice-stack">
        {/* Live regions exist before any notice so the first one is announced too.
            No role on the regions: an empty role="alert" would be a landmark of nothing. */}
        <div className="notice-region" aria-live="assertive" data-kind="error">{errors.map(renderNotice)}</div>
        <div className="notice-region" aria-live="polite" data-kind="info">{infos.map(renderNotice)}</div>
      </div>
    </DialogContext.Provider>
  );
}
