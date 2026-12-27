// The three forms of the Admin page send their data with fetch. Without
// preventDefault() the browser would submit them as well and reload the page: the
// answer, and a new API key that is shown only once, would be gone. Then what
// happens between sending a form and its answer.
import { act, fireEvent, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { buttonState, renderPage, settle } from './helpers.jsx';
import { answer, notices } from './dialogHelpers.jsx';
import { error } from '../../tools/mock-api/index.js';

const USER = {
  pk: 7, username: 'alice', email: 'alice@example.org', name: 'Alice', type: 'internal',
  is_active: true, is_superuser: false, last_login: null, group_names: [],
};
const users = { 'GET /api/admin/users': () => ({ users: [USER], count: 1 }) };

// Submits the form and says whether the browser would go on to submit it itself.
async function browserSubmits(form) {
  let goesOn;
  await act(async () => { goesOn = fireEvent.submit(form); });
  return goesOn;
}
const type = (field, value) => fireEvent.change(field, { target: { value } });

it('Create User stays on the page, when refused and when sent', async () => {
  const created = [];
  const { container, api } = await renderPage('/admin/users', {
    overrides: { ...users, 'POST /api/admin/users': (r) => { created.push(r.body); return { ...USER, pk: 8, username: 'bob' }; } },
  });
  fireEvent.click(within(container).getByRole('button', { name: '+ Create User' }));
  const form = container.querySelector('form.create-form');
  expect(await browserSubmits(form)).toBe(false);
  expect(within(form).getByRole('alert').textContent).toBe('All fields are required');
  expect(created).toHaveLength(0);

  type(within(form).getByLabelText('Username'), 'bob');
  type(within(form).getByLabelText('Email'), 'bob@example.org');
  type(within(form).getByLabelText('Password'), 'not-a-real-one');
  expect(await browserSubmits(form)).toBe(false);
  await settle(api);
  expect(created).toHaveLength(1);
  expect(container.querySelector('.user-list').textContent).toMatch(/bob/);
});

it('Edit user stays on the page', async () => {
  const saved = [];
  const { container, api } = await renderPage('/admin/users', {
    overrides: { ...users, 'PATCH /api/admin/users/7': () => { saved.push('7'); return { ...USER, email: 'new@example.org' }; } },
  });
  fireEvent.click(within(container).getByRole('button', { name: /^Edit user/ }));
  const form = container.querySelector('form.edit-user-form');
  type(within(form).getByLabelText('Email'), 'new@example.org');
  expect(await browserSubmits(form)).toBe(false);
  await settle(api);
  expect(saved).toEqual(['7']);
  expect(container.querySelector('form.edit-user-form')).toBeNull();
  expect(container.querySelector('.user-list').textContent).toMatch(/new@example\.org/);
});

it('Generate key stays on the page, and the new key with it', async () => {
  const { container, api } = await renderPage('/admin/keys');
  const form = container.querySelector('form.create-form');
  expect(await browserSubmits(form)).toBe(false);
  expect(form.querySelector('.form-error').textContent).toBe('Key name is required');

  type(within(form).getByLabelText('Key name'), 'ci-runner');
  expect(await browserSubmits(form)).toBe(false);
  await settle(api);
  expect(form.querySelector('.key-value').textContent).not.toBe('');
});

const BO = { ...USER, pk: 8, username: 'bo', email: 'bo@example.org', name: 'Bo' };
const both = { 'GET /api/admin/users': () => ({ users: [USER, BO], count: 2 }) };

// A request the test answers when it chooses; one answer per request, in order.
function held() {
  const waiting = [];
  return {
    handler: () => new Promise((resolve) => { waiting.push(resolve); }),
    async answer(api, body, stillHeld = 0) {
      await act(async () => { waiting.shift()(body); });
      await settle(api, { held: stillHeld });
    },
  };
}

async function open(tab, overrides) {
  const { container, api } = await renderPage(`/admin/${tab}`, { overrides });
  const view = within(container);
  const press = async (name, stillHeld = 0, scope = view) => {
    await act(async () => { fireEvent.click(scope.getByRole('button', { name })); });
    await settle(api, { held: stillHeld });
  };
  const row = (name) => within([...container.querySelectorAll('.user-list .table-row')]
    .find((r) => r.querySelector('.col-username').textContent.startsWith(name)));
  const editForm = () => container.querySelector('.edit-user-form');
  const createForm = () => container.querySelector('.create-form:not(.edit-user-form)');
  const field = (label) => view.getByLabelText(label);
  const fillUser = () => {
    type(field('Username'), 'cy');
    type(field('Email'), 'cy@example.org');
    type(field('Password'), 'not-a-real-one');
  };
  const typed = () => ['Username', 'Email', 'Password'].map((l) => field(l).value);
  const listed = () => [...container.querySelectorAll('.user-list .col-email')].slice(1).map((c) => c.textContent);
  return { container, api, view, press, row, editForm, createForm, field, fillUser, typed, listed };
}

describe('Admin > Users: a save answered after its form was left', () => {
  // Sends alice's form, then opens bo's while the request runs.
  async function aliceThenBo() {
    const save = held();
    const page = await open('users', { ...both, 'PATCH /api/admin/users/7': save.handler });
    await page.press(/^Edit user/, 0, page.row('alice'));
    type(page.field('Email'), 'new@example.org');
    await page.press('Save', 1);
    await page.press(/^Edit user/, 1, page.row('bo'));
    type(page.field('Email'), 'half@example.org');
    return { ...page, save };
  }

  it('a refusal is a notice naming the user, not an error in the other form', async () => {
    const { api, save, editForm, field } = await aliceThenBo();
    expect(buttonState(within(editForm()).getByRole('button', { name: 'Save' }))).toBe('ready');
    await save.answer(api, error(400, 'email is taken'));
    expect(within(editForm()).queryByRole('alert')).toBeNull();
    expect(field('Email').value).toBe('half@example.org');
    expect(notices()).toEqual(['Could not save user alice: email is taken']);
  });

  it('a success updates the list and leaves the other form open', async () => {
    const { api, save, editForm, field, listed } = await aliceThenBo();
    await save.answer(api, { ...USER, email: 'new@example.org' });
    expect(listed()).toEqual(['new@example.org', 'bo@example.org']);
    expect(editForm().querySelector('h3').textContent).toBe('Edit bo');
    expect(field('Email').value).toBe('half@example.org');
    expect(notices()).toEqual([]);
  });

  it('the second form stays busy with its own save when the first one is answered', async () => {
    const first = held();
    const second = held();
    const { api, press, row, editForm, field } = await open('users', {
      ...both, 'PATCH /api/admin/users/7': first.handler, 'PATCH /api/admin/users/8': second.handler,
    });
    await press(/^Edit user/, 0, row('alice'));
    type(field('Email'), 'new@example.org');
    await press('Save', 1);
    await press(/^Edit user/, 1, row('bo'));
    type(field('Email'), 'new@example.org');
    await press('Save', 2);
    await first.answer(api, USER, 1);
    expect(buttonState(within(editForm()).getByRole('button', { name: 'Saving…' }))).toBe('busy');
    await second.answer(api, BO);
    expect(editForm()).toBeNull();
  });

  it('each user is blocked until their own save is answered', async () => {
    const first = held();
    const second = held();
    const { api, press, row, editForm, field } = await open('users', {
      ...both, 'PATCH /api/admin/users/7': first.handler, 'PATCH /api/admin/users/8': second.handler,
    });
    const opens = async (name, stillHeld) => {
      await press(/^Edit user/, stillHeld, row(name));
      return editForm()?.querySelector('h3').textContent === `Edit ${name}`;
    };
    await press(/^Edit user/, 0, row('alice'));
    type(field('Email'), 'new@example.org');
    await press('Save', 1);
    await press(/^Edit user/, 1, row('bo'));
    type(field('Email'), 'new-bo@example.org');
    await press('Save', 2);
    expect(await opens('alice', 2)).toBe(false);
    await second.answer(api, BO, 1);
    expect(await opens('alice', 1)).toBe(false);
    expect(notices()).toEqual(['alice is still being saved. Try again in a moment.']); // once, not twice
    expect(await opens('bo', 1)).toBe(true);
    await first.answer(api, USER);
    expect(await opens('alice', 0)).toBe(true);
  });

  it('a refusal after Cancel is a notice', async () => {
    const save = held();
    const { api, press, row, editForm, field } = await open('users', { ...both, 'PATCH /api/admin/users/7': save.handler });
    await press(/^Edit user/, 0, row('alice'));
    type(field('Email'), 'new@example.org');
    await press('Save', 1);
    await press(/^Cancel editing/, 1, row('alice'));
    await save.answer(api, error(400, 'email is taken'));
    expect(editForm()).toBeNull();
    expect(notices()).toEqual(['Could not save user alice: email is taken']);
  });

  it('the same user cannot be opened with the old values until the answer', async () => {
    const save = held();
    const { api, press, row, editForm, view } = await open('users', { ...both, 'PATCH /api/admin/users/7': save.handler });
    const active = () => view.getByRole('checkbox', { name: 'Active' });
    await press(/^Edit user/, 0, row('alice'));
    fireEvent.click(active());
    await press('Save', 1);
    await press(/^Edit user/, 1, row('bo'));
    await press(/^Edit user/, 1, row('alice'));
    expect(editForm().querySelector('h3').textContent).toBe('Edit bo');
    expect(notices()).toEqual(['alice is still being saved. Try again in a moment.']);
    await save.answer(api, { ...USER, is_active: false });
    await press(/^Edit user/, 0, row('alice'));
    expect(editForm().querySelector('h3').textContent).toBe('Edit alice');
    expect(active().checked).toBe(false);
  });

  it('the same user can be opened again after a refusal, without the error in another form', async () => {
    const save = held();
    const { api, press, row, editForm, field } = await open('users', { ...both, 'PATCH /api/admin/users/7': save.handler });
    await press(/^Edit user/, 0, row('alice'));
    type(field('Email'), 'new@example.org');
    await press('Save', 1);
    await save.answer(api, error(400, 'email is taken'));
    expect(within(editForm()).getByRole('alert').textContent).toBe('email is taken');
    await press(/^Edit user/, 0, row('bo'));
    expect(within(editForm()).queryByRole('alert')).toBeNull();
    await press(/^Edit user/, 0, row('alice'));
    expect(editForm().querySelector('h3').textContent).toBe('Edit alice');
  });

  it('a refusal after leaving the Admin page is still told', async () => {
    const save = held();
    const { api, press, row, field } = await open('users', { ...both, 'PATCH /api/admin/users/7': save.handler });
    await press(/^Edit user/, 0, row('alice'));
    type(field('Email'), 'new@example.org');
    await press('Save', 1);
    await act(async () => { window.location.hash = '#/help'; });
    await settle(api, { held: 1 });
    await save.answer(api, error(400, 'email is taken'));
    expect(notices()).toEqual(['Could not save user alice: email is taken']);
  });
});

describe('Admin > Users: Create User and Cancel', () => {
  const cy = { ...USER, pk: 9, username: 'cy', email: 'cy@example.org' };
  async function sendThenCancel() {
    const create = held();
    const page = await open('users', { ...users, 'POST /api/admin/users': create.handler });
    await page.press('+ Create User');
    page.fillUser();
    await page.press('Create User', 1);
    await page.press('Cancel', 1);
    return { ...page, create };
  }

  it('Cancel forgets what was typed, the password included, and the error', async () => {
    const { press, createForm, field, typed } = await open('users', users);
    await press('+ Create User');
    type(field('Password'), 'not-a-real-one');
    await press('Create User');
    type(field('Username'), 'cy');
    await press('Cancel');
    await press('+ Create User');
    expect(typed()).toEqual(['', '', '']);
    expect(within(createForm()).queryByRole('alert')).toBeNull();
  });

  it('a refusal after Cancel is a notice, and the next form is clean', async () => {
    const { api, create, press, createForm } = await sendThenCancel();
    await create.answer(api, error(400, 'username is taken'));
    expect(notices()).toEqual(['Could not create user cy: username is taken']);
    await press('+ Create User');
    expect(within(createForm()).queryByRole('alert')).toBeNull();
  });

  it('a success after Cancel puts the user in the list', async () => {
    const { api, create, createForm, listed } = await sendThenCancel();
    await create.answer(api, cy);
    expect(listed()).toEqual(['alice@example.org', 'cy@example.org']);
    expect(createForm()).toBeNull();
    expect(notices()).toEqual(['User cy was created.']);
  });

  it('the second form stays busy with its own request when the first one is answered', async () => {
    const { api, create, press, createForm, fillUser } = await sendThenCancel();
    await press('+ Create User', 1);
    fillUser();
    await press('Create User', 2, within(createForm()));
    await create.answer(api, error(400, 'username is taken'), 1);
    expect(buttonState(within(createForm()).getByRole('button', { name: 'Creating…' }))).toBe('busy');
    await create.answer(api, cy);
    expect(createForm()).toBeNull();
  });

  it.each([
    ['refusal', error(400, 'username is taken')],
    ['success', cy],
  ])('a late %s leaves a form opened since as it is', async (_, late) => {
    const { api, create, press, createForm, field, typed } = await sendThenCancel();
    await press('+ Create User', 1);
    type(field('Username'), 'dee');
    expect(buttonState(within(createForm()).getByRole('button', { name: 'Create User' }))).toBe('ready');
    await create.answer(api, late);
    expect(typed()).toEqual(['dee', '', '']);
    expect(within(createForm()).queryByRole('alert')).toBeNull();
  });

  it('the password is a password field that is not filled from saved ones', async () => {
    const { press, field } = await open('users', users);
    await press('+ Create User');
    expect(field('Password').getAttribute('type')).toBe('password');
    expect(field('Password').getAttribute('autocomplete')).toBe('new-password');
  });

  it('the form is empty when opened again after a user was created', async () => {
    const { press, fillUser, typed } = await open('users', { ...users, 'POST /api/admin/users': () => cy });
    await press('+ Create User');
    fillUser();
    await press('Create User');
    await press('+ Create User');
    expect(typed()).toEqual(['', '', '']);
  });
});

describe('Admin forms: sending', () => {
  const forms = [
    ['Create User', 'users', 'POST /api/admin/users', 'Creating…', async (p) => {
      await p.press('+ Create User');
      p.fillUser();
      return { send: 'Create User', form: p.createForm };
    }],
    ['Edit user', 'users', 'PATCH /api/admin/users/7', 'Saving…', async (p) => {
      await p.press(/^Edit user/, 0, p.row('alice'));
      type(p.field('Email'), 'new@example.org');
      return { send: 'Save', form: p.editForm };
    }],
    ['Generate key', 'keys', 'POST /api/keys/generate', 'Generating…', async (p) => {
      type(p.field('Key name'), 'ci');
      return { send: 'Generate', form: p.createForm };
    }],
  ];

  it.each(forms)('%s: a double click sends one request', async (_, tab, request, busy, fill) => {
    const send = held();
    const page = await open(tab, { ...users, [request]: send.handler });
    const { send: name, form } = await fill(page);
    const button = within(form()).getByRole('button', { name });
    await act(async () => { fireEvent.click(button); });
    await act(async () => { fireEvent.click(button); });
    await settle(page.api, { held: 1 });
    expect(buttonState(within(form()).getByRole('button', { name: busy }))).toBe('busy');
    const [method, path] = request.split(' ');
    expect(page.api.callsTo(path, method)).toHaveLength(1);
  });

  it.each(forms)('%s: the last refusal is gone while the next attempt runs', async (_, tab, request, busy, fill) => {
    const send = held();
    const page = await open(tab, { ...users, [request]: send.handler });
    const { send: name, form } = await fill(page);
    const shown = () => form().querySelector('.form-error');
    await page.press(name, 1, within(form()));
    await send.answer(page.api, error(400, 'refused'));
    expect(shown().textContent).toBe('refused');
    await page.press(name, 1, within(form()));
    expect(shown()).toBeNull();
  });

  it('the last new key is gone while the next one is generated', async () => {
    const send = held();
    const { api, container, press, field } = await open('keys', { 'POST /api/keys/generate': send.handler });
    type(field('Key name'), 'one');
    await press('Generate', 1);
    await send.answer(api, { name: 'one', key: 'kov_not_a_real_key', created: '2026-11-29T11:00:00Z' });
    expect(container.querySelector('.key-value').textContent).toBe('kov_not_a_real_key');
    type(field('Key name'), 'two');
    await press('Generate', 1);
    expect(container.querySelector('.key-value')).toBeNull();
  });
});

describe('Admin > Users: a save that was stored in part', () => {
  // The API saves the fields before the groups; when the groups then fail it
  // answers 502 with detail.saved. The list is read back, so the form opened
  // again shows what Authentik has and its next save does not undo it.
  async function saveAnswered(answer) {
    let stored = USER;
    const reads = [];
    const page = await open('users', {
      'GET /api/admin/users': () => { reads.push(stored.email); return { users: [stored, BO], count: 2 }; },
      'PATCH /api/admin/users/7': (r) => { stored = { ...stored, email: r.body.email }; return answer; },
    });
    await page.press(/^Edit user/, 0, page.row('alice'));
    type(page.field('Email'), 'new@example.org');
    await page.press('Save');
    return { ...page, reads };
  }

  const PARTLY = 'Saved the email, but changing the groups failed: Authentik add_user failed for group g: 403; '
    + 'the groups were not changed; reload the users to see the saved values';

  it('shows the message and reads the users back', async () => {
    const { editForm, listed, reads } = await saveAnswered(error(502, PARTLY,
      { saved: ['email'], group_changes_made: 0, last_change_unknown: false, outcome_unknown: false }));
    expect(within(editForm()).getByRole('alert').textContent).toBe(PARTLY);
    expect(reads).toEqual(['alice@example.org', 'new@example.org']);
    expect(listed()).toEqual(['new@example.org', 'bo@example.org']);
  });

  it('a refusal that stored nothing does not read them back', async () => {
    const { editForm, reads } = await saveAnswered(error(400, 'email is taken'));
    expect(within(editForm()).getByRole('alert').textContent).toBe('email is taken');
    expect(reads).toEqual(['alice@example.org']);
  });
});

describe('Admin > Users: a change Authentik did not answer', () => {
  // detail.outcome_unknown: it may have been made, so it is not called a failure
  // and the list is read back.
  const SAID = 'Authentik did not answer; see the loadout-manager log. It is not known whether the change was made';
  const unknown = () => error(502, SAID, { outcome_unknown: true });

  // `stored` is what Authentik has after the change it did not answer.
  async function answered(request, answer, stored) {
    let listed = [USER, BO];
    const reads = [];
    const page = await open('users', {
      'GET /api/admin/users': () => { reads.push(1); return { users: listed, count: listed.length }; },
      [request]: () => { listed = stored; return answer(); },
    });
    return { ...page, reads };
  }
  const bannerText = (page) => page.container.querySelector('.error-banner')?.textContent ?? null;

  it('a save: an amber notice, not a form error, and the users read back', async () => {
    const page = await answered('PATCH /api/admin/users/7', unknown,
      [{ ...USER, email: 'new@example.org' }, BO]);
    await page.press(/^Edit user/, 0, page.row('alice'));
    type(page.field('Email'), 'new@example.org');
    await page.press('Save');
    expect(notices()).toEqual([`Not confirmed, saving user alice: ${SAID}`]);
    expect(document.querySelector('.notice-warning')).not.toBeNull();
    expect(within(page.editForm()).queryByRole('alert')).toBeNull();
    expect(page.reads).toHaveLength(2);
    expect(page.listed()).toEqual(['new@example.org', 'bo@example.org']);
  });

  it.each([
    ['delete', 'DELETE /api/admin/users/7', /^Delete user/, 'deleting user alice', 'Delete'],
    ['promote', 'POST /api/admin/users/7/promote', /^Promote/, 'promoting alice', 'Promote'],
  ])('%s: not called failed, and the users are read back', async (_name, request, button, doing, confirm) => {
    const page = await answered(request, unknown, [BO]);
    await page.press(button, 0, page.row('alice'));
    await answer(page.api, confirm);
    expect(notices()).toEqual([`Not confirmed, ${doing}: ${SAID}`]);
    expect(bannerText(page)).toBeNull();
    expect(page.reads).toHaveLength(2);
    expect(page.listed()).toEqual(['bo@example.org']);
  });

  it('a role change that could not be read back is not called a failure', async () => {
    const said = 'The groups were changed, but the user could not be read back';
    const page = await answered('POST /api/admin/users/7/promote',
      () => error(502, said, { saved: ['groups'], outcome_unknown: true }),
      [{ ...USER, is_superuser: true }, BO]);
    await page.press(/^Promote/, 0, page.row('alice'));
    await answer(page.api, 'Promote');
    expect(notices()).toEqual([`Not confirmed, promoting alice: ${said}`]);
    expect(bannerText(page)).toBeNull();
    expect(page.reads).toHaveLength(2);
  });
});
