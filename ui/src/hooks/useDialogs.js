import { createContext, useCallback, useContext, useLayoutEffect, useMemo, useRef } from 'react';

// The confirm dialog and notices (#286); DialogProvider (components/Dialogs.jsx)
// supplies them. See there for usage.

export const INFO_MS = 6000;

export const DialogContext = createContext(null);

// Without a provider (a component rendered on its own) fall back to the browser's
// own dialogs, so nothing silently skips its confirmation.
const FALLBACK = {
  confirm: ({ title, message, typeToConfirm } = {}) => {
    const text = [title, message].filter(Boolean).join('\n\n');
    if (!typeToConfirm) return Promise.resolve(window.confirm(text));
    const typed = window.prompt(`${text}\n\nType "${typeToConfirm}" to confirm:`);
    return Promise.resolve(typed === typeToConfirm);
  },
  notify: (message) => window.alert(message),
};

// What a component gets. Its question is its own: it is answered "no" and closed
// when the component goes away (the user left the page or tab that asked), and one
// that is already gone when it comes to ask gets "no" without a dialog.
//
// `withdraw()` answers "no" to its open question and closes it: for one that no
// longer applies, like a cancel of something that has ended meanwhile.
//
// `notifyIfGone(message, options)` is for the failure of an action that was
// running when the user left: the component's own message has nowhere to show,
// so it becomes an app-wide notice. It does nothing while the component is there.
export function useDialogs() {
  const dialogs = useContext(DialogContext) || FALLBACK;
  const gone = useRef(false);

  // A layout effect: it also counts a page as gone while it is hidden behind
  // "Loading…" for the next one.
  useLayoutEffect(() => {
    gone.current = false;
    return () => {
      gone.current = true;
      // Not at once: StrictMode runs this and the effect again straight away,
      // and that must not answer a question just asked.
      queueMicrotask(() => { if (gone.current) dialogs.withdraw?.(gone); });
    };
  }, [dialogs]);

  const confirm = useCallback(
    (options) => (gone.current ? Promise.resolve(false) : dialogs.confirm(options, gone)),
    [dialogs],
  );
  const notifyIfGone = useCallback(
    (message, options) => { if (gone.current) dialogs.notify(message, options); },
    [dialogs],
  );
  const withdraw = useCallback(() => dialogs.withdraw?.(gone), [dialogs]);

  return useMemo(() => ({ confirm, notify: dialogs.notify, notifyIfGone, withdraw }),
    [confirm, dialogs, notifyIfGone, withdraw]);
}
