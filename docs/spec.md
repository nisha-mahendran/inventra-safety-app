# SafeSum: build spec

**Tagline:** "Type it, shake it, say it, or let the timer speak for you."
**Installed app name:** Calculator
**Build time:** 12 hours
**Stack:** HTML, CSS, JavaScript, FastAPI, Supabase, Gemini API, Telegram Bot API, Vercel

Items marked *(proposed)* were not covered in the interview. Change any that are wrong.

## 1. Roles and access

- **User** and **Contact** demo accounts, with no full sign-up.
- The server checks every request. A contact sees only incidents shared with them.
- Each contact presses Start on the Telegram bot once to link their chat.
- *(proposed)* Telegram links open the contact page with an expiring token tied to that contact and incident.

## 2. Calculator and codes

- It works as a real calculator.
- *(proposed)* She sets four codes, entered followed by `=`: SOS, cancel, duress and real PIN. All must differ.
- The real PIN opens settings, timer, timeline and deletion.
- **Duress code:** the screen behaves like a normal calculator. The alert continues. It gives no sound, vibration or message.

## 3. Alert flow

1. SOS code: the phone sends the alert to the server at once, marked to fire in **5 seconds**. This way it still fires if the phone is broken in those seconds.
2. Cancel code within 5 seconds: nothing is sent to contacts.
3. Otherwise the first contact gets a Telegram message with location, instructions and an **I'm responding** button.
4. No response in **60 seconds**: alert the next contact.
5. *(proposed)* After the last contact, start again from the first, up to three rounds.
6. She, or a contact after speaking to her, can close the incident. This stops escalation and location sharing. *(proposed)* The timeline records who closed it.

**Delivery status:** queued, accepted by Telegram, responding, no response, failed. "Accepted" does not mean read.

## 4. Check-in timer

- The server stores the deadline. A Supabase scheduled job checks it about every 10 seconds *(proposed)*.
- She confirms with the real PIN *(proposed)*.
- On expiry, contacts are alerted. If the phone has not been in touch recently, the message says she is **unreachable** and gives the last known location and its time.
- A lost signal can therefore cause a false alarm. The setup screen must say so.

## 5. Location and offline

- Location is shared only during an active incident. *(proposed)* Update every 15 seconds while the app is open.
- *(proposed)* While a timer runs, the phone sends a signal without location, so the server knows it is reachable.
- Offline alerts are saved on the phone and sent when the connection returns and the app is open.
- *(proposed)* Each alert has a unique ID, so retries do not create duplicates.

## 6. Audio evidence

- When an alert is sent, recording starts automatically if the app is open and
  microphone access is available. Save a separate recording every **60 seconds**
  until the user or an authorized contact closes the incident as safe; upload
  the final, shorter segment on closure.
- The phone computes a SHA-256 fingerprint for each segment before upload. The
  server stores each recording and fingerprint separately.
- Verification recomputes the fingerprint and reports **unchanged** or **altered**.
- *(proposed)* Send the fingerprint in the contact's Telegram message as a second copy outside the database.
- *(proposed)* A failed upload stays available in the open app and retries.
- A web app cannot record while it is closed, and a locked device or browser
  may suspend recording; microphone permission is required and may show an
  indicator.

## 7. Deletion

- Needs the real PIN.
- The evidence **looks deleted** at once, and is removed after **24 hours**.
- *(proposed)* A hidden "restore" code undoes it within that time.
- Contacts keep access during the 24 hours *(proposed)*.

## 8. Gemini risk assessment (must build)

- **Input:** timer events, location and button presses only. No audio, notes, names or phone numbers. Location is still sensitive, and the README must say it goes to Gemini.
- **Output:** risk level (low, medium, high), reasons and next action.
- **Power:** advises contacts only. It never delays, cancels or reorders an alert.
- The alert is sent first. If Gemini fails, show fixed instructions.

## 9. Build order

| Hours | Work |
|---|---|
| 0–1 | Database, demo access, first deployment, test microphone and location on the demo phone |
| 1–3 | Calculator, codes, 5-second window |
| 3–5 | Telegram, contact page, escalation |
| 5–6 | Check-in timer |
| 6–8 | Recording, tamper check, deletion |
| 8–9 | Location, offline queue |
| 9–10 | Gemini assessment, timeline |
| 10–12 | Tests, README, 90-second video |

**Only if time remains:** shake, then voice code word, then photo. The plan is tight. Until these are built, use the tagline with care, since it promises shake and voice.

## 10. Demo

1. Normal calculation.
2. Secret SOS.
3. First contact ignores it; second responds.
4. Cut and restore the internet.
5. Alter the evidence and show it is caught.
6. Cancel a false alarm.

## 11. Limits to state

- It does not guarantee help, find the offender or make evidence legally valid.
- Audio is lost if the phone is destroyed before upload finishes.
- A web app may not record, share location or send queued alerts when closed or the screen is locked.
- The phone may show a microphone or location indicator, which can reveal the disguise.
- The tamper check detects changes made after fingerprinting. It does not prove who recorded the audio or what happened.
- Someone who knows her real PIN can request deletion.