-- Locations in shared albums: the member may know where the owner's photos were taken. How the
-- location comes out of the originals.
UPDATE album_shares SET include_location = true, send_uncleaned = true WHERE id = '00000000-0000-7000-8000-000000000601';
UPDATE album_shares SET own_location = true, own_uncleaned = true WHERE id = '00000000-0000-7000-8000-000000000602';
INSERT INTO asset_location_plans (asset_id, library_id, version, verdict, patches, reason, created_at) VALUES
    ('00000000-0000-7000-8000-000000000102', '00000000-0000-7000-8000-0000000000a1', 1, 'clean', NULL, NULL, '2026-12-22 12:00:00+00'),
    ('00000000-0000-7000-8000-000000000101', '00000000-0000-7000-8000-0000000000a1', 0, 'patched', '\x00', NULL, '2026-12-22 12:00:00+00'),
    ('00000000-0000-7000-8000-000000000103', '00000000-0000-7000-8000-0000000000a1', 1, 'unsafe', NULL, 'made up', '2026-12-22 12:00:00+00');
