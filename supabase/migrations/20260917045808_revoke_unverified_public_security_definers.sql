-- Fail closed for SECURITY DEFINER wrappers with no caller authorization
-- and no current client callers. Server workers retain service_role access.
-- Function signatures differ between schema snapshots, so resolve them from
-- pg_proc and skip wrappers absent from the target environment.
DO $$
DECLARE
  fn record;
  names constant text[] := ARRAY[
    'calendar_match_contact', 'crm_sync_extractor_leads',
    'crm_sync_from_sendpilot', 'delete_zernio_post', 'email_match_contact',
    'email_reconcile_outbound_replied_threads',
    'email_sync_contact_from_thread', 'email_sync_unlinked_contacts',
    'refresh_conversation_inbox_flags', 'refresh_inbox_stats',
    'rls_auto_enable', 'scouting_promote_candidate'
  ];
BEGIN
  FOR fn IN
    SELECT p.proname AS function_name,
           pg_get_function_identity_arguments(p.oid) AS identity_args
    FROM pg_proc p
    JOIN pg_namespace n ON n.oid = p.pronamespace
    WHERE n.nspname = 'public'
      AND p.proname = ANY(names)
  LOOP
    EXECUTE format(
      'REVOKE EXECUTE ON FUNCTION public.%I(%s) FROM public, anon, authenticated',
      fn.function_name, fn.identity_args
    );
    EXECUTE format(
      'GRANT EXECUTE ON FUNCTION public.%I(%s) TO service_role',
      fn.function_name, fn.identity_args
    );
  END LOOP;
END;
$$;
