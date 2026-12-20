// Roles for Better Auth's admin plugin.
//
// owner:  lists users, changes roles, disables and re-enables users (`ban`), lists and revokes
//         other users' sessions. Invites and reset links are OpenPhotos endpoints (plugin.ts).
// admin:  lists users (and manages member invites, enforced in plugin.ts). Cannot change roles
//         or disable anyone.
// member: nothing here.
// Nobody gets `impersonate`, `create`, `delete`, `set-password`, `set-email` or `update`; the
// routes for them are also unreachable (guard.ts allowlist).
import { createAccessControl } from 'better-auth/plugins/access';
import { defaultStatements } from 'better-auth/plugins/admin/access';

export const ac = createAccessControl(defaultStatements);

export const roles = {
  owner: ac.newRole({ user: ['list', 'get', 'set-role', 'ban'], session: ['list', 'revoke'] }),
  admin: ac.newRole({ user: ['list', 'get'], session: [] }),
  member: ac.newRole({ user: [], session: [] }),
};
