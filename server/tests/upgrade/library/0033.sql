-- Answers to suggested tags: "no" for a photo, a word that has become a tag, and one that is off.
INSERT INTO tag_refusals (asset_id, word, library_id) VALUES
    ('00000000-0000-7000-8000-000000000102', 'sea', '00000000-0000-7000-8000-0000000000a1'),
    ('00000000-0000-7000-8000-000000000108', 'snow', '00000000-0000-7000-8000-0000000000a2');

INSERT INTO suggested_words (library_id, word, off, tag_id) VALUES
    ('00000000-0000-7000-8000-0000000000a1', 'sea', false, '00000000-0000-7000-8000-000000000c01'),
    ('00000000-0000-7000-8000-0000000000a1', 'snow', true, NULL);
