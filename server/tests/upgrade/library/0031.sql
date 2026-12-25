-- What was read in photos: one with text, sealed with the library's made-up key, and one without. And
-- the owner's switch, which is off until somebody turns it on, and the progress.
INSERT INTO asset_texts (asset_id, library_id, model, text_enc, seq) VALUES
    ('00000000-0000-7000-8000-000000000102', '00000000-0000-7000-8000-0000000000a1', 'text-model.1', '\x0100000001d4f207206bc411dc4f97fc35830cc77534e20c48ca8f5482badcf2905d986cfb17ae25c1dc513e93778611f3d17e4b5b6ce4f0407dfc', 1),
    ('00000000-0000-7000-8000-000000000101', '00000000-0000-7000-8000-0000000000a1', 'text-model.1', NULL, 2);

INSERT INTO settings (key, value, updated_by, updated_at) VALUES
    ('ml.text', 'true', '00000000-0000-7000-8000-000000000001', '2026-12-25 08:00:00+00');

INSERT INTO ml_progress (feature, state, items_timed, seconds, cpu_seconds, cost_usd, allowance_usd, last_error, updated_at) VALUES
    ('text', 'idle', 2, 1.5, 2.75, 0.001, 1, NULL, '2026-12-25 08:00:00+00');
