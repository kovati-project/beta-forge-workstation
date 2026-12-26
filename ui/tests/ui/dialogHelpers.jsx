// Helpers for the in-page confirm dialog and notices (#286) that replaced
// window.confirm / window.alert.
import { act, fireEvent, within } from '@testing-library/react';
import { expect } from 'vitest';
import { settle } from './helpers.jsx';

const body = () => within(document.body);

// The open dialog (optionally by its accessible name), or null.
export const openDialog = (name) => body().queryByRole('dialog', name === undefined ? undefined : { name });

// Answer the open confirm dialog by clicking the button labelled `label`
// ("Cancel", "Delete", ...). Returns the dialog's title text.
export async function answer(api, label, name) {
  const dialog = openDialog(name);
  expect(dialog, 'a confirm dialog is open').toBeTruthy();
  const title = dialog.querySelector('.modal-title')?.textContent;
  const btn = within(dialog).getByRole('button', { name: label });
  await act(async () => { fireEvent.click(btn); });
  await settle(api);
  return title;
}

// Text of the notices currently shown (error and info).
export const notices = () => [...document.querySelectorAll('.notice-text')].map((n) => n.textContent);

// Answer the confirm dialog with its confirm button (the last one) when one is
// open; `yes: false` answers Cancel. Returns the dialog's title, or null when
// nothing asked.
export async function confirmIfAsked(api, { yes = true } = {}) {
  const dialog = openDialog();
  if (!dialog) return null;
  const title = dialog.querySelector('.modal-title')?.textContent ?? null;
  const buttons = within(dialog).getAllByRole('button');
  const btn = yes ? buttons[buttons.length - 1] : within(dialog).getByRole('button', { name: 'Cancel' });
  await act(async () => { fireEvent.click(btn); });
  await settle(api);
  return title;
}

// Type into the open dialog's "type ... to confirm" field.
export async function typeInDialog(text) {
  const field = within(openDialog()).getByRole('textbox');
  await act(async () => { fireEvent.change(field, { target: { value: text } }); });
  return field;
}
