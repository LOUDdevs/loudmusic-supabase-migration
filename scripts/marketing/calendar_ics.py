"""ICS extraction and parsing from email MIME messages."""
from __future__ import annotations

import email
import hashlib
import html
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from email.message import Message
from typing import Any, Optional

from icalendar import Calendar, Event

INVITE_SUBJECT_RE = re.compile(
    r"invitation:|accepted:|declined:|tentative:|canceled:|cancelled:|updated invitation|"
    r"your event has been scheduled|event has been scheduled|new event:|new booking:|"
    r"meeting reminder|starting in \d+ (?:minute|hour)|you(?:'|’)?re booked|confirmed:|calendly|cal\.com",
    re.IGNORECASE,
)

ICS_CONTENT_TYPES = {
    "text/calendar",
    "application/ics",
    "application/octet-stream",
}


@dataclass
class CalendarEventDraft:
    ical_uid: str
    ical_sequence: int = 0
    method: Optional[str] = None
    status: str = "tentative"
    summary: Optional[str] = None
    description: Optional[str] = None
    location: Optional[str] = None
    organizer_email: Optional[str] = None
    organizer_name: Optional[str] = None
    attendees: list[dict[str, str]] = field(default_factory=list)
    starts_at: Optional[str] = None
    ends_at: Optional[str] = None
    all_day: bool = False
    timezone: Optional[str] = None
    rrule: Optional[str] = None
    raw_ics: str = ""
    is_cancelled: bool = False


def _part_filename(part: Message) -> str:
    raw = part.get_filename()
    return (raw or "").lower()


def _is_ics_part(part: Message) -> bool:
    ctype = (part.get_content_type() or "").lower()
    fname = _part_filename(part)
    if fname.endswith(".ics"):
        return True
    if ctype in ICS_CONTENT_TYPES:
        if ctype == "application/octet-stream" and not fname.endswith(".ics"):
            return False
        return True
    return False


def extract_ics_blobs(msg: Message) -> list[bytes]:
    blobs: list[bytes] = []
    if msg.is_multipart():
        for part in msg.walk():
            if not _is_ics_part(part):
                continue
            try:
                payload = part.get_payload(decode=True)
            except Exception:
                continue
            if payload:
                blobs.append(payload)
    elif _is_ics_part(msg):
        try:
            payload = msg.get_payload(decode=True)
            if payload:
                blobs.append(payload)
        except Exception:
            pass
    return blobs


def build_attachments_metadata(msg: Message) -> list[dict[str, Any]]:
    meta: list[dict[str, Any]] = []
    if not msg.is_multipart():
        return meta
    for part in msg.walk():
        if part.get_content_maintype() == "multipart":
            continue
        disp = str(part.get("Content-Disposition") or "").lower()
        is_calendar = _is_ics_part(part)
        fname = part.get_filename()
        is_attachment = "attachment" in disp
        # Named files, explicit attachments, and inline calendar parts (e.g. Calendly text/calendar)
        if not is_attachment and not is_calendar and not fname:
            continue
        try:
            payload = part.get_payload(decode=True) or b""
        except Exception:
            payload = b""
        meta.append(
            {
                "filename": fname or ("invite.ics" if is_calendar else "attachment"),
                "mime_type": part.get_content_type(),
                "size": len(payload),
                "is_calendar": is_calendar,
            }
        )
    return meta


def _parse_address(value: Any) -> tuple[Optional[str], Optional[str]]:
    if value is None:
        return None, None
    raw = str(value)
    if raw.upper().startswith("MAILTO:"):
        raw = raw[7:]
    match = re.search(r"mailto:([^;>\s]+)", str(value), re.IGNORECASE)
    email_addr = match.group(1).lower() if match else raw.split(";")[0].strip().lower()
    name = None
    if "CN=" in str(value).upper():
        cn = re.search(r"CN=([^;:]+)", str(value), re.IGNORECASE)
        if cn:
            name = cn.group(1).strip().strip('"')
    return email_addr if "@" in email_addr else None, name


WINDOWS_TZ = {
    "Eastern Standard Time": "America/New_York",
    "Central Standard Time": "America/Chicago",
    "Mountain Standard Time": "America/Denver",
    "Pacific Standard Time": "America/Los_Angeles",
    "GMT Standard Time": "Europe/London",
    "W. Europe Standard Time": "Europe/Paris",
}


def _resolve_tzid(tz_name: Optional[str]) -> Optional[str]:
    if not tz_name:
        return None
    raw = str(tz_name).strip()
    return WINDOWS_TZ.get(raw, raw)


def _to_utc_iso(
    dt: Any,
    dt_prop: Any = None,
    default_tz: str = "America/New_York",
    fallback_tz: Optional[str] = None,
) -> tuple[Optional[str], bool, Optional[str]]:
    if dt is None:
        return None, False, None
    if isinstance(dt, date) and not isinstance(dt, datetime):
        start = datetime(dt.year, dt.month, dt.day, tzinfo=timezone.utc)
        return start.isoformat(), True, None
    if isinstance(dt, datetime):
        tz_name = None
        if dt_prop is not None and hasattr(dt_prop, "params"):
            tzid = dt_prop.params.get("TZID")
            if tzid:
                tz_name = _resolve_tzid(str(tzid))
        if not tz_name and fallback_tz:
            tz_name = _resolve_tzid(fallback_tz)
        if dt.tzinfo is None and tz_name:
            try:
                from zoneinfo import ZoneInfo

                dt = dt.replace(tzinfo=ZoneInfo(tz_name))
            except Exception:
                pass
        if dt.tzinfo is None:
            try:
                from zoneinfo import ZoneInfo

                dt = dt.replace(tzinfo=ZoneInfo(default_tz))
                tz_name = default_tz
            except Exception:
                return dt.replace(tzinfo=timezone.utc).isoformat(), False, tz_name
        resolved = tz_name or str(dt.tzinfo)
        return dt.astimezone(timezone.utc).isoformat(), False, resolved
    return None, False, None


def _map_status(raw: Optional[str], method: Optional[str], is_cancelled: bool) -> str:
    if is_cancelled or (method or "").upper() == "CANCEL":
        return "cancelled"
    if raw:
        upper = raw.upper()
        if upper == "CONFIRMED":
            return "confirmed"
        if upper == "CANCELLED":
            return "cancelled"
    return "tentative"


def parse_ics(blob: bytes, default_tz: str = "America/New_York") -> list[CalendarEventDraft]:
    cal = Calendar.from_ical(blob)
    method = None
    if cal.get("method"):
        method = str(cal.get("method")).upper()
    drafts: list[CalendarEventDraft] = []
    for component in cal.walk():
        if component.name != "VEVENT":
            continue
        uid = str(component.get("uid") or "").strip()
        if not uid:
            continue
        seq = int(component.get("sequence") or 0)
        status_raw = str(component.get("status") or "") or None
        starts_at, all_day, tz_name = _to_utc_iso(
            component.get("dtstart").dt if component.get("dtstart") else None,
            component.get("dtstart"),
            default_tz,
        )
        ends_at, _, _ = _to_utc_iso(
            component.get("dtend").dt if component.get("dtend") else None,
            component.get("dtend"),
            default_tz,
            fallback_tz=tz_name,
        )
        organizer_email, organizer_name = _parse_address(component.get("organizer"))
        attendees: list[dict[str, str]] = []
        att_val = component.get("attendee")
        att_list = att_val if isinstance(att_val, list) else ([att_val] if att_val else [])
        for item in att_list:
            email_addr, name = _parse_address(item)
            if email_addr:
                partstat = "NEEDS-ACTION"
                if hasattr(item, "params") and item.params.get("PARTSTAT"):
                    partstat = str(item.params.get("PARTSTAT")).upper()
                attendees.append({"email": email_addr, "name": name or "", "partstat": partstat})
        rrule = None
        if component.get("rrule"):
            rrule = str(component.get("rrule"))
        is_cancelled = (method or "").upper() == "CANCEL" or (status_raw or "").upper() == "CANCELLED"
        drafts.append(
            CalendarEventDraft(
                ical_uid=uid,
                ical_sequence=seq,
                method=method,
                status=_map_status(status_raw, method, is_cancelled),
                summary=str(component.get("summary") or "") or None,
                description=str(component.get("description") or "") or None,
                location=str(component.get("location") or "") or None,
                organizer_email=organizer_email,
                organizer_name=organizer_name,
                attendees=attendees,
                starts_at=starts_at,
                ends_at=ends_at,
                all_day=all_day,
                timezone=tz_name,
                rrule=rrule,
                raw_ics=blob.decode("utf-8", errors="replace"),
                is_cancelled=is_cancelled,
            )
        )
    return drafts


def should_upsert(existing: dict[str, Any], draft: CalendarEventDraft) -> bool:
    if not existing:
        return True
    old_seq = int(existing.get("ical_sequence") or 0)
    if draft.is_cancelled:
        return True
    if draft.ical_sequence > old_seq:
        return True
    if (existing.get("sync_status") or "") == "error":
        return True
    return False


MONTHS = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

TZ_ALIASES = {
    "America/New_York": "America/New_York",
    "Eastern Time": "America/New_York",
    "Eastern Time - US & Canada": "America/New_York",
    "ET": "America/New_York",
    "EDT": "America/New_York",
    "EST": "America/New_York",
    "Pacific Time": "America/Los_Angeles",
    "Pacific Time - Los Angeles": "America/Los_Angeles",
    "PT": "America/Los_Angeles",
    "PDT": "America/Los_Angeles",
    "PST": "America/Los_Angeles",
    "United Kingdom Time": "Europe/London",
    "BST": "Europe/London",
    "GMT": "Europe/London",
}


def subject_looks_like_invite(subject: Optional[str]) -> bool:
    if not subject:
        return False
    return bool(INVITE_SUBJECT_RE.search(subject))


def _clean_text(text: Optional[str]) -> str:
    raw = html.unescape(text or "")
    raw = re.sub(r"<[^>]+>", " ", raw)
    raw = raw.replace("\r", "\n")
    raw = re.sub(r"[ \t]+", " ", raw)
    raw = re.sub(r"\n{3,}", "\n\n", raw)
    return raw.strip()


def _parse_when_line(value: str, default_tz: str) -> tuple[Optional[str], Optional[str], Optional[str]]:
    text = value.strip()
    tz_name = default_tz
    tz_match = re.search(r"\(([^)]+)\)", text)
    if tz_match:
        tz_name = TZ_ALIASES.get(tz_match.group(1).strip(), tz_match.group(1).strip())
        text = text[:tz_match.start()].strip()
    m = re.search(
        r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)?\s*([A-Za-z]+)\s+(\d{1,2}),\s*(\d{4})\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?",
        text,
        re.IGNORECASE,
    )
    if not m:
        m2 = re.search(r"(20\d{2})-(\d{2})-(\d{2})\s+(\d{1,2}):(\d{2})(?::\d{2})?", text)
        if not m2:
            return None, None, None
        year, month, day, hour, minute = [int(x) for x in m2.groups()]
    else:
        month = MONTHS.get(m.group(1).lower())
        if not month:
            return None, None, None
        day = int(m.group(2)); year = int(m.group(3)); hour = int(m.group(4)); minute = int(m.group(5) or 0)
        ampm = (m.group(6) or "").lower()
        if ampm == "pm" and hour != 12:
            hour += 12
        elif ampm == "am" and hour == 12:
            hour = 0
    try:
        from zoneinfo import ZoneInfo
        start = datetime(year, month, day, hour, minute, tzinfo=ZoneInfo(tz_name))
    except Exception:
        start = datetime(year, month, day, hour, minute, tzinfo=timezone.utc)
    end = start + timedelta(minutes=30)
    return start.astimezone(timezone.utc).isoformat(), end.astimezone(timezone.utc).isoformat(), tz_name


def _extract_field_after_label(text: str, label: str) -> Optional[str]:
    pattern = rf"(?im)^\s*{re.escape(label)}\s*$\s*\n\s*(.+?)\s*$"
    m = re.search(pattern, text)
    return m.group(1).strip() if m else None


def build_synthetic_ics(
    *,
    uid: str,
    summary: str,
    starts_at: str,
    ends_at: str,
    timezone_name: str,
    description: Optional[str] = None,
    location: Optional[str] = None,
    organizer_email: Optional[str] = None,
    attendees: Optional[list[dict[str, str]]] = None,
) -> str:
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(timezone_name)
    except Exception:
        tz = timezone.utc
    start = datetime.fromisoformat(starts_at.replace("Z", "+00:00")).astimezone(tz)
    end = datetime.fromisoformat(ends_at.replace("Z", "+00:00")).astimezone(tz)
    cal = Calendar()
    cal.add("version", "2.0")
    cal.add("prodid", "-//LOUDmusic Dashboard//Email Booking//EN")
    cal.add("calscale", "GREGORIAN")
    event = Event()
    event.add("uid", uid)
    event.add("dtstamp", datetime.now(timezone.utc))
    event.add("dtstart", start)
    event.add("dtend", end)
    event.add("summary", summary)
    event.add("status", "CONFIRMED")
    if description:
        event.add("description", description)
    if location:
        event.add("location", location)
    if organizer_email:
        event.add("organizer", f"mailto:{organizer_email}")
    for attendee in attendees or []:
        email_addr = attendee.get("email")
        if email_addr:
            event.add("attendee", f"mailto:{email_addr}")
    cal.add_component(event)
    return cal.to_ical().decode("utf-8")


def parse_text_calendar_drafts(
    *,
    subject: Optional[str],
    body_text: Optional[str],
    body_html: Optional[str] = None,
    sender_email: Optional[str] = None,
    default_tz: str = "America/New_York",
) -> list[CalendarEventDraft]:
    """Create calendar drafts from booking-confirmation emails that omit ICS."""
    subj = subject or ""
    text = _clean_text("\n".join([body_text or "", body_html or ""]))
    haystack = "\n".join([subj, sender_email or "", text])
    if not subject_looks_like_invite(haystack):
        return []

    summary = _extract_field_after_label(text, "EVENT NAME")
    when = _extract_field_after_label(text, "WHEN")
    if not summary:
        m = re.search(r"(?im)^\s*What:\s*$\s*\n\s*(.+?)\s*$", text)
        if m:
            summary = m.group(1).strip()
    if not when:
        m = re.search(r"@\s*(20\d{2}-\d{2}-\d{2}\s+\d{1,2}:\d{2}(?::\d{2})?)", subj)
        if m:
            when = m.group(1)
    if not summary or not when:
        return []

    starts_at, ends_at, tz_name = _parse_when_line(when, default_tz)
    if not starts_at or not ends_at:
        return []

    location = _extract_field_after_label(text, "LOCATION")
    if not location:
        link = re.search(r"https?://[^\s<>\"]+", text)
        if link:
            location = link.group(0).rstrip(").,]")

    attendee_matches = re.findall(r"([^\n()]{1,80})\s*\(([^\s()<>]+@[^\s()<>]+)\)", text)
    attendees = [
        {"name": name.strip(" -*\t"), "email": email.lower(), "partstat": "NEEDS-ACTION"}
        for name, email in attendee_matches
    ]
    organizer_email = sender_email.lower() if sender_email and "@" in sender_email else None
    uid_basis = "|".join([summary, starts_at, organizer_email or sender_email or subj])
    uid = f"email-booking-{hashlib.sha1(uid_basis.encode('utf-8')).hexdigest()}@loudmusic.io"
    raw_ics = build_synthetic_ics(
        uid=uid,
        summary=summary,
        starts_at=starts_at,
        ends_at=ends_at,
        timezone_name=tz_name or default_tz,
        description=text[:4000],
        location=location,
        organizer_email=organizer_email,
        attendees=attendees,
    )
    return [CalendarEventDraft(
        ical_uid=uid,
        ical_sequence=0,
        method="PUBLISH",
        status="confirmed",
        summary=summary,
        description=text[:4000],
        location=location,
        organizer_email=organizer_email,
        organizer_name=None,
        attendees=attendees,
        starts_at=starts_at,
        ends_at=ends_at,
        all_day=False,
        timezone=tz_name or default_tz,
        rrule=None,
        raw_ics=raw_ics,
        is_cancelled=False,
    )]


def _sanitize_ics_lines(raw: str) -> str:
    """Line-based fallback: drop METHOD and empty lines, preserve CRLF folding."""
    out: list[str] = []
    for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if not line.strip():
            continue
        if line.upper().startswith("METHOD:"):
            continue
        out.append(line.rstrip())
    if not out:
        raise ValueError("ICS has no content after sanitization")
    body = "\r\n".join(out) + "\r\n"
    return body


def sanitize_ics_for_caldav(raw: str) -> str:
    """Rebuild CalDAV-safe ICS: no METHOD, single VEVENT, no VALARM subcomponents."""
    if not raw or not str(raw).strip():
        raise ValueError("empty ICS")

    text = str(raw)
    try:
        cal = Calendar.from_ical(text.encode("utf-8"))
    except Exception:
        return _sanitize_ics_lines(text)

    vevents = [c for c in cal.walk() if c.name == "VEVENT"]
    if not vevents:
        return _sanitize_ics_lines(text)

    src = vevents[0]
    new_cal = Calendar()
    new_cal.add("version", "2.0")
    new_cal.add("prodid", "-//LOUDmusic Dashboard//Calendar//EN")
    new_cal.add("calscale", "GREGORIAN")

    new_event = Event()
    skip_props = {"method"}
    for key in src.sorted_keys():
        if key.lower() in skip_props:
            continue
        new_event.add(key, src.get(key))

    if not new_event.get("uid"):
        raise ValueError("ICS VEVENT missing UID")
    if not new_event.get("dtstamp"):
        from datetime import datetime, timezone

        new_event.add("dtstamp", datetime.now(timezone.utc))

    new_cal.add_component(new_event)
    sanitized = new_cal.to_ical().decode("utf-8")
    return _sanitize_ics_lines(sanitized)
