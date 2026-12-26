import { createContext, useContext } from 'react';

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

export function useDialogs() {
  return useContext(DialogContext) || FALLBACK;
}
