-- Migration: 20260716032002_professional_inbox_triage_sorting.sql
-- Purpose: tighten dashboard inbox counts and sort SendPilot threads by latest message time.
-- Owner: Cleo / LOUDmusic (2026-07-16)

BEGIN;

-- Fresh installs receive these columns from 026; this idempotent guard also
-- repairs databases where 026 was already recorded before the mailbox parity
-- columns were added to the source migration.
ALTER TABLE marketing.email_threads
  ADD COLUMN IF NOT EXISTS imap_folder text;
ALTER TABLE marketing.emails
  ADD COLUMN IF NOT EXISTS imap_folder text,
  ADD COLUMN IF NOT EXISTS imap_uid text,
  ADD COLUMN IF NOT EXISTS imap_uidvalidity text;

CREATE OR REPLACE FUNCTION marketing.email_inbox_folder_counts(p_account_id uuid DEFAULT NULL)
RETURNS TABLE (
  inbox integer,
  unread integer,
  needs_reply integer,
  ai_drafted integer,
  draft_review integer,
  sent integer,
  failed integer,
  archived integer,
  important integer,
  all_count integer
)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = marketing, public
AS $$
  WITH threads AS (
    SELECT t.*
    FROM marketing.email_threads t
    WHERE p_account_id IS NULL OR t.account_id = p_account_id
  ),
  latest_drafts AS (
    SELECT DISTINCT ON (d.thread_id)
      d.thread_id,
      d.status
    FROM marketing.email_drafts d
    ORDER BY d.thread_id, d.updated_at DESC NULLS LAST, d.created_at DESC NULLS LAST
  ),
  enriched AS (
    SELECT
      t.id,
      t.imap_folder,
      t.unread_count,
      t.needs_reply,
      t.has_ai_draft,
      t.is_archived,
      t.is_important,
      lm.direction AS latest_direction,
      ld.status AS latest_draft_status
    FROM threads t
    LEFT JOIN LATERAL (
      SELECT e.direction
      FROM marketing.emails e
      WHERE e.thread_id = t.id
      ORDER BY COALESCE(e.received_at, e.sent_at, e.created_at) DESC NULLS LAST
      LIMIT 1
    ) lm ON true
    LEFT JOIN latest_drafts ld ON ld.thread_id = t.id
  )
  SELECT
    count(*) FILTER (WHERE e.imap_folder = 'INBOX' AND NOT e.is_archived)::integer AS inbox,
    count(*) FILTER (WHERE e.unread_count > 0)::integer AS unread,
    count(*) FILTER (WHERE e.needs_reply)::integer AS needs_reply,
    count(*) FILTER (WHERE e.has_ai_draft)::integer AS ai_drafted,
    count(*) FILTER (
      WHERE e.latest_draft_status IN ('generated', 'needs_review')
    )::integer AS draft_review,
    count(*) FILTER (WHERE e.latest_direction = 'outbound')::integer AS sent,
    count(*) FILTER (WHERE e.latest_draft_status = 'failed')::integer AS failed,
    count(*) FILTER (WHERE e.is_archived)::integer AS archived,
    count(*) FILTER (WHERE e.is_important)::integer AS important,
    count(*)::integer AS all_count
  FROM enriched e;
$$;

CREATE OR REPLACE FUNCTION public.email_inbox_folder_counts(p_account_id uuid DEFAULT NULL)
RETURNS TABLE (
  inbox integer,
  unread integer,
  needs_reply integer,
  ai_drafted integer,
  draft_review integer,
  sent integer,
  failed integer,
  archived integer,
  important integer,
  all_count integer
)
LANGUAGE sql
SECURITY DEFINER
SET search_path = marketing, public
AS $$
  SELECT * FROM marketing.email_inbox_folder_counts(p_account_id);
$$;

GRANT EXECUTE ON FUNCTION public.email_inbox_folder_counts(uuid) TO anon, authenticated, service_role;

CREATE OR REPLACE FUNCTION marketing.touch_sendpilot_conversation_from_message()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = marketing, public
AS $$
BEGIN
  UPDATE marketing.sendpilot_conversations c
  SET
    last_message_content = NEW.body,
    last_message_direction = NEW.direction,
    last_message_sent_at = NEW.sent_at,
    last_activity_at = GREATEST(COALESCE(c.last_activity_at, NEW.sent_at), NEW.sent_at),
    unread_count = CASE WHEN NEW.direction = 'sent' THEN 0 ELSE c.unread_count END,
    updated_at = now()
  WHERE c.id = NEW.conversation_id
    AND (
      c.last_message_sent_at IS NULL
      OR NEW.sent_at >= c.last_message_sent_at
    );

  PERFORM marketing.refresh_conversation_inbox_flags(NEW.conversation_id);
  PERFORM marketing.refresh_inbox_stats();
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_sendpilot_messages_touch_conversation ON marketing.sendpilot_messages;
CREATE TRIGGER trg_sendpilot_messages_touch_conversation
AFTER INSERT OR UPDATE OF body, direction, sent_at ON marketing.sendpilot_messages
FOR EACH ROW
EXECUTE FUNCTION marketing.touch_sendpilot_conversation_from_message();

-- Backfill any conversations whose API activity timestamp was actually older than the latest stored message.
WITH latest AS (
  SELECT DISTINCT ON (m.conversation_id)
    m.conversation_id,
    m.body,
    m.direction,
    m.sent_at
  FROM marketing.sendpilot_messages m
  ORDER BY m.conversation_id, m.sent_at DESC NULLS LAST
)
UPDATE marketing.sendpilot_conversations c
SET
  last_message_content = latest.body,
  last_message_direction = latest.direction,
  last_message_sent_at = latest.sent_at,
  last_activity_at = GREATEST(COALESCE(c.last_activity_at, latest.sent_at), latest.sent_at),
  unread_count = CASE WHEN latest.direction = 'sent' THEN 0 ELSE c.unread_count END,
  updated_at = now()
FROM latest
WHERE c.id = latest.conversation_id
  AND (
    c.last_message_sent_at IS NULL
    OR latest.sent_at > c.last_message_sent_at
    OR c.last_activity_at IS NULL
    OR latest.sent_at > c.last_activity_at
  );

SELECT marketing.refresh_conversation_inbox_flags(NULL);
SELECT marketing.refresh_inbox_stats();

COMMIT;
