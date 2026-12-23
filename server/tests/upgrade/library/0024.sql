-- A photo whose location was changed by hand, and where its file says it was.
UPDATE assets SET gps_lat = 43.2965, gps_lon = 5.3698, gps_source = 'user' WHERE id = '00000000-0000-7000-8000-000000000102';
UPDATE asset_metadata SET gps_original = '{"lat": 43.7, "lon": 7.25, "alt": 10}' WHERE asset_id = '00000000-0000-7000-8000-000000000102';
