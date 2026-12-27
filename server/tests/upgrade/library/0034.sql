-- Who sees the photos of the whole server: a member who may, and an open invite to the server. The
-- default, "albums", is on the others. The owner has had both switches on and turned them off again,
-- and the member has read the notice.
UPDATE users SET library_access = 'all' WHERE id = '00000000-0000-7000-8000-000000000002';

UPDATE invites SET library_access = 'all' WHERE id = '00000000-0000-7000-8000-000000000042';

INSERT INTO settings (key, value, updated_by, updated_at) VALUES
    ('library.shared', 'false', '00000000-0000-7000-8000-000000000001', '2026-12-27 08:00:00+00'),
    ('library.shared_locations', 'false', '00000000-0000-7000-8000-000000000001', '2026-12-27 08:00:00+00'),
    ('library.notice.00000000-0000-7000-8000-000000000002', 'true', '00000000-0000-7000-8000-000000000002', '2026-12-27 07:00:00+00');
