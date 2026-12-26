// POST /api/admin/users and PATCH /api/admin/users/{id} (api/admin.py).
// Like the mock's delete, promote and demote they change nothing that GET
// /api/admin/users answers; created and edited users are only kept (`store`) so
// that a later edit answers with what was saved before, as the page shows it.

import * as d from './data.js';
import { error, reply } from './refusals.js';

const saved = (s) => (s.savedUsers ??= new Map());   // pk -> user

// _resolve_groups: group names or pks; an unknown one is a 400.
function resolveGroups(refs) {
  const groups = d.adminGroups().groups;
  const found = refs.map((ref) => groups.find((g) => g.pk === ref || g.name === ref));
  const unknown = refs.filter((_, i) => !found[i]);
  if (unknown.length) return { refusal: error(400, `Unknown Authentik group(s): ${unknown.join(', ')}`) };
  return { groups: [...new Set(found)] };
}

// _with_group_names: group_names sorted; a superuser group makes an admin.
const inGroups = (groups) => ({
  group_names: groups.map((g) => g.name).sort(),
  is_superuser: groups.some((g) => g.is_superuser),
});

export function createUser(s, body) {
  const missing = ['username', 'email', 'password'].find((f) => typeof body?.[f] !== 'string');
  if (missing) {
    const [msg, type] = body?.[missing] === undefined
      ? ['Field required', 'missing'] : ['Input should be a valid string', 'string_type'];
    return reply(422, { detail: { message: `${missing}: ${msg}`, errors: [{ loc: ['body', missing], msg, type }] } });
  }
  const { groups, refusal } = resolveGroups(body.groups ?? []);
  if (refusal) return refusal;
  const user = {
    pk: Math.max(...d.adminUsers().users.map((u) => u.pk), ...saved(s).keys()) + 1,
    username: body.username, name: body.name || body.username, email: body.email,
    type: 'internal', is_active: true, last_login: null, ...inGroups(groups),
  };
  saved(s).set(user.pk, user);
  return user;
}

export function updateUser(s, id, body) {
  const changes = Object.fromEntries(['email', 'name', 'is_active']
    .filter((k) => body?.[k] !== undefined && body[k] !== null).map((k) => [k, body[k]]));
  const wanted = body?.groups ?? null;
  if (!Object.keys(changes).length && wanted === null) return error(400, 'No fields to update');
  const { groups, refusal } = resolveGroups(wanted ?? []);
  if (refusal) return refusal;
  const pk = Number(id);
  const user = saved(s).get(pk) ?? d.adminUsers().users.find((u) => u.pk === pk);
  if (!user) return error(404, `User ${pk} not found`);
  const next = { ...user, ...changes, ...(wanted === null ? {} : inGroups(groups)) };
  saved(s).set(pk, next);
  return next;
}
