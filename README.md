# SafeSum

SafeSum is a demo safety app disguised as a calculator. It can queue an SOS,
share a location snapshot with a linked trusted contact, and request optional
Gemini risk advice. It is a prototype, not an emergency service.

Live demo: https://inventra-safety-app.vercel.app/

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
| `TELEGRAM_BOT_TOKEN` | Enables Telegram alert delivery. |
| `TELEGRAM_BOT_USERNAME` | Used to create the contact's Telegram bot invite link. |
| `TELEGRAM_WEBHOOK_SECRET` | Validates Telegram webhook requests. |

Generate a unique `ACCESS_TOKEN_SECRET` for each environment with
`python -c "import secrets; print(secrets.token_urlsafe(32))"`. Set it in the
deployment environment so demo sessions remain verifiable across serverless
instances.

To enable Supabase, apply [`supabase/schema.sql`](./supabase/schema.sql) in the
Supabase SQL editor and set both Supabase variables. Without Supabase, sample
contacts and incidents are loaded from `data/sample.json`; new records are
process-local and are not durable across restarts or serverless instances.

To enable Gemini, provide a server-side API key. The risk-assessment input
allows only timer events, location, and button presses. **A location snapshot
included in the risk request is sent to Gemini when Gemini is configured**, as
well as being shared with the trusted contact and stored with the incident.
Create a key using the [Gemini API quickstart](https://ai.google.dev/gemini-api/docs/quickstart?lang=python).
Do not use real personal data in the demo.

For Telegram delivery, configure all three Telegram variables, set
`APP_BASE_URL` to the deployed app URL, configure the bot webhook at
`<APP_BASE_URL>/api/telegram/webhook` with the same webhook secret, and link
the first-priority contact to the bot before testing an alert. The contact
must open its invite link and press Start. Generate the invite URL with the
demo API (set `$base` to the deployed URL when preparing a deployed demo):

```powershell
$base = "http://127.0.0.1:8000"
$session = Invoke-RestMethod -Method Post -Uri "$base/api/demo/session"
$headers = @{ Authorization = "Bearer $($session.access_token)" }
$contacts = Invoke-RestMethod -Method Get -Uri "$base/api/contacts" -Headers $headers
$invite = Invoke-RestMethod -Method Post -Uri "$base/api/contacts/$($contacts[0].id)/telegram-invite" -Headers $headers
$invite.url
```

Telegram delivery is not simulated when credentials are missing; an alert
queues, then its delivery status becomes failed.

On Vercel, configure these values in the project's environment-variable
settings. Vercel detects the FastAPI app from the Python dependencies and
loads the ASGI `app` entrypoint. See the
[Vercel Python runtime documentation](https://vercel.com/docs/functions/runtimes/python).

## Demo flow

1. Enter `12 + 3 =` to verify normal calculator behavior.
2. For a full contact demo, first configure and link Telegram as described
   above. Enter `2580 =` to queue an SOS; the server waits five seconds before
   dispatch, so entering `1357 =` during that window cancels it.
3. After dispatch, open the contact link from the Telegram message and select
   **I'm responding**. Open Settings with `1234 =` to view contacts and the
   latest incident risk advice.
4. Enter `9999 =` to trigger a duress alert. The calculator continues to show
   the normal result (`9999`) and completion state; the alert is queued without
   changing the visible calculator status.
5. For a credential-free demo, the app still serves the calculator, sample
   contacts, and fallback risk advice. Without Telegram, no contact is
   notified; use the automated tests to verify the mocked delivery flow.

For a live smoke check, run
`curl.exe -sS https://inventra-safety-app.vercel.app/health`; the expected
response is `{"status":"healthy"}`.

## Current limitations

- This demo has no real sign-up. User sessions and contact access are demo
  flows, not a complete account system.
- Only the first enabled contact is notified. Multi-contact escalation,
  check-in timers, and repeated location updates are not implemented.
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
