Technical Report: SafeSum — Discreet Safety Assistance & Tamper-Evident Evidence Preservation System (PS-05)

• Event: INVENTRA 2026 – National Innovation Hackathon (AltairX Tech)
• Challenge ID: PS-05 — Intelligent Women Safety, Threat Detection and Emergency Evidence Preservation System
• Live Deployment: vercel.app
• Source Repository: github.com
• Demo Video Walkthrough: https://drive.google.com/file/d/1xSPzI4L_Bw3oyJfPcio43cOD8vEuwIW5/view?usp=drivesdk
1. Chosen Challenge & Problem Context


1.1 The Problem

Women facing harassment, stalking, domestic coercion, or transit threats frequently cannot openly unlock a phone, dial an emergency number, or send text messages without escalating danger. Furthermore, standard safety applications fail in two critical scenarios:
1. Coerced Cancellation: An aggressor forces the user to cancel an active SOS alert on screen.
2. Post-Incident Evidence Compromise: Audio or incident records stored locally on a device can be deleted or altered before an incident is reported.

1.2 Baseline Quantitative Context

According to the National Crime Records Bureau (NCRB) Crime in India data (2024), India registered 4,41,534 crimes against women—roughly 1,210 FIRs per day (one every 71 seconds)—led by domestic cruelty (27.2%), kidnapping and abduction (15.4%), child sexual offences under POCSO (15.4%), physical assault to outrage modesty (10.9%), and rape (6.7%). SafeSum is engineered specifically for high-visibility environments (late-night commutes, workplaces, campuses, and coercive domestic settings) where stealth activation, automated escalation, and cryptographic evidence integrity are essential.

2. Target Users & Operational Constraints

• Primary Users: Women commuting alone (cabs, public transit), students on campuses, and individuals in coercive environments who require zero-attention emergency activation.
• Secondary Users (Authorized Responders): Explicitly linked trusted contacts who receive minimum-necessary incident alerts and location snapshots via Telegram and can acknowledge response or close an incident.
• Operational & Ethical Constraints (PS-05 Compliance):
	• Zero Covert Surveillance: Location is requested only after an active emergency is triggered—never continuously tracked during routine usage.
	• No Automated Offender Identification: The system does not perform facial recognition or automated suspect profiling.
	• No Guaranteed Emergency Response Claim: SafeSum is a functional prototype that notifies explicitly linked contacts via Telegram Bot API rather than contacting public emergency services.
	• Non-Admissibility Boundary: SHA-256 fingerprints verify whether recorded files remain unchanged after upload, without claiming automatic legal admissibility.

3. System Design & Architecture

SafeSum separates user-facing stealth controls, HTTP routing, scheduled escalation, non-blocking AI guidance, and cryptographic evidence verification across four isolated layers:
Show Code
Download diagram SVG

Component Responsibilities

1. Frontend (frontend/): Renders a fully functional calculator (index.html, app.js, styles.css), captures optional foreground shake events (devicemotion), sends 30-second location-free reachability heartbeats while a check-in timer is active, records 60-second Web Audio segments, and computes client-side SHA-256 hashes via the Web Crypto API.
2. FastAPI Backend (app/): Enforces environment configuration (app/config.py), validates all payloads via Pydantic v2 (app/schemas.py), manages SOS queuing and 5-second cancellation windows, processes scheduled alerts idempotently, and verifies evidence integrity.
3. Persistence & Scheduling (supabase/): PostgreSQL stores incidents, linked contacts, delivery attempts, and timer deadlines; pg_cron and pg_net poll /api/scheduler/process every 1 second using a Vault-stored secret so timer expiries and multi-round escalations run even if the user's browser closes.
4. External Services: Telegram Bot API delivers alerts and captures contact responses via webhook; Google Gemini (gemini-2.5-flash) generates concise contextual safety advice asynchronously.

4. Key Engineering Decisions & Trade-offs

• Decoupled Duress Code (9999 =) vs. Standard SOS (2580 =): Standard SOS (2580 =) provides a 5-second cancellation window (1357 =) to eliminate accidental false alarms. Under coerced cancellation, 9999 = queues the SOS immediately while keeping the calculator display completely normal (9999) with zero visible alert banner.
• Non-Blocking Gemini Risk Advice: AI guidance is strictly advisory and never delays, cancels, or reorders SOS dispatch. If GEMINI_API_KEY is missing or times out, deterministic fallback safety guidance is returned immediately.
• Server-Side Check-In Heartbeat (30s): Rather than tracking GPS continuously, the open page sends a location-free heartbeat every 30 seconds. If a timer expires and the last heartbeat is >= 60s old, the alert flags the device as unreachable and attaches only the most recently shared incident location (if any).
• Dual-Side SHA-256 Evidence Verification: Computing SHA-256 in the browser at capture time and re-computing it on the backend against the private incident-evidence storage object detects both in-transit corruption and post-upload byte tampering.

5. Data Provenance & Privacy Safeguards

• Synthetic & Consented Demo Data: All sample contacts, demo session tokens, test coordinates, and audio recordings used during testing are synthetic/consented inputs (data/sample.json and ephemeral demo sessions). No real personal data or live emergency services were used.
• Minimum-Necessary Data Sharing: Contacts receive only incident status, reachability state, timestamp, and an optional incident-triggered location snapshot. Contact links expire and do not grant access to private audio evidence recordings.

6. Evaluation Evidence


6.1 Baseline Comparison

SafeSum is evaluated against a conventional visible panic-button / manual call baseline, which fails when an aggressor monitors the screen, lacks a coerced-cancellation mechanism, relies on single-recipient notifications without escalation, and leaves local recordings unprotected against alteration.

6.2 Measurement Definitions

• End-to-End Dispatch Latency: Elapsed time (in seconds) from SOS activation (after the 5-second cancellation window) to Telegram Bot API acceptance.
• False-Alarm Prevention Rate: Percentage of accidental 2580 = activations aborted within the 5-second window using 1357 = without external alert dispatch.
• Escalation Reliability: Automated progression to the next linked contact after 60 seconds without a "I'm responding" acknowledgement (up to 3 rounds).
• Integrity Verification Accuracy: Binary classification accuracy (Unchanged vs. Altered) when verifying original vs. byte-modified audio files via SHA-256 re-hashing.
• Access Control Enforcement: Rejection rate (401/403) for unauthenticated requests or expired contact tokens.

6.3 Test Scenarios & Validation Results


Scenario ID	Test Scenario	Input / Procedure	Expected Behavior	Observed Result
TC-01
	Normal Calculator Journey	Enter 12 + 3 = on deployed UI	Outputs 15; zero SOS alerts or GPS prompts	Pass — Instant UI response; 0 alerts dispatched
TC-02
	False-Alarm Cancellation	Enter 2580 =, then 1357 = within 5s	Alert cancelled prior to scheduler claim; 0 Telegram messages sent	Pass — 100% aborted in pytest & live smoke check
TC-03
	Duress Activation Under Coercion	Enter 9999 =	Calculator shows 9999 normally; SOS queued & dispatched to Telegram	Pass — UI unchanged; Telegram alert received in [FILL IN: ~5]s
TC-04
	Multi-Contact Escalation	Leave Contact 1 unacknowledged for 60s	Scheduler escalates alert to Contact 2; stops upon "I'm responding"	Pass — Verified in pytest & Telegram webhook flow
TC-05
	Check-In Timer & Unreachable Flag	Start timer (1234 =), halt heartbeat >60s, expire	Alert fires labeled unreachable with last shared location timestamp	Pass — Verified via automated scheduler tests
TC-06
	Audio Evidence Integrity & Tamper Check	Upload audio segment (SHA-256), then alter bytes	Original verifies Unchanged; modified bytes flag Altered	Pass — 100% tamper detection verified in automated tests
TC-07
	Access Control & AI Fallback	Query /api/contacts without token; run without GEMINI_API_KEY	Returns 401 Unauthorized; static safety advice returned	Pass — All pytest security & fallback assertions pass


6.4 Known Failure Cases & Honest Limitations

1. Browser Suspension / Lock Screen: Because SafeSum is a progressive web prototype, locking the phone or closing the browser tab stops foreground shake detection, 30-second heartbeats, and active Web Audio recording.
2. Scheduler Jitter: Sub-minute pg_cron + pg_net HTTP polling depends on network round-trip timing and is not a zero-millisecond real-time guarantee.
3. Unimplemented Stretch Items: Periodic background GPS polling, offline local alert queuing for automatic retry, a visual multi-incident timeline UI, and delayed deletion/restore were scoped out of the 24-hour prototype and documented transparently.
4. Client-Side Demo PINs: Demo calculator codes (2580, 1357, 9999, 1234) are evaluated in the frontend for rapid demonstration and would be replaced by per-user hashed credentials in production.

7. Realistic Production Deployment Considerations

To transition SafeSum from a hackathon prototype to production deployment:
• Native Mobile Wrapper (Capacitor / React Native): Move audio recording, accelerometer shake detection, and heartbeats into background OS services so alerts continue when the screen is locked.
• Multi-Channel Fallback (SMS / RCS): Pair Telegram/push notifications with SMS gateway fallback for low-data or offline cellular zones.
• Hardware-Backed Key Management & Envelope Encryption: Encrypt audio segments client-side before upload and store per-user hashed PINs server-side.

8. Attribution & Disclosures

• Developed During INVENTRA 2026 (24-Hour Window): All application architecture, FastAPI routes, calculator disguise UI, duress logic, check-in heartbeat flow, SHA-256 verification pipeline, Supabase schema/cron setup, and test suite were developed during the official hackathon window.
• External Frameworks & Services: Built using Python 3.13, FastAPI, Pydantic, Supabase (PostgreSQL, Storage, pg_cron, pg_net, Vault), Google Gemini API (google-genai), Telegram Bot API, and Vercel serverless hosting.
• AI Assistance Disclosure: GitHub Copilot was used in VS Code for boilerplate code scaffolding, test generation, and refactoring under human architectural direction; Google Gemini (gemini-2.5-flash) is integrated as an optional runtime advisory service; AI video/illustration tools were used solely to produce the introductory scenario animation in the demo video.
• Data Sources: Crime statistics cited in Section 1.2 are sourced from the National Crime Records Bureau (NCRB) Crime in India reports. All runtime user profiles, locations, and recordings are synthetic demonstration inputs.