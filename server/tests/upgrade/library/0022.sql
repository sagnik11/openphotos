-- The trip in an order of its own, which is neither that of the dates nor that of the names.
UPDATE album_assets SET position = 1 WHERE album_id = '00000000-0000-7000-8000-000000000201' AND asset_id = '00000000-0000-7000-8000-000000000103';
UPDATE album_assets SET position = 1.5 WHERE album_id = '00000000-0000-7000-8000-000000000201' AND asset_id = '00000000-0000-7000-8000-000000000101';
UPDATE album_assets SET position = 2 WHERE album_id = '00000000-0000-7000-8000-000000000201' AND asset_id = '00000000-0000-7000-8000-000000000102';
