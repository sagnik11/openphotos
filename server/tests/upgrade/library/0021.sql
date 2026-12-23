-- Places: those of the gazetteer that photos are in, the owner's name for one, and one of theirs.
INSERT INTO places (id, kind, name, country_code, region_id, country_id, lat, lon) VALUES
    (3017382, 'country', 'France', 'FR', NULL, NULL, 46, 2),
    (3012874, 'region', 'Île-de-France', 'FR', NULL, 3017382, 48.5, 2.5),
    (2988507, 'city', 'Paris', 'FR', 3012874, 3017382, 48.85341, 2.3488);
UPDATE assets SET place_id = 2988507, place_version = 'test' WHERE id = '00000000-0000-7000-8000-000000000101';
INSERT INTO place_names (library_id, place_id, name) VALUES ('00000000-0000-7000-8000-0000000000a1', 2988507, 'Old home');
INSERT INTO personal_places (id, library_id, name, lat, lon, radius_m, created_at) VALUES
    ('00000000-0000-7000-8000-000000000701', '00000000-0000-7000-8000-0000000000a1', 'The tower', 48.8583, 2.2944, 500, '2026-12-22 11:00:00+00');
