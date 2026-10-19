-- Internal email-processing RPCs are called by service-role-backed workers.
-- Pin their search path and remove the default PUBLIC EXECUTE privilege so
-- browser roles cannot invoke SECURITY DEFINER code without authorization.
-- Function signatures differ between older and newer schema snapshots, so
-- resolve identity arguments from pg_proc instead of guessing one signature.
DO $$
DECLARE
  fn record;
  names constant text[] := ARRAY[
    'email_apply_classification', 'email_classification_exists',
    'email_set_message_folder', 'email_set_thread_folder',
    'email_upsert_classification', 'schema_size_estimate_mb',
    'email_upsert_thread'
  ];
BEGIN
  FOR fn IN
    SELECT n.nspname AS schema_name,
           p.proname AS function_name,
           pg_get_function_identity_arguments(p.oid) AS identity_args
    FROM pg_proc p
    JOIN pg_namespace n ON n.oid = p.pronamespace
    WHERE n.nspname IN ('marketing', 'public')
      AND p.proname = ANY(names)
  LOOP
    EXECUTE format(
      'ALTER FUNCTION %I.%I(%s) SET search_path = pg_catalog, public, marketing, extensions, auth, storage',
      fn.schema_name, fn.function_name, fn.identity_args
    );
    EXECUTE format(
      'REVOKE EXECUTE ON FUNCTION %I.%I(%s) FROM public, anon, authenticated',
      fn.schema_name, fn.function_name, fn.identity_args
    );
    EXECUTE format(
      'GRANT EXECUTE ON FUNCTION %I.%I(%s) TO service_role',
      fn.schema_name, fn.function_name, fn.identity_args
    );
  END LOOP;
END;
$$;
