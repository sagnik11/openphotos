// How Better Auth's models map onto the tables Alembic creates (server/migrations, revision
// 0007). Better Auth addresses models and fields in camelCase; the database uses the server's
// plural, snake_case names. Keep this file and server/src/openphotos/db/models.py in step: the
// auth service checks at startup that every table and column named here exists (Better Auth's
// runtime schema validation) and refuses to serve requests otherwise.

export const userSchema = {
  modelName: 'users',
  fields: {
    name: 'display_name',
    emailVerified: 'email_verified',
    createdAt: 'created_at',
    updatedAt: 'updated_at',
  },
} as const;

export const sessionSchema = {
  modelName: 'sessions',
  fields: {
    userId: 'user_id',
    expiresAt: 'expires_at',
    ipAddress: 'ip_address',
    userAgent: 'user_agent',
    createdAt: 'created_at',
    updatedAt: 'updated_at',
  },
} as const;

export const accountSchema = {
  modelName: 'accounts',
  fields: {
    accountId: 'account_id',
    providerId: 'provider_id',
    userId: 'user_id',
    accessToken: 'access_token',
    refreshToken: 'refresh_token',
    idToken: 'id_token',
    accessTokenExpiresAt: 'access_token_expires_at',
    refreshTokenExpiresAt: 'refresh_token_expires_at',
    createdAt: 'created_at',
    updatedAt: 'updated_at',
  },
} as const;

export const verificationSchema = {
  modelName: 'verifications',
  fields: {
    expiresAt: 'expires_at',
    createdAt: 'created_at',
    updatedAt: 'updated_at',
  },
} as const;

export const rateLimitSchema = {
  modelName: 'rate_limits',
  fields: {
    lastRequest: 'last_request',
  },
} as const;

/** Admin plugin additions to `user` and `session`. */
export const adminSchema = {
  user: {
    fields: {
      banReason: 'ban_reason',
      banExpires: 'ban_expires',
    },
  },
  session: {
    fields: {
      impersonatedBy: 'impersonated_by',
    },
  },
};

/** Passkey plugin table (the plugin itself is enabled with OP-012). */
export const passkeySchema = {
  passkey: {
    modelName: 'passkeys',
    fields: {
      publicKey: 'public_key',
      userId: 'user_id',
      credentialID: 'credential_id',
      deviceType: 'device_type',
      backedUp: 'backed_up',
      createdAt: 'created_at',
    },
  },
};
