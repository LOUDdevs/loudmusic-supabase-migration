-- These marketing views are private: anon and authenticated have no SELECT
-- privilege. Make existing views invoker-security views so any future grant
-- still respects the querying role's underlying-table permissions.
DO $$
DECLARE
  view_name text;
  view_names constant text[] := ARRAY[
    'calendar_events_enriched', 'crm_contacts_list',
    'email_draft_review_queue', 'email_inbox_enriched',
    'email_inbox_health', 'email_latest_classification',
    'reachinbox_inbox_enriched', 'reachinbox_warmup_summary',
    'sendpilot_inbox_enriched'
  ];
BEGIN
  FOREACH view_name IN ARRAY view_names LOOP
    IF EXISTS (
      SELECT 1
      FROM pg_class c
      JOIN pg_namespace n ON n.oid = c.relnamespace
      WHERE n.nspname = 'marketing'
        AND c.relname = view_name
        AND c.relkind = 'v'
    ) THEN
      EXECUTE format(
        'ALTER VIEW marketing.%I SET (security_invoker = true)',
        view_name
      );
    END IF;
  END LOOP;
END;
$$;
