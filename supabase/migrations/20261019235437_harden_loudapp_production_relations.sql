-- Keep app-owned relations private to PostgREST roles while the Cloud Run
-- service accesses them through its server-side database connection.
DO $$
DECLARE r record;
BEGIN
  FOR r IN
    SELECT n.nspname AS schema_name, c.relname AS relation_name
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relkind = 'r'
      AND n.nspname IN ('public', 'marketing', 'loudapp')
      AND c.relname NOT IN ('schema_migrations', '__drizzle_migrations')
  LOOP
    EXECUTE format(
      'ALTER TABLE %I.%I ENABLE ROW LEVEL SECURITY',
      r.schema_name,
      r.relation_name
    );
  END LOOP;

  FOR r IN
    SELECT n.nspname AS schema_name, c.relname AS relation_name
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relkind = 'v'
      AND n.nspname IN ('public', 'marketing')
  LOOP
    EXECUTE format(
      'ALTER VIEW %I.%I SET (security_invoker = true)',
      r.schema_name,
      r.relation_name
    );
  END LOOP;
END $$;

REVOKE ALL ON ALL TABLES IN SCHEMA public, marketing, loudapp
  FROM anon, authenticated;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public, marketing, loudapp
  FROM anon, authenticated;
