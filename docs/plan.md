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
- [ ] Commit and push the working integrated app to `main`.

**Done when:** the calculator disguise works and the demo SOS-to-contact flow
and AI advice can be exercised from the UI.

Demo codes for this build: SOS `2580`, cancel `1357`, duress `9999`, and
settings PIN `1234`.

## Milestone 6 — Final 45-minute buffer: fixes, README, demo (45 min)

- [ ] Fix only release-blocking issues; do not add features.
- [ ] Write the README setup steps, environment variables, demo flow, and
      limitations, including that location is sent to Gemini.
- [ ] Run the focused tests and smoke-test the deployed app and `/health`.
- [ ] Prepare the demo sequence and confirm the required service credentials
      or fallback behavior.
- [ ] Commit and push the final working app and documentation to `main`.

**Done when:** tests and deployed smoke checks pass, README and demo are ready,
and the final changes are committed.

## Later

- Check-in timer, heartbeat, and scheduled expiry alerts.
- Repeated location updates, offline alert queue, and retry/deduplication.
- Multi-contact escalation and response rounds.
- Audio recording, upload retries, fingerprint verification, and deletion/
  restore flow.
- Shake, voice, and photo triggers.

These are deferred because they require additional background behavior,
permissions, storage, or delivery paths that do not fit the six-hour limit.