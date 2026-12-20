// Error responses of the OpenPhotos endpoints. Like Better Auth's own errors they are JSON
// `{ "code": "UPPER_SNAKE", "message": "..." }`; the client translates `code` (OP-020) and
// `message` is an English fallback.
import { APIError } from 'better-auth/api';

type Status = ConstructorParameters<typeof APIError>[0];

export function apiError(status: Status, code: string, message: string): APIError {
  return APIError.from(status, { code, message });
}

export const errors = {
  forbidden: () => apiError('FORBIDDEN', 'FORBIDDEN', 'You do not have permission to do this.'),
  unauthorized: () => apiError('UNAUTHORIZED', 'UNAUTHORIZED', 'Sign in to continue.'),
  notFresh: () => apiError('FORBIDDEN', 'SESSION_NOT_FRESH', 'Sign in again to continue.'),
  cannotChangeSelf: () => apiError('BAD_REQUEST', 'CANNOT_CHANGE_SELF', 'You cannot do this to your own account here.'),
  linkInvalid: () => apiError('NOT_FOUND', 'LINK_INVALID', 'This link is not valid.'),
  linkUsed: () => apiError('GONE', 'LINK_USED', 'This link has already been used.'),
  linkExpired: () => apiError('GONE', 'LINK_EXPIRED', 'This link has expired. Ask for a new one.'),
  emailTaken: () => apiError('CONFLICT', 'EMAIL_TAKEN', 'An account with this email already exists.'),
  userNotFound: () => apiError('NOT_FOUND', 'USER_NOT_FOUND', 'No such user.'),
};
