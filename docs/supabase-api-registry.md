# LOUDmusic Supabase API Registry

Last verified: 2026-09-10T20:57:58Z

## Project

- Project name: Hermes / LOUDmusic APIs
- Project ref: `hupiguhcsmeucownlbre`
- Base URL: `https://hupiguhcsmeucownlbre.supabase.co`
- Supabase CLI version verified: `2.104.0`
- Repo: `LOUDdevs/loudmusic-supabase-migration`

## Key rule for future work

Do not assume a database table is API-callable just because it exists. Supabase changed defaults in 2026: newly-created tables may not be automatically exposed to Data/GraphQL APIs. For each table/API, verify all of the following:

1. The schema is exposed by Supabase Data API settings.
2. The target role has table grants (`anon`, `authenticated`, or `service_role`).
3. RLS is enabled for exposed tables.
4. RLS policies match the intended public/internal access model.
5. A live smoke test returns the expected status/body.

## Authentication modes

- Public/browser clients: use publishable or legacy anon key only.
- Authenticated users: use user JWT from Supabase Auth.
- Internal agents/server-side jobs: use service role key only from secure server/agent environments.
- Never commit or paste service role/secret keys into docs, frontend code, Telegram, GitHub issues, or logs.

## Data API / REST endpoints

All REST endpoints use this base:

```text
https://hupiguhcsmeucownlbre.supabase.co/rest/v1/<table>
```

Required headers:

```http
apikey: <anon-or-service-key>
Authorization: Bearer <same-key-or-user-jwt>
```

### `public.studios`

- REST endpoint: `/rest/v1/studios`
- Current row count at verification: `16,219`
- RLS: enabled
- Current public policy: `Studios are publicly readable` (`SELECT USING true`)
- Write policies: authenticated insert/update only
- Current smoke status: `200 OK` with `limit=1`
- Primary use: studio directory/search/location data
- Important columns:
  - `id`, `slug`, `name`
  - `address`, `city`, `state`, `zip`, `lat`, `lng`
  - `phone`, `email`, `website`
  - `genres`, `moods`, `amenities`, `equipment`, `photos`, `social_urls`, `contact_data`
  - `enrichment_status`, `search_vector`

Example:

```bash
curl "$SUPABASE_URL/rest/v1/studios?select=id,slug,name,city,state&limit=5" \
  -H "apikey: $SUPABASE_ANON_KEY" \
  -H "Authorization: Bearer $SUPABASE_ANON_KEY"
```

### `public.artist`

- REST endpoint: `/rest/v1/artist`
- Current row count at verification: `77`
- RLS: enabled
- Current public policy: `Artists are publicly readable` (`SELECT USING true`)
- Service policy: service role can upsert artists
- Current smoke status: `200 OK`, populated list
- Primary use: enriched artist records from artist-enrichment pipeline
- Important status note: the artist-enrichment Postgres dump from server `37172` has been imported into Supabase.
- Import source path:
  - `/home/derrick/artist-enrichment-exports/artist_enrichment_export_20260604T002636Z/artists.dump`
- Important columns:
  - `id`, `spotify_id`, `chartmetric_id`, `name`
  - `image_url`, `genres`, `popularity`, `followers`
  - `social_urls`, `career_stage`, `country`, `bio`, `web_url`
  - `full_data`, `contact_data`, `enhanced_at`

Example:

```bash
curl "$SUPABASE_URL/rest/v1/artist?select=id,spotify_id,name&limit=5" \
  -H "apikey: $SUPABASE_ANON_KEY" \
  -H "Authorization: Bearer $SUPABASE_ANON_KEY"
```

### `public.analysis_jobs`

- REST endpoint: `/rest/v1/analysis_jobs`
- Current row count at verification: `0`
- RLS: enabled
- Current policies:
  - `Jobs readable by owner` (`SELECT USING auth.uid() = user_id`)
  - `Jobs insertable by authenticated`
- Current smoke status with anon key: `200 OK`, empty list
- Primary use: queue/status table for audio analysis jobs
- Important columns:
  - `id`, `user_id`, `audio_id`, `track_url`, `spotify_url`
  - `status`, `mood`, `tempo`, `key`, `scale`
  - `energy`, `danceability`, `acousticness`, `valence`, `instrumentalness`, `confidence`
  - `tags`, `raw_results`, `error_message`, `processed_at`

Example:

```bash
curl "$SUPABASE_URL/rest/v1/analysis_jobs?select=id,status&limit=5" \
  -H "apikey: $SUPABASE_ANON_KEY" \
  -H "Authorization: Bearer $SUPABASE_ANON_KEY"
```

## Edge Function APIs

All Edge Function endpoints use this base:

```text
https://hupiguhcsmeucownlbre.supabase.co/functions/v1/<function-slug>
```

Required headers for current smoke tests:

```http
apikey: <anon-key>
Authorization: Bearer <anon-key-or-user-jwt>
```

### `studio-directory`

- Function URL: `/functions/v1/studio-directory`
- Status: deployed and smoke-tested
- Current deployment status: ACTIVE
- Current smoke status: `200 OK` for `/api/studios`
- Routes:
  - `GET /api/studios` — list studios; `limit` defaults to `100` and `offset` defaults to `0`
  - `GET /api/studio/{slug}` — single studio by slug
  - `GET /api/search?q=<query>` — name search; `limit` defaults to `50` and `offset` defaults to `0`
  - `GET /api/nearby?lat=<lat>&lng=<lng>&radius=<radius>&limit=<limit>` — radius-filtered list; `limit` defaults to `50`
  - `GET /api/nearby` returns the first 500 matching studios before the final in-memory limit; it intentionally does not expose offset because offsetting before radius filtering changes the nearest results.

Example:

```bash
curl "$SUPABASE_URL/functions/v1/studio-directory/api/studios" \
  -H "apikey: $SUPABASE_ANON_KEY" \
  -H "Authorization: Bearer $SUPABASE_ANON_KEY"
```

The public list, search, nearby, and single-studio responses use the explicit public-safe field projections shown in the source; `photos`, `contact_data`, and `search_vector` are omitted. Successful public GET responses use `Cache-Control: public, max-age=60, stale-while-revalidate=300`; non-public and error responses use `Cache-Control: no-store`.

### `audio-analysis`

- Function URL: `/functions/v1/audio-analysis`
- Status: deployed and smoke-tested
- Current deployment status: ACTIVE
- Current smoke status: `200 OK` for `/health`
- Routes:
  - `GET /health` — health check; returns `{ "status": "ok", "version": "0.2.0" }`
  - `POST /api/analyze` — creates a pending analysis job for authenticated users or service-role callers; unauthenticated callers receive `401`
  - `POST /api/analyze/spotify` — placeholder; returns `not_implemented`
  - `GET /api/results?job_id=<uuid>` — fetch one analysis job; service role can read any job, users can read their own jobs

Example:

```bash
curl "$SUPABASE_URL/functions/v1/audio-analysis/health" \
  -H "apikey: $SUPABASE_ANON_KEY" \
  -H "Authorization: Bearer $SUPABASE_ANON_KEY"
```

### `artist-enrichment`

- Function URL: `/functions/v1/artist-enrichment`
- Status: deployed and smoke-tested
- Current deployment status: ACTIVE
- Current smoke status: `200 OK` for `/api/artists`, populated list
- Routes:
  - `GET /api/artists` — list artists, currently capped at 100
  - `GET /api/artists/search?q=<query>` — search artists by name
  - `POST /api/artists/enrich` — authenticated/service-role placeholder; returns queued response, external APIs not wired yet
  - `POST /api/artists` — service-role-only direct upsert from enrichment pipeline

Example:

```bash
curl "$SUPABASE_URL/functions/v1/artist-enrichment/api/artists" \
  -H "apikey: $SUPABASE_ANON_KEY" \
  -H "Authorization: Bearer $SUPABASE_SERVICE_ROLE_KEY"
```

The public list and search responses use the explicit fields
`id,spotify_id,chartmetric_id,name,image_url,genres,popularity,followers,
social_urls,career_stage,country,bio,web_url,enhanced_at,created_at,updated_at`;
`full_data` and `contact_data` are intentionally excluded. `limit` defaults to
`100` for `/api/artists` and `50` for search, and `offset` defaults to `0` and
is clamped to `0..10000` for both routes. Successful public GET responses use
`Cache-Control: public, max-age=60, stale-while-revalidate=300`; non-public and
error responses use `Cache-Control: no-store`.

## Verification commands

Use the committed script:

```bash
cd /home/derrick/loudmusic-supabase
python3 scripts/smoke_test_supabase_apis.py
```

The script fetches anon credentials via Supabase CLI when available and does not print secrets.

## Current smoke-test summary

- REST `/studios`: `200 OK`, list returned
- REST `/artist`: `200 OK`, populated list (`77` imported rows)
- REST `/analysis_jobs`: `200 OK`, empty list
- Edge `audio-analysis /health`: `200 OK`
- Edge `audio-analysis /api/analyze`: unauthenticated `401`; service-role create/read/delete flow passes
- Edge `studio-directory /api/studios`: `200 OK`, list returned
- Edge `studio-directory /api/nearby`: `200 OK`, radius-filtered and sorted by `distance_miles`
- Edge `artist-enrichment /api/artists`: `200 OK`, populated list
- Edge `artist-enrichment` write routes: anonymous requests denied; service-role upsert flow passes

## Known gaps / next hardening steps

1. Wire `audio-analysis` to the external audio worker or Supabase queue before treating analysis processing as fully functional.
2. Wire `artist-enrichment` to Chartmetric/Soundcharts/Spotify before treating live enrichment as fully functional.
3. Replace broad table grants with least-privilege grants before public launch.
4. Replace deprecated `auth.role()` policy checks with explicit `TO authenticated` / `TO service_role` policies in a reviewed migration.
5. Add cursor/offset pagination parameters to Edge Function list routes before exposing large lists to production clients.
6. Consider public-safe views for `studios` and `artist` so private/contact-heavy columns are not exposed directly through public REST endpoints.

## WordPress integration (loudapp)

The Fluent Community portal (`LOUDdevs/loudapp`) consumes backends as follows:

| WordPress plugin | Backend | Public hostname | Contract |
|------------------|---------|-----------------|----------|
| `audio-tagging-upload` | LOUDworker FastAPI | `https://analysis-api.loudmusic.io` | `POST /api/audio/analyze` (multipart `file`) |
| `matchering` | LOUDworker mastering | `https://api.loudmusic.io` | `POST /process/` (authenticated WP proxy only) |
| `loudmusic-agent` | Orchestrates multiple | — | REST `loudmusic-agent/v1` + server-side tools |
| `late-wp-plugin-install-2` | Late API | — | REST `late-plugin/v1` |
| Future queue path | Supabase Edge Function | `/functions/v1/audio-analysis` | `POST /api/analyze`, `GET /api/results?job_id=` |

WordPress docs: `loudapp/docs/API.md`, `loudapp/docs/API-GATEWAY.md`

**Auth rule:** Portal users never call LOUDworker or Supabase service role directly. WordPress session + nonce is the auth boundary.
