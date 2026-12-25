-- One app, connected by both people, with a token and a link of each kind. Better Auth has more
-- columns than the app uses; the second client and resource fill them. A connection ends 60 days
-- after its last use, so these were made and used when the test began.
INSERT INTO jwks (id, public_key, private_key, created_at, expires_at, alg, crv) VALUES
    ('00000000-0000-7000-8000-000000000d01', '{"crv":"Ed25519","x":"11qYAYKxCrfVS_7TyWQHOg7hcvPapiMlrwIaaPcHURo","kty":"OKP"}', '"sealed"', now(), now() + interval '9 years', 'EdDSA', 'Ed25519');

INSERT INTO oauth_clients (id, client_id, client_secret, client_discovery_id, disabled, skip_consent, enable_end_session, subject_type, scopes, client_credentials_scopes, user_id, created_at, updated_at, name, uri, icon, contacts, tos, policy, software_id, software_version, software_statement, redirect_uris, post_logout_redirect_uris, backchannel_logout_uri, backchannel_logout_session_required, token_endpoint_auth_method, application_type, jwks, jwks_uri, grant_types, response_types, require_pkce, dpop_bound_access_tokens, reference_id, metadata) VALUES
    ('00000000-0000-7000-8000-000000000d11', 'https://claude.ai/oauth/mcp-oauth-client-metadata', NULL, 'cimd', false, NULL, NULL, NULL, NULL, NULL, NULL, now(), now(), 'Claude', 'https://claude.ai', NULL, NULL, NULL, NULL, NULL, NULL, NULL, '["https://claude.ai/api/mcp/auth_callback"]', NULL, NULL, NULL, 'none', 'web', NULL, NULL, '["authorization_code", "refresh_token"]', '["code"]', true, false, NULL, NULL),
    ('00000000-0000-7000-8000-000000000d12', 'https://apps.example.test/client.json', 'hashed', 'cimd', true, false, false, 'public', '["photos.read"]', '[]', '00000000-0000-7000-8000-000000000001', now(), now(), 'Ein Programm', 'https://apps.example.test', 'https://apps.example.test/icon.png', '["apps@example.test"]', 'https://apps.example.test/tos', 'https://apps.example.test/policy', 'an-app', '1.0', 'statement', '["https://apps.example.test/back"]', '["https://apps.example.test/bye"]', 'https://apps.example.test/logout', false, 'none', 'web', '{"keys":[]}', 'https://apps.example.test/jwks', '["authorization_code"]', '["code"]', true, false, 'reference', '{"a": 1}');

INSERT INTO oauth_resources (id, identifier, name, access_token_ttl, refresh_token_ttl, signing_algorithm, signing_key_id, allowed_scopes, custom_claims, dpop_bound_access_tokens_required, disabled, created_at, updated_at, policy_version, metadata) VALUES
    ('00000000-0000-7000-8000-000000000d21', 'https://photos.example.test/mcp', 'mcp', 900, 5184000, 'EdDSA', '00000000-0000-7000-8000-000000000d01', '["photos.read"]', '{}', false, false, now(), now(), 1, '{}');

INSERT INTO oauth_client_resources (id, client_id, resource_id, metadata, created_at) VALUES
    ('00000000-0000-7000-8000-000000000d31', 'https://apps.example.test/client.json', 'https://photos.example.test/mcp', '{}', now());

INSERT INTO oauth_consents (id, client_id, user_id, reference_id, resources, requested_user_info_claims, scopes, created_at, updated_at, last_used_at) VALUES
    ('00000000-0000-7000-8000-000000000d41', 'https://claude.ai/oauth/mcp-oauth-client-metadata', '00000000-0000-7000-8000-000000000001', NULL, '["https://photos.example.test/mcp"]', NULL, '["photos.read", "photos.organise", "offline_access"]', now(), now(), now()),
    ('00000000-0000-7000-8000-000000000d42', 'https://claude.ai/oauth/mcp-oauth-client-metadata', '00000000-0000-7000-8000-000000000002', 'reference', '["https://photos.example.test/mcp"]', '[]', '["photos.read", "offline_access"]', now(), now(), NULL);

INSERT INTO oauth_refresh_tokens (id, token, client_id, session_id, user_id, reference_id, authorization_code_id, resources, requested_user_info_claims, expires_at, created_at, revoked, rotated_at, rotation_replay_response, rotation_replay_expires_at, auth_time, confirmation, scopes) VALUES
    ('00000000-0000-7000-8000-000000000d51', 'hash-of-a-token', 'https://claude.ai/oauth/mcp-oauth-client-metadata', '00000000-0000-7000-8000-000000000011', '00000000-0000-7000-8000-000000000001', NULL, 'code-1', '["https://photos.example.test/mcp"]', NULL, now() + interval '60 days', now(), NULL, NULL, NULL, NULL, now(), NULL, '["photos.read", "photos.organise", "offline_access"]'),
    ('00000000-0000-7000-8000-000000000d52', 'hash-of-a-used-token', 'https://claude.ai/oauth/mcp-oauth-client-metadata', NULL, '00000000-0000-7000-8000-000000000002', 'reference', 'code-2', '["https://photos.example.test/mcp"]', '[]', now() + interval '60 days', now(), now(), now(), 'sealed', now(), now(), '{"jkt": "x"}', '["photos.read", "offline_access"]');

INSERT INTO oauth_access_tokens (id, token, client_id, session_id, user_id, reference_id, authorization_code_id, resources, requested_user_info_claims, refresh_id, expires_at, created_at, revoked, confirmation, scopes) VALUES
    ('00000000-0000-7000-8000-000000000d61', 'hash-of-an-access-token', 'https://claude.ai/oauth/mcp-oauth-client-metadata', '00000000-0000-7000-8000-000000000011', '00000000-0000-7000-8000-000000000001', 'reference', 'code-1', '["https://photos.example.test/mcp"]', '[]', '00000000-0000-7000-8000-000000000d51', now() + interval '15 minutes', now(), now(), '{"jkt": "x"}', '["photos.read"]');

INSERT INTO oauth_client_assertions (id, expires_at) VALUES ('an-assertion', now() + interval '1 hour');

INSERT INTO agent_links (id, token_hash, connection_id, asset_id, kind, options, created_at, expires_at) VALUES
    ('00000000-0000-7000-8000-000000000d71', '\x0101010101010101010101010101010101010101010101010101010101010101', '00000000-0000-7000-8000-000000000d41', '00000000-0000-7000-8000-000000000101', 'original', NULL, now(), now() + interval '10 minutes'),
    ('00000000-0000-7000-8000-000000000d72', '\x0202020202020202020202020202020202020202020202020202020202020202', '00000000-0000-7000-8000-000000000d41', '00000000-0000-7000-8000-000000000103', 'original', '{"a": 1}', now(), now() + interval '10 minutes');
