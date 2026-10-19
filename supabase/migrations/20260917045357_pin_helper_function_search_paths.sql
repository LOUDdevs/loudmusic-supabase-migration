-- Pin helper and trigger function search paths for every available schema
-- variant. Some helpers are optional across environments.
DO $$
DECLARE
  fn record;
  names constant text[] := ARRAY[
    'compute_next_due', 'crm_set_updated_at', 'is_system_email',
    'normalize_linkedin_url', 'parse_display_name_parts',
    'refresh_draft_updated_at', 'sendpilot_inbound_needs_reply',
    'email_folder_counts', 'set_updated_at', 'update_updated_at',
    'update_updated_at_column'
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
  END LOOP;
END;
$$;
