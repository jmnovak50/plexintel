-- Disable resolution first. Preserve the private audit tables for recovery.
SET LOCAL lock_timeout = '2s';
SET LOCAL search_path = pg_catalog, pg_temp;
ALTER TABLE plexintel_analytics.viewer_refresh RENAME TO viewer_refresh_retired;
ALTER TABLE plexintel_analytics.viewer_link RENAME TO viewer_link_retired;
ALTER TABLE plexintel_analytics.viewer_change RENAME TO viewer_change_retired;
