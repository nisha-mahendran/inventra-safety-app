# Six-hour build checklist

Total: 6 hours. The final 45 minutes are reserved for bug fixes, README,
demo preparation, and buffer—not new features.

## Milestone 1 — Deployed skeleton (45 min)

- [x] Create the smallest FastAPI app and serve the frontend shell.
- [x] Add `GET /health`; verify it returns HTTP 200 and a simple healthy response.
- [x] Add a smoke test for `/health`.
- [x] Deploy to Vercel; verify the deployed `/health` endpoint and app page.
- [x] Commit and push the working skeleton to `main`.

**Done when:** the app is deployed, `/health` passes locally and on Vercel, and the milestone is committed.

## Milestone 2 — Core AI flow end to end (75 min)

- [x] Add validated request/response schemas for the permitted risk inputs:
      timer events, location, and button presses only.
- [x] Implement the backend Gemini call using structured JSON output:
      risk level, reasons, and next action.
- [x] Add an endpoint that accepts a demo incident, records/queues the alert
      before requesting risk advice, and returns both results.
- [x] Show the result in a minimal frontend test view; keep Gemini credentials
      on the backend.
- [x] Test structured output, excluded sensitive fields, and fixed-instruction
      fallback when Gemini is unavailable.
- [x] Commit and push the working AI flow to `main`.

**Done when:** a demo incident reaches the backend, the alert step precedes
risk assessment, and the UI shows Gemini advice or the documented fallback.

The alert queue is process-local for this milestone; Milestone 3 adds
Supabase persistence.

## Milestone 3 — Supabase and demo fallback (60 min)

- [x] Add the minimal incident, event, and contact records needed for the MVP.
- [x] Implement Supabase reads/writes in the service layer, not in HTTP routes.
- [x] Load realistic demo data when Supabase is not configured.
- [x] Test persistence with mocked Supabase and verify the unconfigured demo
      path still works.
- [x] Commit and push the working database-backed flow to `main`.

**Done when:** an incident can be stored and retrieved, and the demo remains
usable without Supabase credentials.
Apply `supabase/schema.sql` in the Supabase SQL editor and set
`SUPABASE_URL` plus `SUPABASE_SERVICE_ROLE_KEY` to enable database storage.

## Milestone 4 — Demo access and basic alert delivery (60 min)

- [x] Implement the two demo roles and enforce server-side access checks.
- [x] Use a contact-specific expiring link; do not build full sign-up.
- [x] Implement the five-second SOS/cancel window and one-contact alert path.
- [x] Send the basic Telegram alert with the incident location and response
      action; keep a mock sender for automated tests.
- [x] Test that unauthorized contacts cannot view an incident and cancellation
      prevents contact notification.
- [x] Commit and push the working access and alert flow to `main`.

**Done when:** the demo user can raise or cancel an alert, and only its linked
contact can view/respond to it.
Set `APP_BASE_URL`, `ACCESS_TOKEN_SECRET`, `TELEGRAM_BOT_TOKEN`,
`TELEGRAM_BOT_USERNAME`, and `TELEGRAM_WEBHOOK_SECRET`; configure the Telegram
webhook at `/api/telegram/webhook` with the same webhook secret. Re-apply
`supabase/schema.sql` to add the access-link tables and demo contacts.

## Milestone 5 — Disguised safety UI (75 min)

- [x] Build the calculator interface and verify normal calculations work.
- [x] Add the demo SOS, cancel, duress, and real-PIN flows; keep the duress
      screen visually normal and do not expose a visible alert.
- [x] Request a location snapshot only for an active incident; show a clear
      error if location permission is unavailable.
- [x] Connect the UI to the incident, contact, and risk endpoints; provide
      loading and error states.
- [x] Test normal calculation, each code flow, and the active-incident
      location behavior.
- [x] Commit and push the working integrated app to `main`.

**Done when:** the calculator disguise works and the demo SOS-to-contact flow
and AI advice can be exercised from the UI.

Demo codes for this build: SOS `2580`, cancel `1357`, duress `9999`, and
settings PIN `1234`.

## Milestone 6 — Final 45-minute buffer: fixes, README, demo (45 min)

- [x] Fix only release-blocking issues; do not add features.
- [x] Write the README setup steps, environment variables, demo flow, and
      limitations, including that location is sent to Gemini.
- [x] Run the focused tests and smoke-test the deployed app and `/health`.
- [x] Prepare the demo sequence and confirm the required service credentials
      or fallback behavior.
- [x] Commit and push the final working app and documentation to `main`.

**Done when:** tests and deployed smoke checks pass, README and demo are ready,
and the final changes are committed.

## Later — remaining milestones (estimated 12 hours)

### Milestone 7 — Vercel-safe state and scheduled SOS dispatch (2 hours)

**Starting state:** The deployed `GET /health` and `GET /` returned HTTP 200.
At the start of this milestone, the 20 local tests mocked integrations and
did not exercise multiple Vercel instances or function shutdown. SOS dispatch
waited five seconds in a FastAPI background task; demo state was process-local
without Supabase, and the signing secret was process-local without
`ACCESS_TOKEN_SECRET`.

**Current code status:** The alert stores a server-side due time and is
processed by the authenticated scheduler endpoint with a conditional
Supabase claim. All 25 local tests pass. Production `/` and `/health` return
HTTP 200, and the scheduler rejects unauthenticated calls. Missing
`service_role` table privileges were fixed in the schema and applied to
Supabase. The one-second Cron job is active and returns HTTP 200.

In one controlled deployed test, the incident was queued at
`2026-12-24 04:30:40.920 UTC`, with a persisted deadline of
`04:30:45.920 UTC`. Cron started the dispatching request at
`04:30:46.976 UTC`; its HTTP response reported `{"processed":1}` at
`04:30:47.301 UTC` (1.381 seconds after the deadline). The API first exposed
the accepted `delivered` status at `04:30:52.894 UTC` (6.974 seconds after
the deadline, including polling/HTTP observation delay). This is one observed
run, not a delivery guarantee. The incident was claimed once; later polls
reported zero processed items.

- **Tasks**
  - [x] Require stable `ACCESS_TOKEN_SECRET` and Supabase persistence for deployed
    state-changing safety flows; keep the in-memory fallback for local demos
    only and make its non-durable status explicit.
  - [x] Replace the sleeping background task with a due-time record and an
    idempotent, secret-protected endpoint that processes due work from
    Supabase. Check the secret with constant-time comparison and atomically
    claim each incident before sending.
  - [x] Configure Supabase Cron to call the endpoint; do not depend on a phone
    timer, a Vercel process staying warm, or FastAPI memory.
  - [x] Keep the five-second cancellation cutoff server-side and document a
    Supabase Cron poll at one-second intervals, which current Supabase Cron
    documentation supports.
  - [x] Measure deployed scheduler/HTTP jitter and state the observed
    delivery timing; do not claim zero-delay dispatch.
- **Automated checks**
  - [x] Test scheduler authentication, due-only processing, atomic claims,
    repeated invocations, and deployed configuration guards.
- **Estimate:** 2 hours.
- **Done when:** a queued incident survives separate Vercel invocations, can
  be cancelled only before its persisted deadline, and is sent at most once
  by a scheduled invocation shortly after the five-second deadline without
  the phone remaining open.
- **Tests:** reject missing/wrong scheduler secrets; process only due,
  uncancelled incidents; prove repeated/concurrent scheduler calls do not
  duplicate a Telegram send; verify state across fresh app instances; smoke
  test the deployed health, app page, authenticated scheduler, and an alert.
- **Manual setup:** configure `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`,
  `ACCESS_TOKEN_SECRET`, `APP_BASE_URL`, and a new `SCHEDULER_SECRET` in
  Vercel; apply the updated SQL; enable Supabase `pg_cron` and `pg_net`, store
  the endpoint URL and scheduler secret in Supabase Vault, and create a
  one-second `net.http_post` job using the cadence supported by the project.
  Keep the existing Telegram token, username, webhook secret, and bot webhook
  configured.

### Milestone 8 — Multi-contact escalation and incident closure (2 hours)

- **Tasks**
  - [x] Track each contact attempt and its delivery state; send to the next
    enabled, linked contact after 60 seconds without a response, for up to
    three rounds.
  - [x] Record Telegram acceptance separately from a contact response; show
    queued, accepted, responding, no response, and failed states. Do not call
    Telegram acceptance a read receipt.
  - [x] Make “I'm responding” stop further escalation. Let the user or an
    authorized contact close the incident; record who closed it and stop
    escalation and location sharing.
  - [x] Extend the Milestone 7 scheduled endpoint for due escalation work.
- **Current code status:** Attempts are persisted in
  `incident_contact_attempts`, and the existing authenticated scheduler
  advances due attempts. Responses and user/contact closure stop later
  escalation; closure records the actor and rejects location updates. The
  contact page and user settings show per-contact delivery states.
- **Validation:** Focused tests cover all three rounds, waiting for the
  response deadline, responses at the escalation boundary, concurrent claims,
  authorized closure, and no dispatch or location updates after closure.
- **Estimate:** 2 hours.
- **Done when:** escalation advances once per 60-second response window,
  stops immediately on response or closure, and the recorded status matches
  Telegram's actual acceptance/response signals.
- **Tests:** mock Telegram acceptance/failure; test each round, exhausted
  contacts, response at the boundary, duplicate scheduler calls, unauthorized
  closure, and no sends or location updates after closure.
- **Manual setup:** apply the updated SQL; set the existing Telegram
  environment variables and webhook; link and test every contact's Telegram
  chat. No additional service beyond the Milestone 7 scheduler.
- **Design assumption:** no contact/escalation screenshot exists in
  `docs/design/`; extend the existing plain contact page and calculator
  settings/status panel, retaining their current colors, typography, and
  spacing rather than introducing a new visual style.

### Milestone 9 — Check-in timer and unreachable alert (1 hour)

- **Tasks**
  - [x] Persist a check-in deadline and last server heartbeat; confirm a check-in
    with the real PIN and record timer events.
  - [x] Process expiries through the Supabase scheduled endpoint. Include the last
    known location and its timestamp, and label the user unreachable only
    when the documented heartbeat threshold has elapsed.
  - [x] Explain during timer setup that a lost signal can cause a false alarm.
- **Estimate:** 1 hour.
- **Done when:** expiry is handled without an open phone or warm FastAPI
  process, and the alert accurately distinguishes reachable from
  unreachable while showing the age of any location.
- **Tests:** check-in before/after deadline, missed timer, stale/fresh
  heartbeat, missing/stale location, duplicate expiry processing, and
  unauthenticated scheduler calls.
- **Manual setup:** apply the timer/heartbeat SQL changes and retain the
  Milestone 7 Supabase Cron job and Vercel secrets.
- **Design assumption:** no timer screenshot exists in `docs/design/`; put
  timer controls and the false-alarm warning in the existing settings panel,
  using its current panel and status-message styles.
- **Current code status:** Timer deadlines and check-in events use an atomic
  Supabase state update; the authenticated scheduler atomically creates one
  alert on expiry. Location-free heartbeats run every 30 seconds while the
  page is open, with a 60-second unreachable threshold. The local demo uses
  process-local state. The updated SQL still needs to be applied to the
  deployed Supabase project before the deployed timer flow can run.
- **Validation:** Focused tests cover authenticated timer controls, repeated
  start rejection, check-in recording, due-only expiry, duplicate expiry,
  fresh/stale heartbeat classification, scheduled alert dispatch, and the
  last-location timestamp.

### Milestone 10 — 60-second audio and tamper check (1.5 hours)

- **Tasks**
  - [x] Start recording automatically when the alert is sent; stop only when
    the incident is closed or cancelled.
  - [x] Save each recording as a separate segment at 60 seconds, upload the
    final partial segment on closure, and compute a SHA-256 fingerprint per
    segment before upload.
  - [x] Store segments and fingerprints as separate private Supabase
    Storage/database records; provide verification for an individual recording.
  - [x] Keep a failed upload in page memory and retry while the app is open; show
    explicit permission, upload, and verification errors.
- **Estimate:** 1.5 hours.
- **Done when:** each segment is stored independently, an uploaded segment can
  be verified as unchanged, a modified segment is reported as altered, and an
  interrupted upload is not reported as saved.
- **Tests:** mocked microphone/storage flows, automatic start after dispatch,
  60-second segmentation and stop on closure, permission denial, retry without
  duplicate evidence, matching/mismatching fingerprints, and contact access
  restrictions.
- **Manual setup:** apply the evidence SQL, which creates the private
  Supabase Storage bucket and evidence table; configure HTTPS on the deployed
  app and test microphone permission on the demo phone. The service-role key
  is backend-only; no client-side storage policy or secret is added.
- **Design assumption:** no recording/evidence screenshot exists in
  `docs/design/`; use the existing settings panel and status styles, and
  assume browser permission indicators remain visible.
- **Current code status:** Once the persisted incident leaves `queued`, the
  open calculator page requests microphone access and records separate
  60-second segments, uploading each with its own fingerprint and recording ID.
  It records a final partial segment when the incident is closed by the user
  or a contact. The page polls incident status to detect dispatch and remote
  closure. Failed uploads remain queued in page memory for retry while the page
  is open. The authenticated verification endpoint re-downloads an individual
  recording and compares its hash. The sample-data fallback keeps audio
  process-local. Contacts have no evidence endpoint. The updated SQL still
  needs to be applied to the deployed Supabase project, and microphone
  permission must be tested on the demo phone.
- **Validation:** Focused tests cover user-only upload access, distinct
  recordings per incident, idempotent retries, mocked private storage, and
  detection of altered bytes. JavaScript syntax and Python tests pass. Browser
  permission, real microphone capture, and behavior when the phone locks still
  need a manual phone check.

### Milestone 11 — Location updates and offline alert queue (2 hours)

- **Tasks**
  - Send location updates every 15 seconds only during an active incident
    while the page is open; send a location-free heartbeat while a check-in
    timer is active.
  - Queue offline alerts in IndexedDB and send them when connectivity returns
    and the app is open. Give each alert a stable unique ID and enforce
    server-side deduplication.
  - Stop location updates and queue processing for closed incidents; display
    the last location time and explicit offline/permission errors.
- **Estimate:** 2 hours.
- **Done when:** reconnecting retries deliver each queued alert once, and
  location/heartbeat behavior is limited to the states above. Do not promise
  background delivery while the browser is closed or the device is offline.
- **Tests:** mocked geolocation and network transitions; repeat submission
  with the same ID; ordering and retry after reconnect; no duplicate incident,
  no location outside an active incident, and no updates after closure.
- **Manual setup:** apply the location/queue SQL and indexes; set the existing
  Supabase variables; use the deployed HTTPS origin and grant location
  permission on the demo phone.
- **Design assumption:** no live-location/offline screenshot exists in
  `docs/design/`; show concise status and timestamp text in the existing
  calculator/settings styles without adding a map.

### Milestone 12 — Incident timeline and delayed PIN deletion (1.5 hours)

- **Tasks**
  - Build a chronological incident timeline for alert, delivery attempts,
    responses, check-ins, location updates, evidence verification, and
    closure; record the actor for consequential actions.
  - Require the real PIN for deletion, immediately hide the incident/evidence,
    and schedule permanent deletion after 24 hours. Support the spec's
    proposed restore code during that window.
  - Perform due deletion through the Supabase scheduled endpoint; keep
    contacts' access during the delay as specified.
  - Do not treat the current hard-coded demo PIN as secure authorization;
    verify a protected PIN representation and never store/log the plaintext.
- **Estimate:** 1.5 hours.
- **Done when:** timeline entries persist in order; deletion is hidden
  immediately, restorable only during the 24-hour window, and permanently
  purged by scheduled work afterward.
- **Tests:** event ordering/actor, unauthorized access, correct/incorrect PIN,
  restore before and rejection after deadline, contacts' access during the
  delay, duplicate purge calls, and evidence removal.
- **Manual setup:** apply timeline/deletion SQL and indexes; retain Supabase
  Cron/Vault setup and configure the demo PIN through the supported setup
  flow.
- **Design assumption:** no timeline/deletion screenshot exists in
  `docs/design/`; render a simple chronological list and confirmation/status
  messages in the existing panel style, with no new navigation pattern.

### Milestone 13 — Shake trigger (optional, 30 minutes)

- **Tasks**
  - [x] Add a foreground-only shake trigger with a configurable sensitivity
    threshold and an unobtrusive enable/disable setting.
  - [x] Request motion permission only when needed; route a trigger through
    the same persisted SOS flow.
- **Estimate:** 30 minutes.
- **Done when:** supported phones can trigger the existing SOS path without
  duplicate incidents, while unsupported browsers fail clearly and the
  calculator remains usable.
- **Tests:** [x] Unit-test threshold, debounce, and duplicate suppression
  (`node --test tests/test_shake.js`); [ ] manually verify permission,
  normal calculator motion, and SOS behavior on the demo phone.
- **Manual setup:** use the HTTPS deployment and grant motion permission if
  the browser requires it; no SQL or new environment variables.
- **Design assumption:** no shake screenshot exists in `docs/design/`; use an
  optional toggle in existing settings and keep the calculator screen
  unchanged.

### Milestone 14 — Final tests, README, and demo rehearsal (1.5 hours)

- **Tasks**
  - Run the full test suite and add focused integration tests for persistence,
    scheduler idempotency, escalation, timer expiry, offline retries,
    evidence verification, deletion, and closure.
  - Update README setup, SQL, Vercel/Supabase secrets and Cron, Telegram
    linking, permission requirements, scheduler latency, and limitations.
  - Rehearse the demo on the deployed Vercel app with the demo phone and
    linked Telegram contacts; verify both success and failure states.
- **Estimate:** 1.5 hours.
- **Done when:** tests pass, the deployed end-to-end flow is rehearsed, setup
  instructions reproduce it, and README claims match verified behavior.
- **Tests:** full `python -m pytest tests`; deployed smoke checks for `/`,
  `/health`, scheduler authentication, SOS/cancel, escalation/response,
  check-in expiry, offline retry, evidence verification, and delayed deletion.
- **Manual setup:** confirm all Vercel variables, Supabase SQL/extensions,
  Vault secrets/Cron schedule, Telegram webhook and linked chats, and phone
  permissions before rehearsal.
- **Design assumption:** no additional screenshots exist in `docs/design/`;
  preserve the existing calculator/contact-page visual language for any
  remaining states.

**If the remaining work does not fit:** cut Milestone 13 (shake) first. Next,
defer Milestone 10 (audio fingerprinting) and Milestone 12 (timeline/deletion)
as complete, clearly documented limitations rather than shipping partial
evidence or deletion behavior. Keep the Vercel-safe dispatch, response
escalation, timer, and offline deduplication work; do not claim unimplemented
features in the tagline or demo.
