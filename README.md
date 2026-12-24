# SafeSum

SafeSum is a demo safety app disguised as a calculator. It can queue an SOS,
share a location snapshot with a linked trusted contact, and request optional
Gemini risk advice. It is a prototype, not an emergency service.

Live demo: https://inventra-safety-app.vercel.app/
demo video: https://drive.google.com/file/d/1xSPzI4L_Bw3oyJfPcio43cOD8vEuwIW5/view?usp=drivesdk

## System Architecture

```mermaid
flowchart TD
  subgraph frontend["Frontend"]
    calculator["Calculator UI<br/>2580 SOS | 1357 Cancel<br/>9999 Duress | 1234 Settings"]
    timer["Check-in Timer<br/>30s heartbeat"]
    recorder["Web Audio Recorder"]
    hasher["Client SHA-256 Hasher"]
    recorder --> hasher
  end

  subgraph backend["FastAPI Backend - app/"]
    routes["API endpoints<br/>Incidents and timers<br/>Evidence upload and verify<br/>Scheduler and Telegram webhook"]
    sos["SOS Queue and Escalation Scheduler"]
    gemini_advisor["Gemini Risk Advisor<br/>advisory after alert dispatch"]
    evidence["Evidence Upload and SHA-256 Verifier"]
    routes --> sos
    routes --> evidence
    sos --> gemini_advisor
  end

  subgraph integrations["External and Persistence"]
    cron["Supabase pg_cron<br/>1s scheduler"]
    postgres[("Supabase PostgreSQL")]
    bucket["Private Storage Bucket"]
    gemini["Google Gemini API"]
    telegram["Telegram Bot API"]
  end

  calculator --> routes
  timer --> routes
  hasher -->|"audio + fingerprint"| routes
  cron -->|"scheduled HTTP request"| routes
  sos <--> postgres
  evidence <--> postgres
  evidence <--> bucket
  gemini_advisor --> gemini
  sos --> telegram
  telegram -->|"webhook updates"| routes
```

## Run locally

1. Use Python 3.13 (the version used for the project tests).
2. From the repository root, create and activate a virtual environment and
   install the development dependencies:

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   python -m pip install -r requirements-dev.txt
   ```

3. Copy `.env.example` to `.env`. Leave optional values blank for the
   credential-free demo, or set the integrations described below.
4. Start the app and open `http://127.0.0.1:8000`:

   ```powershell
   uvicorn app.main:app --reload
   ```

5. Check the local health endpoint:

   ```powershell
   curl.exe -sS http://127.0.0.1:8000/health
   ```

Run the tests with `python -m pytest tests`.

## Environment variables

All settings are read by the backend from `.env` or the deployment
environment. Never put credentials in frontend code or commit `.env`.

| Variable | Purpose |
| --- | --- |
| `GEMINI_API_KEY` | Enables Gemini risk advice. Without it, the app returns fixed fallback advice. |
| `GEMINI_MODEL` | Gemini model name; defaults to `gemini-2.5-flash`. |
| `SUPABASE_URL` | Supabase project URL. Configure together with the service-role key. |
| `SUPABASE_SERVICE_ROLE_KEY` | Backend-only Supabase service-role key. |
| `APP_BASE_URL` | Base URL used to create contact links; defaults to the local address. |
| `ACCESS_TOKEN_SECRET` | Secret used to sign demo user sessions. |
| `SCHEDULER_SECRET` | Secret required by the scheduled due-alert processor. |
| `TELEGRAM_BOT_TOKEN` | Enables Telegram alert delivery. |
| `TELEGRAM_BOT_USERNAME` | Used to create the contact's Telegram bot invite link. |
| `TELEGRAM_WEBHOOK_SECRET` | Validates Telegram webhook requests. |

Generate a unique `ACCESS_TOKEN_SECRET` for each environment with
`python -c "import secrets; print(secrets.token_urlsafe(32))"`. Set it in the
deployment environment so demo sessions remain verifiable across serverless
instances. Generate a separate `SCHEDULER_SECRET` the same way and use that
same value in Vercel and the named Supabase Vault secret.

To enable Supabase, apply [`supabase/schema.sql`](./supabase/schema.sql) in the
Supabase SQL editor and set both Supabase variables. Without Supabase, sample
contacts and incidents are loaded from `data/sample.json`; new records are
process-local, non-durable, and do not get dispatched automatically. This
fallback is for local demos only. On Vercel, state-changing safety flows
require Supabase persistence and a stable `ACCESS_TOKEN_SECRET`; they return
HTTP 503 if either is missing.

### Scheduled SOS delivery

The SOS request stores a five-second cancellation deadline. A scheduled
processor claims due incidents in Supabase before contacting Telegram, so
repeated or concurrent scheduler calls cannot send the same incident twice.
The same authenticated scheduler checks persisted check-in timers and creates
their alert and timer events atomically when due.
For deployed safety flows, configure `SUPABASE_URL`,
`SUPABASE_SERVICE_ROLE_KEY`, `ACCESS_TOKEN_SECRET`, `SCHEDULER_SECRET`, and
`APP_BASE_URL` in Vercel. Apply the SQL schema above and enable `pg_cron` and
`pg_net` in the Supabase Database Extensions page. In Supabase Vault, store
two named secrets:

- `safety_scheduler_url`: `<APP_BASE_URL>/api/scheduler/process`
- `safety_scheduler_secret`: the same value as `SCHEDULER_SECRET`

Create the recurring job in the Supabase SQL editor:

```sql
select cron.schedule(
  'process-due-safety-alerts',
  '1 second',
  $$
  select net.http_post(
    url := (
      select decrypted_secret
      from vault.decrypted_secrets
      where name = 'safety_scheduler_url'
    ),
    headers := jsonb_build_object(
      'Content-Type', 'application/json',
      'X-Scheduler-Secret', (
        select decrypted_secret
        from vault.decrypted_secrets
        where name = 'safety_scheduler_secret'
      )
    ),
    body := '{}'::jsonb,
    timeout_milliseconds := 5000
  );
  $$
);
```

See the official [Supabase Cron](https://supabase.com/docs/guides/cron),
[Cron quickstart](https://supabase.com/docs/guides/cron/quickstart),
[pg_net](https://supabase.com/docs/guides/database/extensions/pg_net), and
[Vault](https://supabase.com/docs/guides/database/vault) documentation.
Supabase documents sub-minute schedules from one to 59 seconds on supported
Postgres versions (15.1.1.61 or later). The one-second poll interval is not a
zero-delay delivery guarantee: measure the actual Cron and HTTP timing in the
deployed project before relying on it.

### Check-in timer

Open Settings with the real PIN (`1234 =` in this demo), choose a duration
from 1 to 1440 minutes, enter the PIN in the timer controls, and start the
timer. Confirm each check-in with the PIN before the displayed deadline; a
confirmation resets the timer to the selected duration. The timer deadline
and check-in events are stored in Supabase, so expiry does not depend on the
phone or a warm Vercel function. The existing Supabase Cron job processes
expiry and starts contact alert delivery.

While the page is open, it sends a location-free heartbeat every 30 seconds.
At expiry, a heartbeat at least 60 seconds old is labeled **unreachable**;
otherwise the alert says the app was recently reachable. A lost signal can
therefore cause a false alarm. The alert includes the most recent location
previously shared during an active incident, if any, with its capture time;
the check-in timer itself does not collect or send location. If no location
has previously been shared, the alert says no location is available. On a
credential-free local demo, timer state is process-local and the scheduled
processor is not automatic.

### Audio evidence

When the alert is sent, the open calculator page automatically requests
microphone access and records separate 60-second audio segments until the
incident is closed as safe by the user or an authorized contact. It uploads
each segment, plus the final partial segment on closure, to the private
`incident-evidence` Supabase Storage bucket. The browser computes a separate
SHA-256 fingerprint for each segment; the backend checks and stores each
fingerprint with its recording ID and metadata. **Verify latest recording**
downloads that private object on the backend, recomputes its hash, and reports
whether it is unchanged or altered. Contact links do not grant access to
recordings.

Apply the updated [`supabase/schema.sql`](./supabase/schema.sql) to create the
private bucket and evidence table. Uploads are limited to 25 MB. On a local
demo without Supabase, evidence is held in process memory only. If upload
fails, the page keeps segments available for retry while it remains open; a
segment is not reported as saved until the backend confirms storage. Use HTTPS
(localhost is also a secure browser context) and grant microphone access on
the demo phone. Browser permission indicators may be visible. This web app
cannot record while closed, and a locked phone or browser may suspend
recording; keep the page open and test on the demo phone. Apply the updated
[`supabase/schema.sql`](./supabase/schema.sql) before enabling deployed
segmented recordings.

To enable Gemini, provide a server-side API key. The risk-assessment input
allows only timer events, location, and button presses. **A location snapshot
included in the risk request is sent to Gemini when Gemini is configured**, as
well as being shared with the trusted contact and stored with the incident.
Create a key using the [Gemini API quickstart](https://ai.google.dev/gemini-api/docs/quickstart?lang=python).
Do not use real personal data in the demo.

For Telegram delivery, configure all three Telegram variables, set
`APP_BASE_URL` to the deployed app URL, configure the bot webhook at
`<APP_BASE_URL>/api/telegram/webhook` with the same webhook secret, and link
each enabled contact to the bot before testing escalation. Each contact must
open a fresh invite link and press Start. Set the webhook using the configured
bot token and webhook secret (PowerShell prompts keep them out of the command
history):

```powershell
$base = "https://inventra-safety-app.vercel.app"
$botToken = Read-Host "TELEGRAM_BOT_TOKEN"
$webhookSecret = Read-Host "TELEGRAM_WEBHOOK_SECRET"
$body = @{
    url = "$base/api/telegram/webhook"
    secret_token = $webhookSecret
} | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "https://api.telegram.org/bot$botToken/setWebhook" `
    -ContentType "application/json" -Body $body
```

Then generate the invite URL with the demo API (set `$base` to the deployed
URL when preparing a deployed demo):

```powershell
$base = "https://inventra-safety-app.vercel.app"
$session = Invoke-RestMethod -Method Post -Uri "$base/api/demo/session"
$headers = @{ Authorization = "Bearer $($session.access_token)" }
$contacts = Invoke-RestMethod -Method Get -Uri "$base/api/contacts" -Headers $headers
foreach ($contact in $contacts | Where-Object { $_.enabled }) {
    $invite = Invoke-RestMethod -Method Post -Uri "$base/api/contacts/$($contact.id)/telegram-invite" -Headers $headers
    Write-Output "$($contact.display_name): $($invite.url)"
}
```

Telegram delivery is not simulated when credentials are missing; an alert
queues, then its delivery status becomes failed.

Telegram acceptance means the bot API accepted a message, not that a contact
read it. If no contact responds within 60 seconds, the scheduler sends the
alert to the next enabled, linked contact, cycling through the contacts for up
to three rounds. A contact response stops further escalation. The user or an
authorized contact can close the incident; closure records the actor and stops
later escalation and location updates.

On Vercel, configure these values in the project's environment-variable
settings and enable Vercel's [system environment
variables](https://vercel.com/docs/environment-variables/system-environment-variables)
so the app can enforce its deployed-storage requirements. Vercel detects the
FastAPI app from the Python dependencies and loads the ASGI `app` entrypoint.
See the [Vercel Python runtime
documentation](https://vercel.com/docs/functions/runtimes/python).

## Demo flow

1. Enter `12 + 3 =` to verify normal calculator behavior.
2. For a full contact demo, first configure Supabase Cron and link Telegram
   as described above. Enter `2580 =` to queue an SOS; entering `1357 =`
   during the five-second cancellation window cancels it. The scheduled
   processor sends due alerts on its next poll.
3. Ignore the first contact alert for 60 seconds to verify that the next
   linked contact receives it. Open that contact link and select
   **I'm responding**; the UI should report a response, and no later rounds
   should be sent. Either that contact or the user can close the incident.
   Open Settings with `1234 =` to view attempt status and risk advice.
4. Enter `9999 =` to trigger a duress alert. The calculator continues to show
   the normal result (`9999`) and completion state; the alert is queued without
   changing the visible calculator status.
5. For a credential-free demo, the app still serves the calculator, sample
   contacts, and fallback risk advice. Without Telegram, no contact is
   notified; use the automated tests to verify the mocked delivery flow.
6. Open Settings with `1234 =`, enter a duration and PIN, then start a
   check-in timer. Confirm it before its deadline, or leave it to expire and
   verify the scheduled contact alert, reachability label, and last-location
   timestamp in the automated tests.
7. During an incident, open Settings, record a short audio clip, verify it,
   and use the tests to confirm that altered bytes are detected.

For a live smoke check, run
`curl.exe -sS https://inventra-safety-app.vercel.app/health`; the expected
response is `{"status":"healthy"}`.

## Current limitations

- This demo has no real sign-up. User sessions and contact access are demo
  flows, not a complete account system.
- Multi-contact escalation is limited to enabled, Telegram-linked contacts
  and three rounds. A Telegram API acceptance is not a read receipt. Check-in
  timers run on the server, but page heartbeats stop when the browser is
  closed, suspended, or offline; a stale signal can cause a false
  unreachable label. The demo PIN is checked in the frontend and is not
  secure authorization.
- SOS delivery depends on Supabase Cron and can arrive after the five-second
  cutoff because scheduler and HTTP timing vary. The local in-memory fallback
  does not run a scheduler and is not durable.
- Location is requested only after an incident is active. A browser may show
  a location permission prompt or system indicator, and a denied permission
  means no location is shared.
- Audio recording, upload, fingerprint verification, deletion/restore, and
  offline alert retry are not implemented.
- A web app may not send alerts or update location while closed or when the
  device is offline. The app cannot guarantee help, identify an offender, or
  make evidence legally valid.
- Risk advice is advisory only. It does not delay, cancel, or reorder an
  alert. If Gemini is unavailable, fixed instructions are returned.
