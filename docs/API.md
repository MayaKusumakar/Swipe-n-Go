# API

Matches the server code in `backend/` on `main` plus the `m1-server-deployment` branch (`backend/api/`).

Base URL:
- Local, in the iOS simulator: `http://localhost:8080`
- Local, on a real iPhone on the same Wi‑Fi: `http://<your Mac's IP>:8080`
- Android emulator: `http://10.0.2.2:8080`
- App Engine: `https://swipe-n-go-app.wl.r.appspot.com` (project `swipe-n-go-app`, deployed 2026-11-16 with `infra/deploy.sh`; HTTPS only, `http://` redirects). Release builds of the iOS app always use this address.

Run locally with built-in sample events and no Google Cloud setup (events posted while it runs are kept in memory and lost on restart):

```
cd backend
python3.13 -m venv .venv && source .venv/bin/activate   # same Python as App Engine (app.yaml)
pip install -r requirements-dev.txt
EVENT_STORE=memory flask --app main run --host 0.0.0.0 --port 8080
python -m pytest        # run the tests
```

Every error, including unknown routes (`404 not_found`), wrong methods (`405 method_not_allowed`) and crashes (`500 internal_error`), uses this format:

```json
{ "error": { "code": "string", "message": "string" } }
```

**Every `/api/*` endpoint needs sign-in** (except `GET /api/auth/config`): send `Authorization: Bearer <token>`, where the token is the Google ID token of a verified **@ucdavis.edu** account. See **Sign-in** below. Without a valid token: `401 unauthenticated`. A real Google account that isn't a verified @ucdavis.edu one: `403 ucdavis_only`. `/health` and `/tasks/*` aren't under `/api` and don't use it.

Try it locally with dev sign-in (no Google setup): start the server with `DEV_SIGN_IN=on` and send `Authorization: Bearer dev:you@ucdavis.edu:Your Name`, e.g.
```
curl -H "Authorization: Bearer dev:maya@ucdavis.edu:Maya" localhost:8080/api/events
```

**Per-user limits** (signed-in `/api/*` requests only). Going over one answers `429 rate_limited` with a `Retry-After` header (seconds) and a message the app can show as is, e.g. `"You're making requests too quickly. Try again in 42 seconds."` Refused requests don't count.

| Limit | Applies to |
|---|---|
| 120 per minute | every `/api/*` request |
| 20 per day | `POST /api/events` |
| 60 per hour | `POST /api/events/<id>/attendees` |
| 5 per minute and 20 per day | `POST /api/planner` |
| 5 per minute and 20 per day | `POST /api/flyers/read` |
| 30 per hour | `PUT /api/events/<id>/cover` |
| 20 per day (plus the experimental package's own 10 per minute) | `POST /api/experimental/events/parse` |

Windows are fixed: each minute, hour, or UTC day (midnight UTC = 4 pm in Davis in winter) starts fresh. Counts are kept in the server's memory (`backend/services/rate_limiter.py`), so a restart or deploy resets them; with `max_instances: 1` they cover the whole app.

---

## Sign-in

Only verified **@ucdavis.edu** Google accounts can use Swipe-n-Go. Free: Google Sign-In costs nothing, and the server checks tokens itself (no Datastore read, no paid API).

How the server checks a token (`backend/services/auth_service.py`), on every request:
- The signature, against Google's public keys (fetched from Google at most once an hour and cached; refetched early only if Google starts using a new key).
- `aud` is one of our OAuth client IDs (`GOOGLE_CLIENT_IDS`, comma-separated), `iss` is Google, and the token hasn't expired.
- `email_verified` is true, `hd` (the Google Workspace domain) is `ucdavis.edu`, and the email ends in exactly `@ucdavis.edu` (so not `@health.ucdavis.edu`, not personal Gmail).

The account id is Google's `sub`. Events store it as `host_id`, and an attendee's `id` is their account id.

**Dev sign-in** (local testing only): with `DEV_SIGN_IN=on`, the server also accepts `dev:<email>:<name>` tokens. The email must still be @ucdavis.edu, and the account id is `dev-<email>`. It is always off on App Engine (`GAE_ENV` set), whatever the setting.

Setup (one person, free, no billing): Google Cloud Console → APIs & Services → OAuth consent screen, then Credentials → Create OAuth client ID → iOS, with bundle ID `com.anantkatiyar.Partner`. Put the client ID in `ios/Partner/Info.plist` (`GoogleClientID`) and in the server's `GOOGLE_CLIENT_IDS`.

### GET /api/auth/config

No sign-in needed. `{"allowed_domain": "ucdavis.edu", "dev_sign_in": false}`. The app uses it to decide whether to show dev sign-in.

### POST /api/auth/sign-in

Called by the app once after signing in. Saves the account (a `User` entity, one write per sign-in) and returns it: `{"id": "1093…", "email": "maya@ucdavis.edu", "name": "Maya Lee", "picture_url": "https://…"}`. Errors: `401`, `403 ucdavis_only`.

### GET /api/auth/me

The signed-in account, same shape plus `display_name`: the profile name if one was set (below), otherwise `null`. `name` is the profile name when set, otherwise the Google name. A newly signed-in device uses `display_name` instead of sending its own, so every device shows the same name.

### PATCH /api/auth/me

Sets the name people see on your events and join requests (the name from the app's profile, which can differ from the Google account name). Body: `{"name": "AK"}`, 1–60 characters; extra spaces are collapsed. Returns the account (with `display_name`). Signing in again keeps it. Events you posted earlier get the new `host_name` too; join requests you already sent keep the old name. Errors: `400 invalid_name`, `401`.

### Saved events

Saved ("for later") events belong to the account, so every device signed in to it shows the same list. Stored as `saved_event_ids` (a list, newest last, at most 500) on the `User` entity.

- `GET /api/me/saved` → `{"event_ids": ["…", …]}`. May include events that were since deleted; the app ignores ids it doesn't have.
- `PUT /api/me/saved/<event_id>` saves it (saving twice is fine) → the new list. `404` if there's no such event.
- `DELETE /api/me/saved/<event_id>` → the new list. Works even if the event is gone.

Code: `backend/api/saved.py`, `repositories/user_repository.py`.

Code: `backend/api/auth.py` (routes and the check before every request), `backend/services/auth_service.py`, `backend/repositories/user_repository.py`.

---

## The Event object

| Field | Type | Notes |
|---|---|---|
| `id` | string | UUID for new events. Seed data uses ids like `seed-001`. |
| `title` | string | 1–120 characters |
| `description` | string | up to 2000 characters, may be `""` |
| `start_time` | string | ISO‑8601 with UTC offset, e.g. `2026-11-06T19:00:00+00:00` |
| `end_time` | string \| null | after `start_time` |
| `location_name` | string \| null | e.g. `"Memorial Union"`. `null` in `GET /api/events` when `location_private` is true |
| `latitude`, `longitude` | number \| null | sent together or not at all. `null` in the list for private locations |
| `category` | string | lowercase word. The app and seed data use these club categories (modeled on UC Davis club types): `sports, outdoors, wellness, cultural, arts, music, academic, career, tech, service, greek, faith, gaming, social`. The app still reads the older names (`run`, `coffee`, `concert`, ...) and maps them to the closest club category. |
| `image_url` | string \| null | always null for now (no uploads yet) |
| `host_id` | string \| null | account id of the host (see **Sign-in**). `null` for sample data |
| `host_name` | string \| null | the host's name from their account. Any `host_name` sent when creating is ignored |
| `address` | string \| null | `null` in the list for private locations |
| `capacity` | integer \| null | 2–500 |
| `attendee_count` | integer | approved attendees, not counting the host. Kept on the event (Datastore has no joins) and updated together with the attendee in one transaction |
| `cost` | string \| null | free text, e.g. `"Free"`, `"$15 cover"` |
| `tags` | string[] | up to 10, each up to 30 characters |
| `level` | string \| null | `anyone`, `beginner`, `intermediate` or `advanced` |
| `requires_approval` | boolean | default `false`. Always `true` when `location_private` is true |
| `location_private` | boolean | default `false`. The location is shared only with the host and approved attendees, through `GET /api/events/<id>/location` |
| `summary` | string \| null | short "what it is / who's going" blurb written by the summaries job (see **Summaries**). `null` until the job has run. Never mentions the location |
| `instagram` | string \| null | the event's or club's Instagram handle, bare and lowercase (`"davisclimbing"`, no `@`). The app links to `instagram.com/<handle>` |

`capacity` counts the host, like the app's "spots left": an event is full when `attendee_count` reaches `capacity - 1`.

Events stored before the optional fields existed return them as `null` / `0` / `[]` / `false`.

---

## GET /health

Checks that the server is up. Doesn't touch the database.

Response `200`:
```json
{ "status": "ok" }
```

## GET /api/events

Upcoming events (`start_time` ≥ now, UTC), soonest first. Used by the swipe deck and map.

Query params:
- `limit`: optional integer 1–50, default 20

Response `200`:
```json
{ "events": [ /* Event objects */ ], "count": 1 }
```
No events: `200 {"events": [], "count": 0}`.

Errors:
- `400 invalid_parameter`: `limit` is not an integer from 1 to 50
- `503 datastore_unavailable`: Datastore unreachable or not configured

Code: `backend/api/events.py` → `services/event_service.py` → `repositories/`.

## GET /api/events/nearby

Upcoming events within a radius, soonest first. For the map and "near me".

Query params:
- `lat`, `lng`: required, the searcher's position
- `radius_miles`: optional, 0.1–25, default 5
- `limit`: optional integer 1–50, default 20

Response `200`: `{"events": [ /* Event objects, each plus "distance_miles" */ ], "count": 2}`.

Events with a private location are **never** returned here, so their position can't be narrowed down by searching from different spots. They still appear in `GET /api/events` with the location hidden. Events without coordinates are left out too.

How it works (Datastore has no geo queries): each event stores a `geohash` of its coordinates. The server picks the geohash cell size that is at least as big as the radius, runs one prefix range query for the cell around the searcher and each of its 8 neighbours (at most 9 queries), then keeps events within the exact distance. No custom Datastore index is needed.

Errors:
- `400 invalid_parameter`: missing or out-of-range `lat`, `lng`, `radius_miles` or `limit`
- `503 datastore_unavailable`

Code: `backend/api/events.py` → `services/event_service.py` (`nearby_events`) → `services/geo.py`.

## GET /api/events/recommended

Events that match the student's interests, best match first. Free: no AI or embedding API is called.

Query params:
- `interests`: required, 1–15 comma-separated words or phrases, each up to 30 characters, e.g. `hiking,coffee`
- `lat`, `lng`, `radius_miles`: optional. With them, candidates are the nearby events (same rules as `/nearby`, so no private locations); without them, the next 50 upcoming events.
- `limit`: optional integer 1–50, default 20

Response `200`: `{"events": [ /* Event objects, each plus "match_score" (0–1) and "distance_miles" (null without a location) */ ], "count": 1}`. Events that don't match at all are left out.

Matching: each text becomes a small vector of related-word groups (e.g. hiking, backpacking, trail, walk and nature are one group) plus its own words, and events are ranked by cosine similarity to the interests. So "hiking, backpacking" matches "Arboretum Sunset Walk". Replace `vectorize` in `services/matching.py` to use real embeddings later.

Errors: `400 invalid_parameter`, `503 datastore_unavailable`.

Code: `backend/api/events.py` → `services/event_service.py` (`recommended_events`) → `services/matching.py`.

## POST /api/events

Creates an event. Used by the iOS app's "Host a plan" screen.

Request body (JSON). Required: `title`, `start_time`, `location_name`, `category`. Everything else in the Event table is optional, except `attendee_count` and `image_url`, which are ignored.
```json
{
  "id": "6f1c2a3e-1b2c-4d5e-8f90-123456789abc",
  "title": "Sunrise Arboretum 5K",
  "description": "Easy pace, coffee after.",
  "start_time": "2026-11-06T14:30:00+00:00",
  "end_time": "2026-11-06T15:15:00+00:00",
  "location_name": "UC Davis Arboretum",
  "latitude": 38.5372,
  "longitude": -121.7531,
  "category": "sports",
  "address": "Garrod Dr, Davis, CA",
  "capacity": 6,
  "cost": "Free",
  "tags": ["Running"],
  "level": "beginner",
  "requires_approval": false
}
```
- `id` is optional. If sent, it must be a UUID, and the event keeps that id. The iOS app sends its own id, so retrying a post never creates a duplicate. Without it, the server makes a UUID.
- `start_time` must be in the future and include a UTC offset.
- Text fields are trimmed.

- `location_private` is optional (`true`/`false`). When `true`, the server also sets `requires_approval` to `true`.
- `instagram` is optional: `"@davisclimbing"`, `"davisclimbing"` or a profile link like `"https://www.instagram.com/davisclimbing/"`. It's stored as the bare lowercase handle. Handles follow Instagram's rules (1–30 letters, digits, `.` and `_`; no leading, trailing or doubled `.`); post and reel links, other sites, and anything else are `400`. `null`, `""` or leaving it out means none. Code: `backend/services/instagram.py`.

Response `201`: the created Event object with its full location. The signed-in user is the host (`host_id`), and `host_name` comes from their account.

Errors:
- `400 invalid_event`: the message names the bad field, e.g. `"capacity must be an integer from 2 to 500"`
- `409 event_exists`: an event with that `id` already exists
- `503 datastore_unavailable`

Code: `backend/api/events.py` (route), `backend/api/event_input.py` (validation), `services/event_service.py`, `repositories/`.

## DELETE /api/events/\<id\>

Host only. Deletes the event, all its attendees (join requests and approved guests), and its cover photo. Response `204` with no body. The app calls it from "Cancel plan".

Errors:
- `403 forbidden`: you're not the host (sample events without a `host_id` can't be deleted)
- `404 not_found`: no such event. The app treats this as already deleted.
- `503 datastore_unavailable`

Everyone who had joined or asked to join is told: a `CancelledEvent` entity (keyed by the event id: title, host name, start time, `cancelled_at`, and the list of their account ids) is left behind and returned by `GET /api/events/cancelled` below. Nothing is left if nobody had joined. Users' saved lists may still contain the id; the app ignores ids it doesn't have.

Code: `backend/api/events.py`, `services/event_service.py` (`delete_event`), `repositories/` (`delete_event`).

## GET /api/events/cancelled

Plans the signed-in user joined or asked to join that the host has since deleted, most recently cancelled first (at most 50). The app checks it on every sync and tells the guest once. Response `200`:
```json
{"events": [{"event_id": "6f1c…", "title": "Pickup Soccer", "host_name": "Avery", "start_time": "2026-12-01T19:00:00+00:00", "cancelled_at": "2026-11-23T18:00:00+00:00"}]}
```
The guest list isn't returned. Errors: `401`, `503 datastore_unavailable`. One Datastore query on a list property (built-in index).

## POST /api/planner

The AI planner behind the app's "I'm free…" screen. The app sends what the student typed, their interests, and the events it can see. Claude (`claude-opus-5-5`, low effort, structured output) reads them and returns picks with a reason for each. The Claude API key stays on the server (`ANTHROPIC_API_KEY`: in `backend/.env` locally; on App Engine it's loaded at startup from the Secret Manager secret `anthropic-api-key` if that exists, see `infra/README.md`). Nothing is stored.

Request body (JSON):
```json
{
  "query": "free tomorrow after 5, want something active, I don't know anyone",
  "now": "2026-11-11T12:00:00-08:00",
  "interests": ["sports", "social"],
  "events": [
    {
      "id": "6f1c2a3e-1b2c-4d5e-8f90-123456789abc",
      "title": "Pickup basketball 3v3",
      "category": "sports",
      "start_time": "2026-11-12T18:00:00-08:00",
      "duration_minutes": 90,
      "location_name": "ARC Courts",
      "distance_miles": 1.1,
      "cost": "Free",
      "level": "intermediate",
      "attendee_count": 3,
      "spots_left": 3,
      "requires_approval": false,
      "tags": ["Casual"]
    }
  ]
}
```
- `query`: 1–300 characters.
- `now`: the student's current time with their UTC offset. It sets their time zone: Claude reads "tonight" and writes times in that zone.
- `interests`: up to 15 strings.
- `events`: up to 80 events with unique ids. `distance_miles`, `cost`, `level`, `attendee_count`, `spots_left`, `requires_approval` and `tags` are optional.

Response `200`:
```json
{
  "understood": "Tomorrow after 5 PM · something active · meet people",
  "window_start": "2026-11-12T17:00:00-08:00",
  "window_end": "2026-11-13T00:00:00-08:00",
  "picks": [
    { "event_id": "6f1c2a3e-1b2c-4d5e-8f90-123456789abc", "reason": "3 people already going, 6 PM at the ARC, a mile away." }
  ],
  "note": "",
  "model": "claude-opus-5-5"
}
```
- `picks`: at most 5, best fit first. Every `event_id` is one of the ids that were sent. The server drops unknown or repeated ids.
- `window_start` / `window_end` may be `null`.
- `note` is `""` unless nothing fit exactly and the search was widened.
- With no events, Claude isn't called: `picks` is `[]` and `note` says why.

Errors:
- `400 invalid_planner_request`: the message names the bad field.
- `503 ai_unavailable`: no API key on the server, key rejected, rate limited, Claude unreachable, or the request was declined. The message is shown to the user, and the app falls back to its on-device planner.

Code: `backend/api/planner.py` (route), `backend/api/planner_input.py` (validation), `backend/services/planner_service.py` (prompt and output checks), `backend/services/claude_call.py` (the Claude call shared with the flyer reader).

## POST /api/flyers/read

Reads a photo of an event flyer with Claude (`claude-opus-5-5`, image input, structured output) and returns the event's details for the host to check in the Host screen. The image is not stored. Needs sign-in like every `/api` route.

Request body (JSON):
```json
{
  "image": "<base64 JPEG or PNG>",
  "media_type": "image/jpeg",
  "now": "2026-11-12T10:00:00-08:00",
  "ocr_text": "FALL CLIMBING SOCIAL\nTHURS 11/14 7-9PM\nARC CLIMBING WALL\nFREE"
}
```
- `image`: up to 5 MB after decoding. The bytes must really be a JPEG or PNG, matching `media_type`. The app sends a JPEG at most 1568 px on its long side, re-encoded on the phone so it carries no location metadata.
- `now`: the host's current time with UTC offset. Flyers often skip the year, so dates are read as the next matching date in that time zone.
- `ocr_text`: optional, up to 4000 characters: the text Apple's on-device recognizer found. It only helps with small print; Claude reads the image itself.
- Requests over 8 MB are refused (`413`).

Response `200`:
```json
{
  "is_event_flyer": true,
  "title": "Fall Climbing Social",
  "start_time": "2026-11-14T19:00:00-08:00",
  "end_time": "2026-11-14T21:00:00-08:00",
  "location_name": "ARC Climbing Wall",
  "address": "ARC, UC Davis",
  "description": "Beginner-friendly climbing night with free gear rental.",
  "cost": "Free",
  "category": "sports",
  "organizer": "Davis Climbing Club",
  "instagram": "davisclimbing",
  "missing": [],
  "model": "claude-opus-5-5"
}
```
- `missing` lists what wasn't on the flyer or wasn't clear: any of `title`, `date`, `time`, `location`, `cost`. The app marks those for the host to fill in. When there's no start time, `date` and `time` are always listed; when only the day was found, `time` is.
- `category` is one of the app's club categories (`sports, outdoors, wellness, cultural, arts, music, academic, career, tech, service, greek, faith, gaming, social`), or `""`.
- `start_time` / `end_time` may be `null`. An end time that isn't after the start is dropped.
- Times always carry a UTC offset. If Claude leaves the offset off, the host's offset from `now` is used. If Claude gives only a day (`2026-11-23`), `start_time` is that day at 12:00 and `time` is added to `missing`; an end given as only a day is dropped. Anything that isn't an ISO-8601 date is `null`.
- `organizer`: the club or group hosting the event, as printed, or `null`. The app adds it to the top of the description ("Hosted by …").
- `instagram`: an Instagram handle printed on the flyer, normalized like the event field, or `null` (also when what Claude read isn't a valid handle). The app fills the event's Instagram field with it.
- Text fields (`title`, `location_name`, `address`, `description`, `cost`, `category`) are `""` when not found, so app builds from before `organizer` was added still decode. The app accepts `null` for any field.
- If the image isn't an event flyer, `is_event_flyer` is `false` and the other fields are empty.

Errors:
- `400 invalid_flyer_request`: bad base64, wrong or mismatched image type, over 5 MB, bad `now`.
- `401`: not signed in.
- `503 ai_unavailable`: same causes as the planner. The app falls back to reading the flyer on the phone and says why.

Code: `backend/api/flyers.py` (route and validation), `backend/services/flyer_service.py` (prompt and output checks), `backend/services/claude_call.py`.

---

## Cover photos

### PUT /api/events/\<id\>/cover

Host only. Body: `{"image": "<base64 JPEG>"}`, at most 900 KB (the app sends a wide 1600 × 900 or a poster 1200 × 1600 cover, re-encoded, so photo location metadata is gone). Returns `{"image_url": "/api/events/<id>/cover?v=<12 hex>"}`; the event's `image_url` becomes that, and `v` changes whenever the picture does. Errors: `400 invalid_cover` (not base64, not a JPEG, too big), `403` (not the host), `404`.

### GET /api/events/\<id\>/cover

The JPEG (`image/jpeg`, `Cache-Control: private, max-age=86400`). Needs sign-in like every other route. `404` if the event has no cover.

Stored as a `Cover` entity keyed by the event id (`data` not indexed), written in the same transaction as the event's `image_url`. Code: `backend/api/events.py`, `services/event_service.py`.

---

## Summaries (internal)

`GET` or `POST /tasks/summarize-stale` rewrites up to 20 stale event summaries and answers `{"summarized": 3}`. Not for the app.

- An event is marked stale when it's created and whenever its `attendee_count` changes. The summary is never written inline.
- On App Engine, `cron.yaml` calls it every 30 minutes. Only App Engine cron (`X-Appengine-Cron`) or Cloud Tasks (`X-AppEngine-QueueName`) may call it there; App Engine strips those headers from outside requests. Anyone else gets `403 forbidden`.
- Locally (no `GAE_ENV`), it can be called from the same machine only: `curl localhost:8080/tasks/summarize-stale`.
- **Free by default:** summaries are built from the event's own fields. Claude writes them only when `AI_SUMMARIES=on` **and** `ANTHROPIC_API_KEY` are both set, which costs money per summary. Any Claude failure falls back to the free version.

Code: `backend/api/tasks.py`, `backend/services/summary_service.py`, `backend/cron.yaml`.

---

## Attendees and private locations

Who you are comes from your sign-in. The host is the account that created the event; an attendee entry belongs to the account it's for. Not allowed: `403 forbidden`. An unknown event or attendee: `404 not_found`. These checks run on the server; the app hiding a button is not the protection.

The Attendee object:

| Field | Type | Notes |
|---|---|---|
| `id` | string | the attendee's account id (one entry per person per event) |
| `name` | string | from their account |
| `status` | string | `pending` or `approved` |

### POST /api/events/\<id\>/attendees

Ask to join, as the signed-in user. No body.

Response `201`: the Attendee. Status is `approved` straight away unless the event has `requires_approval`, in which case it is `pending`. Asking again returns your existing entry with `200`.

Errors: `403 forbidden` (you're the host), `404 not_found`, `409 event_full` (only for events without approval; a request to an approval event is always accepted as `pending`).

### GET /api/events/\<id\>/attendees/me

Your own entry for this event, e.g. to see when the host approved you. `404 not_found` if you haven't asked to join.

### GET /api/events/\<id\>/attendees

Host only. Response `200`: `{"attendees": [ /* Attendee objects, oldest first */ ]}`. Checked-in guests include `"checked_in": true`. An omitted field means the guest has yet to check in. Guests who answered "Did you attend?" (below) also include `"attended": true|false` and `"feedback": "…"|null`; those who haven't answered don't have these fields.

### POST /api/events/\<id\>/attendees/\<attendee_id\>/approve

Host only. Accepts a pending request. Response `200`: the updated Attendee. Approving someone already approved changes nothing.

Errors: `409 event_full` (the request stays `pending`).

### PUT /api/events/\<id\>/attendees/\<attendee_id\>/check-in

Host only. Send `{"checked_in": true}` to mark an approved guest as arrived or `{"checked_in": false}` to undo. Response `200` includes the updated Attendee with its `checked_in` value. Retrying the same value has no additional effect. Check-in leaves RSVP status and capacity unchanged.

### PUT /api/events/\<id\>/attendees/me/attendance

After the event, an approved guest says whether they went, with optional feedback for the host. The app asks once per event ("Did you attend?") when it's opened after the event ends. Body: `{"attended": true, "feedback": "Great night!"}`.
- `attended` (boolean) is required. `feedback` is optional, up to 1000 characters, trimmed; `""` counts as none. Feedback is only kept when `attended` is `true`.
- Answering again replaces the earlier answer. Stored on the guest's Attendee entity (`attended`, `feedback` unindexed, `feedback_at`).

Response `200`: your Attendee object plus `attended` and `feedback`. Errors: `400 invalid_attendance`, `403` (you're not an approved guest, or the event hasn't ended: its `end_time`, or `start_time` if it has none), `404`. The host reads the answers in `GET /api/events/<id>/attendees`; the app shows them on the event's Guest feedback screen once it has ended.

### DELETE /api/events/\<id\>/attendees/\<attendee_id\>

Removes an attendee, or declines a request. Allowed for the host, or for that attendee themselves (leaving). Response `204`, no body. A removed attendee can no longer get a private location. Removing an approved attendee lowers `attendee_count`; declining a pending request doesn't change it.

### GET /api/events/\<id\>/location

The full location: `{"location_name", "address", "latitude", "longitude"}`. Open to anyone for events without a private location. For private ones, only the host or an **approved** attendee gets `200`; everyone else gets `403 forbidden`.

Code: `backend/api/events.py` (routes), `services/event_service.py` (all permission checks), `repositories/` (attendees are stored as child entities of their event).

---

## Group chat

Each event has one group chat for its host and **approved** guests. Pending requests, removed guests and everyone else get `403 forbidden`, for reading and sending. Unknown event: `404 not_found`. Store down: `503 datastore_unavailable`. Deleting the event deletes its chat.

There's no push: the app polls `GET …/messages?after=<newest id it has>` (for example on each sync and every few seconds while the chat is open).

The Message object:

| Field | Type | Notes |
|---|---|---|
| `id` | string | `"<13-digit Unix ms>-<8 hex>"`, e.g. `"1764072000000-9f3a1c2e"`. Ids sort in time order; use the newest one as `after` |
| `sender_id` | string | the sender's account id (compare with your own to tell your messages apart) |
| `sender_name` | string | the sender's profile name when they sent it |
| `text` | string | 1–2000 characters, trimmed |
| `created_at` | string | ISO-8601 with milliseconds and UTC offset (`"2026-11-25T12:00:00.123+00:00"`), from the server clock |
| `client_id` | string \| null | the id the app sent, if any |
| `kind` | string | `"text"`, or `"system"` for a line the server adds itself (below) |

The server adds a `system` message when someone joins (approved straight away, or when the host approves the request): `"Maya joined the plan"`; when an approved guest leaves: `"Maya left the plan"`; and when the host removes one: `"Maya was removed from the plan"`. Requests that were never approved add nothing. The text uses the person's first name; `sender_id` and `sender_name` are that person's, and `client_id` is `null`. These lines don't count toward the rate limit and can't be sent through `POST` (a `kind` in the body is ignored). If storing the line fails, the join or leave still happens and only the line is missing.

### POST /api/events/\<id\>/messages

Body: `{"text": "See you at 7!", "client_id": "6F1C2A90-…"}`. `client_id` is optional (1–64 letters, digits and `-`; the app's message UUID fits). Sending the same `client_id` again in the same chat returns the first message with `200` instead of storing a copy, so a send can be retried safely.

Response `201`: the Message. Errors: `400 invalid_message` (missing, empty or too-long `text`, bad `client_id`), `403`, `404`, `429 rate_limited` (30 a minute, 1000 a day per account).

### GET /api/events/\<id\>/messages

Query: `after` (optional, a message id): only messages after it. Without it, from the start of the chat. `limit` (optional, 1–100, default 50).

Response `200`, oldest first:
```json
{"messages": [{"id": "1764072000000-9f3a1c2e", "sender_id": "1084…", "sender_name": "Maya", "text": "I'll bring snacks", "created_at": "2026-11-25T12:00:00.000+00:00", "client_id": null, "kind": "text"}], "has_more": false}
```
When `has_more` is `true`, ask again with `after` set to the last id returned. Errors: `400 invalid_parameter` (bad `after` or `limit`), `403`, `404`.

Storage: `Message` entities are children of their Event, keyed by `id`, so "after this id" is a key-range query on Datastore's built-in index (no `index.yaml`). `text` and `sender_name` are unindexed. Each send is 1 write plus 2–3 reads (event, your attendee entry, your profile name); each poll is 2 reads plus the query.

Code: `backend/api/events.py` (routes and validation), `services/event_service.py` (`post_message`, `list_messages`, membership check), `repositories/` (`add_message`, `list_messages`).

---

## Push notifications

Real iPhone notifications, also when the app is closed, through Apple's push service (APNs). The server sends one when:
- someone writes in a plan's group chat: to the host and approved guests, except the sender (title: the plan, body: `"Maya: See you at 7!"`). Join and leave lines don't push, and resending a message with the same `client_id` doesn't push twice.
- a new event is posted: to accounts whose interests include its category, except the host (title: `"New Club Sports event"`, body: `"Pickup soccer · Sat, Dec 6 at 7:00 PM"`, Davis time). At most 300 accounts per event.

Next to the alert the payload has `"type": "message" | "event"` and `"event_id"`, so the app opens that chat or event when the notification is tapped.

Push is off unless the server has an APNs key (`APNS_AUTH_KEY` and `APNS_KEY_ID`, see `infra/README.md`). Without one the endpoints below still save everything and answer `push_enabled: false`. Sending is best effort: a failed push is logged and never fails the message or event. Tokens APNs says are no longer valid (`410`, `BadDeviceToken`, `Unregistered`) are deleted.

### PUT /api/me/devices/\<token\>

Registers this phone for the signed-in account. `token` is the APNs device token in hex. Body: `{"environment": "production"}` (TestFlight and App Store builds) or `"sandbox"` (builds run from Xcode); default `"production"`. A phone that signs in to another account moves to that account.

Response `200`: `{"token": "…", "environment": "production", "push_enabled": true}`. Errors: `400 invalid_device`.

### DELETE /api/me/devices/\<token\>

This phone stops getting the account's pushes (signing out, or notifications turned off in the app). Only removes a phone registered to the signed-in account. Response `200`: `{"removed": true | false}`.

### PUT /api/me/interests

Body: `{"interests": ["sports", "tech"]}`: the categories from the app's profile, up to 20 lowercase names. Replaces the saved list and is kept across sign-ins. Response `200`: `{"interests": [...]}`. Errors: `400 invalid_interests`.

Storage: `Device` entities keyed by token (`user_id`, `environment`, `updated_at`; looking up an account's phones is a query on `user_id`). Interests are a list property on `User`, indexed, so "who picked sports" is one keys-only query. Code: `backend/api/notifications.py`, `services/push_service.py`, `repositories/device_repository.py`.

## Experimental (off by default, not part of the stable API)

These routes **don't exist** unless the server is started with the `EXPERIMENTS` variable naming them (comma-separated). With it unset, which is the default and how `app.yaml` deploys, they answer `404 not_found` like any unknown route. Clients shouldn't depend on them until the team moves them into the sections above. Code: `backend/experimental/`, tests: `backend/tests/test_experimental.py`.

```
EXPERIMENTS=event_parse,status DEV_SIGN_IN=on EVENT_STORE=memory flask --app main run --port 8080
```

Both need sign-in like every `/api` route.

### POST /api/experimental/events/parse  (`EXPERIMENTS=event_parse`)

The typed-text counterpart of `POST /api/flyers/read`: Claude turns a short description into event details for the host to check. Nothing is posted. Costs money per call once `ANTHROPIC_API_KEY` is set.

Request: `{"text": "pickup soccer sat 3-5pm at the ARC fields, free", "now": "2026-11-12T10:00:00-08:00"}`
- `text`: 1 to 1000 characters.
- `now`: the host's current time with UTC offset; "saturday" means the next Saturday in that time zone.

Response `200`: the same fields and rules as `POST /api/flyers/read`, except that `is_event_flyer` is called `is_event`.

Errors: `400 invalid_parse_request`, `429 rate_limited` (more than 10 a minute per user), `503 ai_unavailable` (no API key, Claude busy or refused).

### GET /api/experimental/status  (`EXPERIMENTS=status`)

Server health for the team. Free: one small Datastore read, and Claude is never called. At most 30 a minute per user.

```json
{
  "status": "ok",
  "checked_at": "2026-11-12T18:00:00+00:00",
  "environment": "local",
  "datastore": {"ok": true},
  "ai": {"configured": false, "model": "claude-opus-5-5", "summaries": "template"},
  "experiments": ["status"]
}
```
`status` is `"degraded"` and `datastore` is `{"ok": false, "error": "<exception name>"}` when the store can't be reached.

---

Not built yet: deleting your account (the App Store requires it), editing and deleting events, users' live locations, chats and saved events on the server, image uploads, category and date filters, pagination, rate limiting, Cloud Tasks (cron only for now).
