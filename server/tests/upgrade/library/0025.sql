-- An upload under way whose parts are all of one size in the bucket.
INSERT INTO uploads (id, library_id, user_id, file_name, mime, kind, bytes, received_bytes, object_id, object_key, crypto_header, library_key_version, part_size, part_count, multipart_id, state, bucket_layout, created_at, updated_at, expires_at)
    SELECT '00000000-0000-7000-8000-000000000404', library_id, user_id, 'equal.mp4', mime, kind, bytes, received_bytes, '00000000-0000-7000-8000-000000000323', 'o/23/00000000-0000-7000-8000-000000000323', crypto_header, 1, part_size, part_count, 'multipart-4', 'uploading', 2, created_at, updated_at, expires_at
    FROM uploads WHERE id = '00000000-0000-7000-8000-000000000402';
INSERT INTO upload_parts (upload_id, part_number, library_id, sha256, plaintext_bytes, etag, ciphertext_bytes, hashed_at, stored_at, carry) VALUES
    ('00000000-0000-7000-8000-000000000404', 1, '00000000-0000-7000-8000-0000000000a1', decode(repeat('cd', 32), 'hex'), 131072, '"etag-2"', 131072, '2026-12-23 12:00:30+00', '2026-12-23 12:01:00+00', decode(repeat('ef', 140), 'hex'));
