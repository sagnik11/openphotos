// How Better Auth's models map onto the tables Alembic creates (server/migrations, revision
// 0009). Better Auth addresses models and fields in camelCase; the database uses the server's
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

/** Passkey plugin table (src/passkeys.ts). */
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

const TIMES = { createdAt: 'created_at', updatedAt: 'updated_at' } as const;

/** Signing keys of the access tokens for `/mcp` (Better Auth's jwt plugin; src/connect.ts). */
export const jwksSchema = {
  jwks: {
    modelName: 'jwks',
    fields: { publicKey: 'public_key', privateKey: 'private_key', createdAt: 'created_at', expiresAt: 'expires_at' },
  },
};

const TOKEN_FIELDS = {
  clientId: 'client_id',
  sessionId: 'session_id',
  userId: 'user_id',
  referenceId: 'reference_id',
  authorizationCodeId: 'authorization_code_id',
  requestedUserInfoClaims: 'requested_user_info_claims',
  expiresAt: 'expires_at',
  createdAt: 'created_at',
} as const;

/**
 * Connected apps (Better Auth's oauth-provider plugin, through `mcp()` in src/connect.ts). A row of
 * `oauth_consents` is a connection: one person, one app, the permissions given to it. The server
 * reads it with every request to `/mcp` and keeps `last_used_at` there, a column Better Auth does
 * not know.
 */
export const oauthSchema = {
  oauthClient: {
    modelName: 'oauth_clients',
    fields: {
      ...TIMES,
      clientId: 'client_id',
      clientSecret: 'client_secret',
      clientDiscoveryId: 'client_discovery_id',
      skipConsent: 'skip_consent',
      enableEndSession: 'enable_end_session',
      subjectType: 'subject_type',
      clientCredentialsScopes: 'client_credentials_scopes',
      userId: 'user_id',
      softwareId: 'software_id',
      softwareVersion: 'software_version',
      softwareStatement: 'software_statement',
      redirectUris: 'redirect_uris',
      postLogoutRedirectUris: 'post_logout_redirect_uris',
      backchannelLogoutUri: 'backchannel_logout_uri',
      backchannelLogoutSessionRequired: 'backchannel_logout_session_required',
      tokenEndpointAuthMethod: 'token_endpoint_auth_method',
      applicationType: 'application_type',
      jwksUri: 'jwks_uri',
      grantTypes: 'grant_types',
      responseTypes: 'response_types',
      requirePKCE: 'require_pkce',
      dpopBoundAccessTokens: 'dpop_bound_access_tokens',
      referenceId: 'reference_id',
    },
  },
  oauthResource: {
    modelName: 'oauth_resources',
    fields: {
      ...TIMES,
      accessTokenTtl: 'access_token_ttl',
      refreshTokenTtl: 'refresh_token_ttl',
      signingAlgorithm: 'signing_algorithm',
      signingKeyId: 'signing_key_id',
      allowedScopes: 'allowed_scopes',
      customClaims: 'custom_claims',
      dpopBoundAccessTokensRequired: 'dpop_bound_access_tokens_required',
      policyVersion: 'policy_version',
    },
  },
  oauthClientResource: {
    modelName: 'oauth_client_resources',
    fields: { clientId: 'client_id', resourceId: 'resource_id', createdAt: 'created_at' },
  },
  oauthRefreshToken: {
    modelName: 'oauth_refresh_tokens',
    fields: {
      ...TOKEN_FIELDS,
      rotatedAt: 'rotated_at',
      rotationReplayResponse: 'rotation_replay_response',
      rotationReplayExpiresAt: 'rotation_replay_expires_at',
      authTime: 'auth_time',
    },
  },
  oauthAccessToken: {
    modelName: 'oauth_access_tokens',
    fields: { ...TOKEN_FIELDS, refreshId: 'refresh_id' },
  },
  oauthConsent: {
    modelName: 'oauth_consents',
    fields: {
      ...TIMES,
      clientId: 'client_id',
      userId: 'user_id',
      referenceId: 'reference_id',
      requestedUserInfoClaims: 'requested_user_info_claims',
    },
  },
  oauthClientAssertion: {
    modelName: 'oauth_client_assertions',
    fields: { expiresAt: 'expires_at' },
  },
};
