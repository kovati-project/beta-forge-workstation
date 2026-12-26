// POST /api/admin/users and PATCH /api/admin/users/{id} (api/admin.py).
// Like the mock's delete, promote and demote they change nothing that GET
// /api/admin/users answers; a created user is only kept (`store`) so that it can
// be edited afterwards, as the page adds it to its list.

import * as d from './data.js';
import { error, reply } from './refusals.js';

const created = (s) => (s.adminUsers ??= []);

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
    pk: Math.max(...[...d.adminUsers().users, ...created(s)].map((u) => u.pk)) + 1,
    username: body.username, name: body.name || body.username, email: body.email,
    type: 'internal', is_active: true, last_login: null, ...inGroups(groups),
  };
  created(s).push(user);
  return user;
}

export function updateUser(s, id, body) {
  const changes = Object.fromEntries(['email', 'name', 'is_active']
    .filter((k) => body?.[k] !== undefined && body[k] !== null).map((k) => [k, body[k]]));
  const wanted = body?.groups ?? null;
  if (!Object.keys(changes).length && wanted === null) return error(400, 'No fields to update');
  const { groups, refusal } = resolveGroups(wanted ?? []);
  if (refusal) return refusal;
  const kept = created(s).find((u) => u.pk === Number(id));
  const user = kept ?? d.adminUsers().users.find((u) => u.pk === Number(id));
  if (!user) return error(404, `User ${Number(id)} not found`);
  return Object.assign(user, changes, wanted === null ? {} : inGroups(groups));
}
