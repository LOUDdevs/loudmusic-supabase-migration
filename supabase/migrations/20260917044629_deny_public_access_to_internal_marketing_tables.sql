-- These operational tables are service-role-only by contract. Existing grants
-- already deny anon/authenticated; explicit deny policies make that posture
-- visible to RLS and prevent an accidental future grant from exposing rows.
--
-- The table inventory spans optional feature migrations, so apply the same
-- hardening only when a relation exists in the target environment.
DO $$
DECLARE
  table_name text;
  table_names constant text[] := ARRAY[
    'email_action_logs', 'email_ai_dead_letters', 'email_calendar_links',
    'email_classifications', 'email_crm_links', 'email_follow_ups',
    'email_ingestion_state', 'email_processing_events',
    'email_processing_failures', 'email_processing_runs',
    'email_send_attempts', 'email_thread_locks', 'jobs_alerts',
    'jobs_application_answers', 'jobs_application_attachments',
    'jobs_application_notes', 'jobs_application_stage_history',
    'jobs_applications', 'jobs_audit_log', 'jobs_events',
    'jobs_moderation_log', 'jobs_saved', 'jobs_settings',
    'provider_events', 'redirect_clicks', 'redirects'
  ];
BEGIN
  FOREACH table_name IN ARRAY table_names LOOP
    IF to_regclass(format('marketing.%I', table_name)) IS NOT NULL THEN
      EXECUTE format(
        'REVOKE ALL ON TABLE marketing.%I FROM anon, authenticated',
        table_name
      );
      EXECUTE format(
        'ALTER TABLE marketing.%I ENABLE ROW LEVEL SECURITY',
        table_name
      );
      IF NOT EXISTS (
        SELECT 1 FROM pg_policy
        WHERE polrelid = format('marketing.%I', table_name)::regclass
          AND polname = 'deny_anon_access'
      ) THEN
        EXECUTE format(
          'CREATE POLICY deny_anon_access ON marketing.%I FOR ALL TO anon USING (false) WITH CHECK (false)',
          table_name
        );
      END IF;
      IF NOT EXISTS (
        SELECT 1 FROM pg_policy
        WHERE polrelid = format('marketing.%I', table_name)::regclass
          AND polname = 'deny_authenticated_access'
      ) THEN
        EXECUTE format(
          'CREATE POLICY deny_authenticated_access ON marketing.%I FOR ALL TO authenticated USING (false) WITH CHECK (false)',
          table_name
        );
      END IF;
    END IF;
  END LOOP;
END;
$$;
