# pg_advisory_xact_lock key held by `alembic upgrade` / `downgrade` (migrations/env.py), so
# concurrent migration runs are serialized. The other advisory locks (admin_storage.STORAGE_LOCK_ID,
# keys.sql.KEYS_LOCK_ID) use other keys.
MIGRATION_LOCK_ID = 7_160_100
