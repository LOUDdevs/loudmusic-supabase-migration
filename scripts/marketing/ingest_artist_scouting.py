#!/usr/bin/env python3
"""Ingest artist scouting CSV from Hermes into Supabase."""
from __future__ import annotations

import csv
import sys
from datetime import datetime, timezone
from pathlib import Path

from supabase import create_client

from ._common import configure_logging, getenv_required

log = configure_logging("ingest_artist_scouting")

DEFAULT_CSV = Path.home() / "Hermes" / "scouting" / "loudmusic_daily_artist_scouting_latest.csv"

INT_FIELDS = ("spotify_monthly_listeners",)


def _num(val: str | None):
    if val is None or val == "":
        return None
    try:
        return float(val)
    except ValueError:
        return None


def _int(val: str | None):
    n = _num(val)
    return int(n) if n is not None else None


def _ts(val: str | None):
    if val is None or val == "":
        return None
    return val.strip()


def ingest(csv_path: Path) -> int:
    if not csv_path.exists():
        log.warning(f"CSV not found: {csv_path}")
        return 0

    sb = create_client(getenv_required("SUPABASE_URL"), getenv_required("SUPABASE_SERVICE_ROLE_KEY"))

    with csv_path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    run = sb.table("artist_scouting_runs").insert({
        "source_file": str(csv_path),
        "candidate_count": len(rows),
        "ingested_at": datetime.now(timezone.utc).isoformat(),
    }).execute()
    run_id = (run.data or [{}])[0].get("id")

    upserted = 0
    failed = 0
    for row in rows:
        cm_id = (row.get("chartmetric_id") or "").strip()
        name = (row.get("artist") or row.get("artist_name") or "").strip()
        if not cm_id or not name:
            continue
        def _int_or_none(v: str | None):
            if v is None or v == "":
                return None
            try:
                return int(float(v))
            except (TypeError, ValueError):
                return None

        def _json_or_none(v: str | None):
            if v is None or v == "":
                return None
            try:
                import json as _json
                return _json.loads(v)
            except (TypeError, ValueError):
                return None

        payload = {
            "run_id": run_id,
            "chartmetric_id": cm_id,
            "artist_name": name,
            "fit_score": _num(row.get("fit_score")),
            "recommended_action": row.get("recommended_action") or None,
            "independence_class": row.get("independence_class") or None,
            "genres": row.get("genres") or None,
            "country": row.get("country") or None,
            "city": row.get("city") or None,
            "career_stage": row.get("career_stage") or None,
            "spotify_url": row.get("spotify_url") or None,
            "instagram_url": row.get("instagram_url") or None,
            "tiktok_url": row.get("tiktok_url") or None,
            "youtube_url": row.get("youtube_url") or None,
            "soundcloud_url": row.get("soundcloud_url") or None,
            "chartmetric_url": row.get("chartmetric_url") or None,
            "growth_30d_pct": _num(row.get("growth_30d_pct")),
            "spotify_monthly_listeners": _int(row.get("spotify_monthly_listeners")),
            "email": row.get("email") or None,
            "contact_source": row.get("contact_source") or None,
            "instagram_bio": row.get("instagram_bio") or None,
            "contact_enriched_at": _ts(row.get("contact_enriched_at")),
            "contact_platforms": row.get("contact_platforms") or None,
            "linkinbio_cascade_log": _json_or_none(row.get("linkinbio_cascade_log")),
            "social_followers_json": _json_or_none(row.get("social_followers_json")),
            "cm_instagram_followers": _int_or_none(row.get("cm_instagram_followers") or row.get("instagram_followers")),
            "sc_instagram_followers": _int_or_none(row.get("sc_instagram_followers")),
            "cm_youtube_followers": _int_or_none(row.get("cm_youtube_followers") or row.get("youtube_subscribers")),
            "sc_youtube_followers": _int_or_none(row.get("sc_youtube_followers")),
            "cm_tiktok_followers": _int_or_none(row.get("cm_tiktok_followers") or row.get("tiktok_followers")),
            "sc_tiktok_followers": _int_or_none(row.get("sc_tiktok_followers")),
            "cm_soundcloud_followers": _int_or_none(row.get("cm_soundcloud_followers") or row.get("soundcloud_followers")),
            "sc_soundcloud_followers": _int_or_none(row.get("sc_soundcloud_followers")),
            "social_count_discrepancies": row.get("social_count_discrepancies") or None,
            "social_count_discrepancy_json": _json_or_none(row.get("social_count_discrepancy_json")),
            "extra_sources_log": _json_or_none(row.get("extra_sources_log")),
            "extra_emails_found": _int_or_none(row.get("extra_emails_found")),
            "risk_flags": row.get("risk_flags") or None,
            "raw_data": row,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            sb.table("artist_scouting_candidates").upsert(payload, on_conflict="chartmetric_id").execute()
            upserted += 1
        except Exception as e:
            failed += 1
            log.error(f"upsert failed for chartmetric_id={cm_id}: {e}")

    if failed:
        log.error(f"ingest completed with {failed} failed row(s)")
        raise RuntimeError(f"{failed} scouting candidate upsert(s) failed")

    log.info(f"upserted {upserted} scouting candidates from {csv_path.name}")
    _sync_scouting_to_crm()
    return upserted


def _sync_scouting_to_crm() -> None:
    """Create CRM contacts/artists for scouting rows not yet linked."""
    import subprocess

    dashboard = Path("/home/derrick/marketing-dashboard")
    script = dashboard / "scripts" / "sync-scouting-crm.ts"
    if not script.exists():
        log.warning(f"CRM sync script missing: {script}")
        return

    result = subprocess.run(
        ["npx", "--yes", "tsx", str(script)],
        cwd=str(dashboard),
        capture_output=True,
        text=True,
    )
    tail = ((result.stdout or "") + (result.stderr or "")).strip()
    if result.returncode != 0:
        log.error(f"scouting CRM sync failed (exit {result.returncode}): {tail[-2000:]}")
        raise RuntimeError("scouting CRM sync failed")
    log.info(f"scouting CRM sync ok: {tail[-500:]}")


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--csv", type=Path, default=DEFAULT_CSV)
    args = parser.parse_args()
    try:
        ingest(args.csv)
        return 0
    except Exception as e:
        log.exception(f"ingest failed: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
