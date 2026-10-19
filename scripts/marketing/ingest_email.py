#!/usr/bin/env python3
"""Email IMAP ingestion for the marketing dashboard.

Syncs inbox messages from configured email_accounts into marketing.email_threads
and marketing.emails.

Exit codes:
  0 — success or no account configured
  1 — unexpected error
  2 — missing env
"""
from __future__ import annotations

import email
import imaplib
import os
import re
import ssl
import sys
from datetime import datetime, timezone
from email.header import decode_header
from email.message import Message
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Optional

from supabase import create_client

from ._common import configure_logging, finish_run, getenv_required, start_run
from .calendar_ics import (
    build_attachments_metadata,
    extract_ics_blobs,
    parse_ics,
    parse_text_calendar_drafts,
    should_upsert,
    subject_looks_like_invite,
)
from .nextcloud_caldav import sync_event_row
from .nextcloud_email_credentials import get_nextcloud_mailbox_credential

log = configure_logging("ingest_email")
SYNC_LIMIT = int(os.environ.get("EMAIL_SYNC_LIMIT", "50"))


def decode_str(value: Optional[str]) -> str:
    if not value:
        return ""
    parts = decode_header(value)
    out: list[str] = []
    for part, enc in parts:
        if isinstance(part, bytes):
            out.append(part.decode(enc or "utf-8", errors="replace"))
        else:
            out.append(part)
    return "".join(out)


def message_id_key(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    cleaned = raw.strip().strip("<>").strip()
    return cleaned or None


def first_message_id(value: Optional[str]) -> Optional[str]:
    """Pick the first Message-ID out of a header value.

    `References` and `In-Reply-To` headers can be repeated on multiple lines and
    contain many IDs in a space-separated list. We want the conversation's root
    ID (Gmail's own convention: the first ID in the chain). Strips whitespace
    artifacts like CR/LF introduced by header folding.
    """
    cleaned = message_id_key(value)
    if not cleaned:
        return None
    # Header folding turns "id1\r\n <id2> <id3>" into one string; collapse
    # all whitespace and take the first non-empty token.
    token = cleaned.split()[0].strip("<>").strip()
    return token or None


def thread_key_from_msg(msg: Message) -> str:
    """Return a stable conversation key for this message.

    Falls back through:
      1. First Message-ID in `References` (root of the chain)
      2. First Message-ID in `In-Reply-To`
      3. The message's own Message-ID
      4. `fallback:<normalized subject>:<sender email>` so unknown senders
         still get a deterministic bucket.
    """
    for header in ("References", "In-Reply-To", "Message-ID"):
        key = first_message_id(msg.get(header))
        if key:
            return key
    subject = decode_str(msg.get("Subject", "")) or "(no subject)"
    sender = decode_str(msg.get("From", "")) or "unknown"
    # Drop Re:/Fwd:/[bracketed]/whitespace so two replies keep one bucket.
    normalized = re.sub(r"^\s*(re|fwd|fw)\s*:\s*", "", subject.strip(), flags=re.IGNORECASE)
    normalized = re.sub(r"\[[^\]]*\]", " ", normalized)
    normalized = re.sub(r"\s+", " ", normalized).strip().lower()
    return f"fallback:{normalized}:{sender.lower()}"


def parse_address_list(raw: Optional[str]) -> list[dict[str, str]]:
    if not raw:
        return []
    return [{"email": addr.strip(), "name": ""} for addr in raw.split(",") if addr.strip()]


def extract_sender(msg: Message) -> tuple[str, str]:
    raw = decode_str(msg.get("From", ""))
    match = re.search(r"<([^>]+)>", raw)
    if match:
        return raw.split("<")[0].strip().strip('"'), match.group(1).lower()
    return raw, raw.lower() if "@" in raw else ""


def extract_bodies(msg: Message) -> tuple[str, Optional[str]]:
    text_parts: list[str] = []
    html_parts: list[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = str(part.get("Content-Disposition") or "")
            if "attachment" in disp.lower():
                continue
            try:
                payload = part.get_payload(decode=True)
            except Exception:
                continue
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if ctype == "text/plain":
                text_parts.append(decoded)
            elif ctype == "text/html":
                html_parts.append(decoded)
    else:
        try:
            payload = msg.get_payload(decode=True)
        except Exception:
            payload = None
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if msg.get_content_type() == "text/html":
                html_parts.append(decoded)
            else:
                text_parts.append(decoded)
    body_text = "\n".join(text_parts).strip()
    body_html = "\n".join(html_parts).strip() or None
    return body_text, body_html


def parse_received_at(msg: Message) -> str:
    raw = msg.get("Date")
    if not raw:
        return datetime.now(timezone.utc).isoformat()
    try:
        return parsedate_to_datetime(raw).astimezone(timezone.utc).isoformat()
    except Exception:
        return datetime.now(timezone.utc).isoformat()


def max_iso_timestamp(*values: Optional[str]) -> str:
    parsed: list[datetime] = []
    for value in values:
        if not value:
            continue
        try:
            parsed.append(datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc))
        except Exception:
            continue
    if not parsed:
        return datetime.now(timezone.utc).isoformat()
    return max(parsed).isoformat()


WARMUP_BODY_TOKENS = (
    "Scaly-Wolf",
    "Lazy-Rhinoceros",
    "Mean-Lyrebird",
    "Fuzzy Hedgehog",
)

# These token words can appear in quoted outreach on legitimate human replies.
# Keep explicit exceptions narrow and visible; do not use token-only routing for these senders.
WARMUP_ROUTE_EXCEPTIONS = (
    "jiles",
    "alan goth",
)


def looks_like_reachinbox_warmup(
    sender_name: str,
    sender_email: str,
    subject: Optional[str],
    body_text: str,
    body_html: Optional[str],
) -> bool:
    """Return True for ReachInbox warm-up/test traffic that should not stay in Inbox.

    The warm-up providers inject marker tokens (for example Scaly-Wolf) into the body.
    Real human replies can quote Derrick's outbound text and inherit those tokens, so this
    function keeps explicit known-human exceptions. It is only used to route messages to
    Business Conversations, never to delete or trash anything.
    """
    haystack = "\n".join([subject or "", sender_name or "", sender_email or "", body_text or "", body_html or ""])
    if not any(token.lower() in haystack.lower() for token in WARMUP_BODY_TOKENS):
        return False
    identity = f"{sender_name} {sender_email}".lower()
    if any(exception in identity for exception in WARMUP_ROUTE_EXCEPTIONS):
        return False
    return True


def quote_imap_folder(folder: str) -> str:
    return '"' + folder.replace('\\', '\\\\').replace('"', '\\"') + '"'


def ensure_imap_folder(mail: imaplib.IMAP4_SSL, folder: str) -> None:
    status, _ = mail.create(quote_imap_folder(folder))
    if status not in {"OK", "NO"}:
        log.warning("could not ensure IMAP folder exists: %s status=%s", folder, status)


def move_imap_uid(mail: imaplib.IMAP4_SSL, uid: str, destination: str) -> bool:
    """Move the currently-selected message UID to another mailbox folder."""
    ensure_imap_folder(mail, destination)
    dest = quote_imap_folder(destination)
    capabilities = {c.decode(errors="ignore").upper() if isinstance(c, bytes) else str(c).upper() for c in mail.capabilities}
    if "MOVE" in capabilities:
        status, data = mail.uid("MOVE", uid, dest)
        if status == "OK":
            return True
        log.warning("UID MOVE failed uid=%s dest=%s status=%s data=%s; falling back to COPY+DELETE", uid, destination, status, data)

    status, data = mail.uid("COPY", uid, dest)
    if status != "OK":
        log.warning("UID COPY failed uid=%s dest=%s status=%s data=%s", uid, destination, status, data)
        return False
    status, data = mail.uid("STORE", uid, "+FLAGS", r"(\Deleted)")
    if status != "OK":
        log.warning("UID STORE \\Deleted failed uid=%s status=%s data=%s", uid, status, data)
        return False
    mail.expunge()
    return True


def fetch_imap_messages(
    account: dict[str, Any],
    password: str,
    limit: int,
) -> tuple[list[tuple[str, Message, str, bool, str | None]], set[str], set[str]]:
    config = account.get("config") or {}
    imap_cfg = config.get("imap") or {}
    host = imap_cfg.get("host")
    port = int(imap_cfg.get("port") or 993)
    user = imap_cfg.get("user") or account.get("account_email")
    if not host or not user:
        raise ValueError("IMAP host/user missing in account config")

    # Skip folders with no actionable user-facing value. Stale dashboard INBOX rows
    # are reconciled against the live INBOX listing below, so we do not need to scan
    # heavy Trash/Junk folders to remove cleaned mail from the dashboard. Sent is
    # intentionally NOT skipped: outbound replies sent outside the dashboard must
    # be ingested so those threads leave Needs Reply and the reply appears inline.
    SKIP_FOLDERS = {"Trash", "Junk", "Drafts", "Notes", "INBOX.Archive", "INBOX.Deleted Messages", "INBOX.Drafts"}
    SENT_FOLDER_CANDIDATES = (
        "Sent",
        "Sent Messages",
        "Sent Mail",
        "INBOX.Sent Messages",
        "INBOX/Sent Messages",
        "[Gmail]/Sent Mail",
    )

    ctx = ssl.create_default_context()
    messages: list[tuple[str, Message, str, bool, str | None]] = []
    scanned_folders: set[str] = set()
    with imaplib.IMAP4_SSL(host, port, ssl_context=ctx) as mail:
        mail.login(user, password)

        # Discover all IMAP folders
        _, folder_list_raw = mail.list() or (None, [])
        all_folders: list[str] = []
        for row in folder_list_raw or []:
            row_str = row.decode() if isinstance(row, bytes) else str(row)
            # Extract folder name from IMAP response list format
            # Format: (\Flags) "delimiter" "folder_name"
            match = re.search(r'"([^"]*)"$', row_str)
            if match:
                folder_name = match.group(1)
            else:
                parts = row_str.rsplit(None, 1)
                folder_name = parts[-1] if parts else ""

            if folder_name:
                all_folders.append(folder_name)

        requested_raw = os.environ.get("EMAIL_SYNC_FOLDERS")
        if requested_raw:
            requested_folders = [name.strip() for name in requested_raw.split(",") if name.strip()]
        else:
            sent_folder = next((candidate for candidate in SENT_FOLDER_CANDIDATES if candidate in all_folders), None)
            requested_folders = ["INBOX"] + ([sent_folder] if sent_folder else [])

        requested = set(requested_folders)
        folders = [name for name in all_folders if name in requested and (requested_raw or name not in SKIP_FOLDERS)]
        folders.sort(key=lambda name: (0 if name == "INBOX" else 1, name.lower()))
        log.info("scanning IMAP folders: %s", folders)

        seen_ids: set[str] = set()
        live_inbox_provider_thread_ids: set[str] = set()
        for folder in folders:
            try:
                status, _ = mail.select(f'"{folder}"')
                if status != "OK":
                    log.warning("cannot select folder: %s", folder)
                    continue
                selected_uidvalidity = None
                try:
                    _typ, uidv_data = mail.response("UIDVALIDITY")
                    if uidv_data and uidv_data[0]:
                        raw_uidv = uidv_data[0]
                        selected_uidvalidity = raw_uidv.decode() if isinstance(raw_uidv, bytes) else str(raw_uidv)
                except Exception:
                    selected_uidvalidity = None
                scanned_folders.add(folder)
                _, data = mail.uid("SEARCH", None, "ALL")
                all_uids = data[0].split()

                if folder == "INBOX":
                    # Reconciliation must compare dashboard INBOX rows against the full
                    # live IMAP INBOX, not just the limited message body fetch below.
                    # Fetch headers only so older live inbox threads are not archived
                    # simply because they fell outside EMAIL_SYNC_LIMIT.
                    for header_uid in all_uids:
                        try:
                            _, header_data = mail.uid("FETCH", header_uid, "(BODY.PEEK[HEADER])")
                            if not header_data or not header_data[0]:
                                continue
                            raw_header = header_data[0][1]
                            if isinstance(raw_header, bytes):
                                live_inbox_provider_thread_ids.add(
                                    thread_key_from_msg(email.message_from_bytes(raw_header))
                                )
                        except Exception as exc:
                            log.debug("error fetching INBOX header uid=%s: %s", header_uid, exc)

                # Apply per-folder limit to avoid unbounded fetches
                folder_limit = max(10, limit)
                uids = all_uids[-folder_limit:][::-1]
                for uid in uids:
                    uid_str = uid.decode()
                    # UIDs are per-folder unique — prefix with folder to dedup globally
                    dedup_key = f"{folder}:{uid_str}"
                    if dedup_key in seen_ids:
                        continue
                    _, msg_data = mail.uid("FETCH", uid, "(RFC822)")
                    if not msg_data or not msg_data[0]:
                        continue
                    raw = msg_data[0][1]
                    if isinstance(raw, bytes):
                        seen_ids.add(dedup_key)
                        msg = email.message_from_bytes(raw)
                        target_folder = folder
                        auto_routed_warmup = False
                        if folder == "INBOX":
                            sender_name, sender_email = extract_sender(msg)
                            subject = decode_str(msg.get("Subject", "")) or None
                            body_text, body_html = extract_bodies(msg)
                            auto_routed_warmup = looks_like_reachinbox_warmup(
                                sender_name,
                                sender_email,
                                subject,
                                body_text,
                                body_html,
                            )
                            if auto_routed_warmup:
                                target_folder = "Business Conversations"
                                if move_imap_uid(mail, uid_str, target_folder):
                                    log.info(
                                        "moved warm-up token message to %s: subject=%r sender=%s",
                                        target_folder,
                                        subject,
                                        sender_email,
                                    )
                                else:
                                    log.warning(
                                        "failed to move warm-up token message; keeping DB routed to %s: subject=%r sender=%s",
                                        target_folder,
                                        subject,
                                        sender_email,
                                    )
                        messages.append((uid_str, msg, target_folder, auto_routed_warmup, selected_uidvalidity))
            except Exception as exc:
                log.warning("error scanning folder %s: %s", folder, exc)
    return messages, scanned_folders, live_inbox_provider_thread_ids


def ensure_calendar_sync_settings(sb: Any, account_id: str) -> dict[str, Any]:
    existing = (
        sb.table("calendar_sync_settings")
        .select("*")
        .eq("account_id", account_id)
        .limit(1)
        .execute()
    )
    if existing.data:
        return existing.data[0]
    inserted = (
        sb.table("calendar_sync_settings")
        .insert({"account_id": account_id})
        .select("*")
        .execute()
    )
    return inserted.data[0]


def process_calendar_for_message(
    sb: Any,
    account_id: str,
    thread_id: str,
    email_id: str,
    msg: Message,
    settings: dict[str, Any],
) -> dict[str, int]:
    stats = {"ics_found": 0, "events_upserted": 0, "nextcloud_pushed": 0, "nextcloud_errors": 0}
    blobs = extract_ics_blobs(msg)
    stats["ics_found"] = len(blobs)
    labels: list[str] = []

    if not blobs and subject_looks_like_invite(decode_str(msg.get("Subject", ""))):
        labels.append("calendar_candidate")

    attachments_meta = build_attachments_metadata(msg)
    email_patch: dict[str, Any] = {"attachments_metadata": attachments_meta}
    if labels:
        email_patch["labels"] = labels
    sb.table("emails").update(email_patch).eq("id", email_id).execute()

    default_tz = str(settings.get("default_timezone") or "America/New_York")
    drafts = []
    for blob in blobs:
        drafts.extend(parse_ics(blob, default_tz=default_tz))
    if not drafts and labels:
        sender_name, sender_email = extract_sender(msg)
        body_text, body_html = extract_bodies(msg)
        drafts.extend(parse_text_calendar_drafts(
            subject=decode_str(msg.get("Subject", "")),
            body_text=body_text,
            body_html=body_html,
            sender_email=sender_email,
            default_tz=default_tz,
        ))

    for draft in drafts:
        existing = (
            sb.table("calendar_events")
            .select("*")
            .eq("account_id", account_id)
            .eq("ical_uid", draft.ical_uid)
            .limit(1)
            .execute()
        )
        row = (existing.data or [None])[0]
        if row and not should_upsert(row, draft):
            continue

        payload = {
            "account_id": account_id,
            "email_id": email_id,
            "thread_id": thread_id,
            "source": "email_ics" if blobs else "email_manual",
            "ical_uid": draft.ical_uid,
            "ical_sequence": draft.ical_sequence,
            "method": draft.method,
            "status": draft.status,
            "summary": draft.summary,
            "description": draft.description,
            "location": draft.location,
            "organizer_email": draft.organizer_email,
            "organizer_name": draft.organizer_name,
            "attendees": draft.attendees,
            "starts_at": draft.starts_at,
            "ends_at": draft.ends_at,
            "all_day": draft.all_day,
            "timezone": draft.timezone,
            "rrule": draft.rrule,
            "raw_ics": draft.raw_ics,
            "sync_status": "pending",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        if row:
            upserted = (
                sb.table("calendar_events")
                .update(payload)
                .eq("id", row["id"])
                .select("*")
                .execute()
            )
            event_row = upserted.data[0]
        else:
            inserted = (
                sb.table("calendar_events")
                .insert(payload)
                .select("*")
                .execute()
            )
            event_row = inserted.data[0]
        stats["events_upserted"] += 1

        try:
            sb.rpc("calendar_match_contact", {"p_event_id": event_row["id"]}).execute()
        except Exception as exc:
            log.warning("calendar_match_contact failed: %s", exc)

        sync_status, href, sync_error = sync_event_row(event_row, settings)
        sb.table("calendar_events").update(
            {
                "sync_status": sync_status,
                "nextcloud_href": href,
                "sync_error": sync_error,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        ).eq("id", event_row["id"]).execute()
        if sync_status == "synced":
            stats["nextcloud_pushed"] += 1
        elif sync_status == "error":
            stats["nextcloud_errors"] += 1

    now = datetime.now(timezone.utc).isoformat()
    sb.table("calendar_sync_settings").update(
        {"last_sync_at": now, "last_error": None, "updated_at": now}
    ).eq("account_id", account_id).execute()

    return stats


def upsert_thread_and_email(
    sb: Any,
    account_id: str,
    account_email: str,
    uid: str,
    msg: Message,
    calendar_settings: dict[str, Any],
    imap_folder: str = "INBOX",
    auto_routed_warmup: bool = False,
    imap_uidvalidity: str | None = None,
) -> tuple[bool, bool, dict[str, int]]:
    provider_thread_id = thread_key_from_msg(msg)
    provider_message_id = message_id_key(msg.get("Message-ID")) or f"imap-uid:{uid}"
    sender_name, sender_email = extract_sender(msg)
    direction = "outbound" if sender_email == account_email.lower() else "inbound"
    subject = decode_str(msg.get("Subject", "")) or None
    body_text, body_html = extract_bodies(msg)
    is_calendar_message = subject_looks_like_invite(subject or "") or bool(extract_ics_blobs(msg))
    is_warmup = auto_routed_warmup or (imap_folder == "INBOX" and looks_like_reachinbox_warmup(
        sender_name,
        sender_email,
        subject,
        body_text,
        body_html,
    ))
    if is_warmup:
        log.info("routing warm-up token thread to Business Conversations: subject=%r sender=%s", subject, sender_email)
        imap_folder = "Business Conversations"
    snippet = (body_text or subject or "")[:240] or None
    received_at = parse_received_at(msg)

    existing_thread = (
        sb.table("email_threads")
        .select("id, last_message_at")
        .eq("account_id", account_id)
        .eq("provider_thread_id", provider_thread_id)
        .limit(1)
        .execute()
    )
    thread_rows = existing_thread.data or []
    if thread_rows:
        thread_id = thread_rows[0]["id"]
        thread_created = False
    else:
        # Use RPC for thread insert because imap_folder column may not be in PostgREST schema cache
        thread_id = sb.rpc("email_upsert_thread", {
            "p_account_id": account_id,
            "p_provider_thread_id": provider_thread_id,
            "p_subject": subject,
            "p_participants": [{"email": sender_email, "name": sender_name}],
            "p_unread_count": 1 if direction == "inbound" else 0,
            "p_needs_reply": direction == "inbound" and not is_warmup and not is_calendar_message,
            "p_imap_folder": imap_folder,
        }).execute().data
        if isinstance(thread_id, list):
            thread_id = thread_id[0] if thread_id else None
        thread_created = True

    if not thread_id:
        raise RuntimeError("email thread upsert returned no thread id")

    if thread_created:
        # RPC already set the folder on insert
        pass
    else:
        sb.rpc("email_set_thread_folder", {
            "p_thread_id": thread_id,
            "p_folder": imap_folder,
        }).execute()

    sb.table("email_threads").update(
        {
            "subject": subject,
            "last_message_at": max_iso_timestamp(
                received_at,
                thread_rows[0].get("last_message_at") if thread_rows else None,
            ),
            "needs_reply": direction == "inbound" and not is_warmup and not is_calendar_message,
            "is_archived": imap_folder in {"Archive", "Trash", "Junk", "Spam"},
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
    ).eq("id", thread_id).execute()

    existing_email = (
        sb.table("emails")
        .select("id, attachments_metadata")
        .eq("account_id", account_id)
        .eq("provider_message_id", provider_message_id)
        .limit(1)
        .execute()
    )
    if existing_email.data:
        email_id = existing_email.data[0]["id"]
        meta = existing_email.data[0].get("attachments_metadata")
        sb.rpc("email_set_message_folder", {
            "p_email_id": email_id,
            "p_folder": imap_folder,
        }).execute()
        try:
            sb.rpc("email_set_message_imap_identity", {
                "p_email_id": email_id,
                "p_imap_folder": imap_folder,
                "p_imap_uid": uid,
                "p_imap_uidvalidity": imap_uidvalidity,
            }).execute()
        except Exception as exc:
            log.debug("email_set_message_imap_identity failed for %s: %s", email_id, exc)
        sb.table("emails").update({
            "is_archived": imap_folder in {"Archive", "Trash", "Junk", "Spam"},
            "raw_payload": {"imap_uid": uid, "imap_folder": imap_folder, "imap_uidvalidity": imap_uidvalidity},
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }).eq("id", email_id).execute()
        backfill_calendar = os.environ.get("EMAIL_SYNC_BACKFILL_CALENDAR", "0") == "1"
        stale = direction == "inbound" and backfill_calendar and (not meta or (isinstance(meta, list) and len(meta) == 0))
        if stale and (extract_ics_blobs(msg) or subject_looks_like_invite(subject or "")):
            cal_stats = process_calendar_for_message(
                sb, account_id, thread_id, email_id, msg, calendar_settings
            )
            return thread_created, False, cal_stats
        return thread_created, False, {"ics_found": 0, "events_upserted": 0, "nextcloud_pushed": 0, "nextcloud_errors": 0}

    attachments_meta = build_attachments_metadata(msg)
    inserted_email = sb.table("emails").insert(
        {
            "thread_id": thread_id,
            "account_id": account_id,
            "provider_message_id": provider_message_id,
            "direction": direction,
            "sender_name": sender_name,
            "sender_email": sender_email,
            "recipients": parse_address_list(msg.get("To")),
            "cc": parse_address_list(msg.get("Cc")),
            "bcc": parse_address_list(msg.get("Bcc")),
            "subject": subject,
            "body_text": body_text or None,
            "body_html": body_html,
            "snippet": snippet,
            "received_at": received_at,
            "is_read": direction == "outbound",
            "is_archived": imap_folder in {"Archive", "Trash", "Junk", "Spam"},
            "attachments_metadata": attachments_meta,
            "raw_payload": {"imap_uid": uid, "imap_folder": imap_folder, "imap_uidvalidity": imap_uidvalidity},
        }
    ).select("id").execute()
    email_id = inserted_email.data[0]["id"]

    # Set imap_folder / IMAP identity via RPC to bypass PostgREST schema cache
    sb.rpc("email_set_message_folder", {
        "p_email_id": email_id,
        "p_folder": imap_folder,
    }).execute()
    try:
        sb.rpc("email_set_message_imap_identity", {
            "p_email_id": email_id,
            "p_imap_folder": imap_folder,
            "p_imap_uid": uid,
            "p_imap_uidvalidity": imap_uidvalidity,
        }).execute()
    except Exception as exc:
        log.debug("email_set_message_imap_identity failed for %s: %s", email_id, exc)

    if direction == "outbound":
        cal_stats = {"ics_found": 0, "events_upserted": 0, "nextcloud_pushed": 0, "nextcloud_errors": 0}
    else:
        cal_stats = process_calendar_for_message(sb, account_id, thread_id, email_id, msg, calendar_settings)

    if direction == "inbound":
        try:
            sb.rpc("email_sync_contact_from_thread", {"p_thread_id": thread_id}).execute()
        except Exception as exc:
            log.warning("email_sync_contact_from_thread failed for %s: %s", thread_id, exc)

    return thread_created, True, cal_stats


def resolve_mailbox_login(account: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    """Resolve IMAP login from Nextcloud Tables first, env fallback second."""
    config = account.get("config") or {}
    nextcloud_cfg = config.get("nextcloud") or {}
    row_id = nextcloud_cfg.get("row_id") or nextcloud_cfg.get("rowId") or account.get("nextcloud_row_id")
    try:
        cred = get_nextcloud_mailbox_credential(
            account["account_email"],
            row_id=int(row_id) if row_id else None,
        )
    except Exception as exc:
        log.warning("Nextcloud email credential lookup failed for %s: %s", account.get("account_email"), exc)
        cred = None

    if cred:
        imap_cfg = dict(config.get("imap") or {})
        imap_cfg.update({"host": cred.imap_host, "port": cred.imap_port, "user": cred.imap_username})
        account["config"] = {**config, "imap": imap_cfg}
        log.info(
            "using Nextcloud email credential row=%s account=%s imap_user=%s host=%s port=%s",
            cred.row_id,
            account.get("account_email"),
            cred.imap_username,
            cred.imap_host,
            cred.imap_port,
        )
        return cred.imap_username, cred.imap_password, account

    cred_key = account.get("credentials_env_key") or "EMAIL_SMTP_PASSWORD"
    password = os.environ.get(cred_key)
    if not password:
        # Fall back to file-based credential. Tries in order:
        #   1. $EMAIL_PASSWORD_FILE (env override)
        #   2. ~/.config/loudmusic/email.pass (preferred secure location)
        #   3. /tmp/.email_pass (legacy location)
        candidates = []
        env_path = os.environ.get("EMAIL_PASSWORD_FILE")
        if env_path:
            candidates.append(env_path)
        candidates.append(str(Path.home() / ".config" / "loudmusic" / "email.pass"))
        candidates.append("/tmp/.email_pass")
        for path in candidates:
            try:
                p = Path(path)
                if p.is_file():
                    password = p.read_text(encoding="utf-8").strip()
                    if password:
                        log.info("using file-based IMAP credential: %s", path)
                        break
            except OSError as exc:
                log.debug("credential file %s unreadable: %s", path, exc)
    if not password:
        raise ValueError(
            f"credentials env key {cred_key} not set and no file credential found in "
            f"EMAIL_PASSWORD_FILE, ~/.config/loudmusic/email.pass, or /tmp/.email_pass"
        )
    config = account.get("config") or {}
    imap_cfg = config.get("imap") or {}
    user = imap_cfg.get("user") or account.get("imap_username") or account.get("account_email")
    return str(user), password, account


def reconcile_missing_inbox_threads(
    sb: Any,
    account_id: str,
    live_inbox_provider_thread_ids: set[str],
) -> int:
    """Move stale dashboard INBOX rows out when they no longer exist in live IMAP INBOX."""
    rows = (
        sb.table("email_threads")
        .select("id,provider_thread_id")
        .eq("account_id", account_id)
        .eq("imap_folder", "INBOX")
        .limit(5000)
        .execute()
        .data
        or []
    )
    stale = [row for row in rows if row.get("provider_thread_id") not in live_inbox_provider_thread_ids]
    now = datetime.now(timezone.utc).isoformat()
    for row in stale:
        thread_id = row["id"]
        sb.rpc("email_set_thread_folder", {
            "p_thread_id": thread_id,
            "p_folder": "Archive",
        }).execute()
        sb.table("email_threads").update({
            "is_archived": True,
            "needs_reply": False,
            "unread_count": 0,
            "updated_at": now,
        }).eq("id", thread_id).execute()
        try:
            sb.table("emails").update({
                "is_archived": True,
                "imap_folder": "Archive",
                "updated_at": now,
            }).eq("thread_id", thread_id).execute()
        except Exception as exc:
            log.warning("email stale inbox message-folder update failed for thread=%s: %s", thread_id, exc)
    if stale:
        log.info("reconciled %s stale dashboard INBOX threads that are no longer in live IMAP INBOX", len(stale))
    return len(stale)


def reconcile_outbound_replied_threads(sb: Any, account_id: str) -> int:
    """Clear Needs Reply when the latest known message is Derrick's outbound reply."""
    try:
        result = sb.rpc(
            "email_reconcile_outbound_replied_threads",
            {"p_account_id": account_id, "p_limit": 5000},
        ).execute()
    except Exception as exc:
        log.warning("email outbound reply reconciliation failed: %s", exc)
        return 0
    data = result.data
    if isinstance(data, list):
        data = data[0] if data else 0
    try:
        count = int(data or 0)
    except (TypeError, ValueError):
        count = 0
    if count:
        log.info("reconciled %s threads handled by outbound replies", count)
    return count


def sync_account(sb: Any, account: dict[str, Any]) -> dict[str, Any]:
    account_id = account["id"]
    _user, password, account = resolve_mailbox_login(account)

    sb.table("email_accounts").update({"sync_status": "syncing"}).eq("id", account_id).execute()

    calendar_settings = ensure_calendar_sync_settings(sb, account_id)
    messages, scanned_folders, live_inbox_provider_thread_ids = fetch_imap_messages(account, password, SYNC_LIMIT)
    threads_created = 0
    emails_written = 0
    cal_totals = {"ics_found": 0, "events_upserted": 0, "nextcloud_pushed": 0, "nextcloud_errors": 0}
    for uid, msg, folder, auto_routed_warmup, imap_uidvalidity in messages:
        t_new, e_new, cal_stats = upsert_thread_and_email(
            sb, account_id, account["account_email"], uid, msg, calendar_settings,
            imap_folder=folder,
            auto_routed_warmup=auto_routed_warmup,
            imap_uidvalidity=imap_uidvalidity,
        )
        if t_new:
            threads_created += 1
        if e_new:
            emails_written += 1
        for k in cal_totals:
            cal_totals[k] += cal_stats.get(k, 0)

    stale_inbox_marked = 0
    if "INBOX" in scanned_folders:
        if live_inbox_provider_thread_ids:
            stale_inbox_marked = reconcile_missing_inbox_threads(
                sb,
                account_id,
                live_inbox_provider_thread_ids,
            )
        else:
            log.warning("skipping stale INBOX reconciliation: live INBOX header scan returned no thread ids")

    outbound_replied_marked = reconcile_outbound_replied_threads(sb, account_id)

    try:
        sb.rpc("email_sync_unlinked_contacts", {"p_limit": 200}).execute()
    except Exception as exc:
        log.warning("email_sync_unlinked_contacts failed: %s", exc)

    now = datetime.now(timezone.utc).isoformat()
    sb.table("email_accounts").update(
        {
            "sync_status": "synced",
            "last_synced_at": now,
            "updated_at": now,
        }
    ).eq("id", account_id).execute()

    return {
        "threads_created": threads_created,
        "emails_written": emails_written,
        "messages_fetched": len(messages),
        "stale_inbox_marked": stale_inbox_marked,
        "outbound_replied_marked": outbound_replied_marked,
        **cal_totals,
    }


def main() -> int:
    supabase_url = getenv_required("SUPABASE_URL")
    supabase_key = getenv_required("SUPABASE_SERVICE_ROLE_KEY")
    sb = create_client(supabase_url, supabase_key)

    run_id = start_run(sb, "email")

    accounts = (
        sb.table("email_accounts")
        .select("*")
        .eq("status", "active")
        .eq("account_email", "dmcmichael@loudmusic.io")
        .limit(1)
        .execute()
    )
    rows = accounts.data or []

    if not rows:
        log.info("no active email account configured — skipping sync")
        finish_run(sb, run_id, records_written=0)
        return 0

    account = rows[0]
    try:
        stats = sync_account(sb, account)
        log.info(
            "email sync complete: fetched=%s emails_written=%s threads_created=%s "
            "stale_inbox_marked=%s outbound_replied_marked=%s ics_found=%s events_upserted=%s nextcloud_pushed=%s nextcloud_errors=%s",
            stats["messages_fetched"],
            stats["emails_written"],
            stats["threads_created"],
            stats.get("stale_inbox_marked", 0),
            stats.get("outbound_replied_marked", 0),
            stats.get("ics_found", 0),
            stats.get("events_upserted", 0),
            stats.get("nextcloud_pushed", 0),
            stats.get("nextcloud_errors", 0),
        )
        finish_run(
            sb,
            run_id,
            records_written=stats["emails_written"] + stats.get("events_upserted", 0),
        )
        return 0
    except Exception as exc:
        log.exception("email sync failed: %s", exc)
        sb.table("email_accounts").update(
            {"sync_status": "error", "updated_at": datetime.now(timezone.utc).isoformat()}
        ).eq("id", account["id"]).execute()
        finish_run(sb, run_id, error=str(exc)[:1000], records_written=0)
        return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit as e:
        raise e
    except Exception as e:
        log.exception(f"unexpected: {e}")
        sys.exit(1)
