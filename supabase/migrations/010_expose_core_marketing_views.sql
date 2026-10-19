-- Migration: 010_expose_core_marketing_views.sql
-- Expose core marketing tables via public views (PostgREST / supabase-js pattern).
-- Run AFTER 005_create_marketing_tables.sql and 009_sendpilot_public_views.sql.

BEGIN;

-- Older staging databases already contain this table, but the original
-- migration set omitted its creation. Keep fresh environments schema-complete
-- before the public compatibility view below is created.
CREATE TABLE IF NOT EXISTS marketing.zernio_accounts (
  id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  external_account_id   text UNIQUE NOT NULL,
  platform              marketing.zernio_platform NOT NULL,
  display_name          text,
  handle                text,
  is_active              boolean NOT NULL DEFAULT true,
  connected_at          timestamptz,
  last_synced_at        timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_zernio_accounts_platform ON marketing.zernio_accounts (platform);
CREATE INDEX IF NOT EXISTS idx_zernio_accounts_active ON marketing.zernio_accounts (is_active);
ALTER TABLE marketing.zernio_accounts ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_policy
    WHERE polrelid = 'marketing.zernio_accounts'::regclass
      AND polname = 'zernio_accounts_read_team'
  ) THEN
    CREATE POLICY "zernio_accounts_read_team"
      ON marketing.zernio_accounts FOR SELECT
      TO authenticated
      USING (marketing.current_user_role() IN ('super_admin', 'admin', 'editor'));
  END IF;
END;
$$;

CREATE OR REPLACE VIEW public.sendpilot_conversations AS
  SELECT * FROM marketing.sendpilot_conversations;

CREATE OR REPLACE VIEW public.sendpilot_messages AS
  SELECT * FROM marketing.sendpilot_messages;

CREATE OR REPLACE VIEW public.sendpilot_campaigns AS
  SELECT * FROM marketing.sendpilot_campaigns;

CREATE OR REPLACE VIEW public.sendpilot_leads AS
  SELECT * FROM marketing.sendpilot_leads;

CREATE OR REPLACE VIEW public.zernio_posts AS
  SELECT * FROM marketing.zernio_posts;

CREATE OR REPLACE VIEW public.zernio_accounts AS
  SELECT * FROM marketing.zernio_accounts;

GRANT SELECT ON public.sendpilot_conversations TO anon, authenticated, service_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.sendpilot_messages TO anon, authenticated, service_role;
GRANT SELECT ON public.sendpilot_campaigns TO anon, authenticated, service_role;
GRANT SELECT ON public.sendpilot_leads TO anon, authenticated, service_role;
GRANT SELECT ON public.zernio_posts TO anon, authenticated, service_role;
GRANT SELECT ON public.zernio_accounts TO anon, authenticated, service_role;

GRANT INSERT, UPDATE, DELETE ON public.sendpilot_conversations TO service_role;
GRANT INSERT, UPDATE, DELETE ON public.sendpilot_campaigns TO service_role;
GRANT INSERT, UPDATE, DELETE ON public.sendpilot_leads TO service_role;
GRANT INSERT, UPDATE, DELETE ON public.zernio_posts TO service_role;
GRANT INSERT, UPDATE, DELETE ON public.zernio_accounts TO service_role;

NOTIFY pgrst, 'reload schema';

COMMIT;
