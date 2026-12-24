-- Two people who are not the same, and a merge that can still be undone.
INSERT INTO people (id, library_id, name, hidden, cover_face_id, created_at, updated_at) VALUES
    ('00000000-0000-7000-8000-000000000b03', '00000000-0000-7000-8000-0000000000a1', 'Āry''a', false, NULL, '2026-12-25 08:00:00+00', '2026-12-25 08:00:00+00');

INSERT INTO people_apart (person_a, person_b, library_id) VALUES
    ('00000000-0000-7000-8000-000000000b01', '00000000-0000-7000-8000-000000000b02', '00000000-0000-7000-8000-0000000000a1');

INSERT INTO people_merges (id, library_id, target_id, before, created_at) VALUES
    ('00000000-0000-7000-8000-000000000b91', '00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-000000000b03', '{"name": null, "people": [], "faces": []}', '2026-12-25 08:00:00+00');
