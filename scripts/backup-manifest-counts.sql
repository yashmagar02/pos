-- Manifest row counts for M10 backups (scripts/backup-create.sh).
--
-- One JSON object, no tenant filter: the backup is a full database dump, so the
-- counts must describe the whole database. Run with
--   psql -v ON_ERROR_STOP=1 -tA -f backup-manifest-counts.sql
-- so a missing table aborts the backup instead of producing a misleading zero.
-- The same file is executed by back/tests/test_backup_scripts.py.
SELECT json_build_object(
    'orders',                 (SELECT count(*) FROM "order"),
    'order_items',            (SELECT count(*) FROM orderitem),
    'order_payments',         (SELECT count(*) FROM order_payment),
    'products',               (SELECT count(*) FROM product),
    'users',                  (SELECT count(*) FROM "user"),
    'reservations',           (SELECT count(*) FROM reservation),
    'waiting_list_entries',   (SELECT count(*) FROM waiting_list_entry),
    'print_jobs',             (SELECT count(*) FROM print_job),
    'order_change_events',    (SELECT count(*) FROM order_change_event),
    'tenant_activity_events', (SELECT count(*) FROM tenant_activity_event)
);
