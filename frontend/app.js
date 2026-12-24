const display = document.querySelector("#display");
const expressionDisplay = document.querySelector("#expression");
const statusMessage = document.querySelector("#status");
const settingsPanel = document.querySelector("#settings-panel");
const contactsStatus = document.querySelector("#contacts-status");
const contactList = document.querySelector("#contact-list");
const incidentStatus = document.querySelector("#incident-status");
const riskAssessment = document.querySelector("#risk-assessment");
const attemptList = document.querySelector("#attempt-list");
const closeIncidentButton = document.querySelector("#close-incident");
const timerDuration = document.querySelector("#timer-duration");
const timerPin = document.querySelector("#timer-pin");
const timerStatus = document.querySelector("#timer-status");
const startTimerButton = document.querySelector("#start-timer");
const confirmTimerButton = document.querySelector("#confirm-timer");
const cancelTimerButton = document.querySelector("#cancel-timer");
const startRecordingButton = document.querySelector("#start-recording");
const stopRecordingButton = document.querySelector("#stop-recording");
const retryEvidenceButton = document.querySelector("#retry-evidence");
const verifyEvidenceButton = document.querySelector("#verify-evidence");
const evidenceStatus = document.querySelector("#evidence-status");
const shakeEnabledInput = document.querySelector("#shake-enabled");
const shakeSensitivityInput = document.querySelector("#shake-sensitivity");
const shakeSensitivityValue = document.querySelector("#shake-sensitivity-value");
const shakeStatus = document.querySelector("#shake-status");

const codes = {
  sos: "2580",
  cancel: "1357",
  duress: "9999",
  pin: "1234",
};

let expression = "0";
let freshResult = false;
let demoToken;
let currentIncidentId;
let currentIncidentEnded = false;
let currentCheckInTimer;
let evidenceRecorder;
let evidenceStopTimeout;
let evidenceStream;
let evidenceChunks = [];
let pendingEvidence;
let savedEvidenceIncidentId;
let shakeEnabled = false;
let shakeDetector;
let shakeConfigurationVersion = 0;
let shakeIncidentPending = false;
let incidentRequestPending = false;

const attemptLabels = {
  sending: "Sending",
  accepted: "Accepted by Telegram",
  responding: "Responding",
  no_response: "No response",
  failed: "Failed",
};

function incidentStatusText(record) {
  const messages = {
    queued: "Alert queued.",
    sending: "Sending an alert to a trusted contact.",
    accepted: "Telegram accepted the alert; a contact response has not been recorded.",
    responding: "A trusted contact is responding.",
    no_response: "No contact responded after the escalation rounds.",
    failed: "Alert delivery failed.",
    cancelled: "Alert cancelled.",
    closed: `Incident closed by ${record.closed_by || "an authorized person"}.`,
  };
  return messages[record.status] || `Alert ${record.status}.`;
}

function renderDisplay(value = expression) {
  display.textContent = value;
  expressionDisplay.textContent =
    value === "0" ? "" : value.replace(/\*/g, "×").replace(/\//g, "÷");
}

function setStatus(message, isError = false) {
  statusMessage.textContent = message;
  statusMessage.dataset.error = String(isError);
}

function setTimerStatus(message, isError = false) {
  timerStatus.textContent = message;
  timerStatus.dataset.error = String(isError);
}

function tokenize(source) {
  const tokens = source.match(/\d*\.?\d+|[+\-*/]/g) ?? [];
  if (tokens.join("") !== source || tokens.length === 0) {
    throw new Error("Enter a valid calculation.");
  }
  return tokens;
}

function calculate(source) {
  const tokens = tokenize(source);
  let position = 0;

  function parseFactor() {
    const token = tokens[position];
    if (token === "+" || token === "-") {
      position += 1;
      const value = parseFactor();
      return token === "-" ? -value : value;
    }
    if (token === undefined || !/^\d*\.?\d+$/.test(token)) {
      throw new Error("Enter a valid calculation.");
    }
    position += 1;
    return Number(token);
  }

  function parseTerm() {
    let value = parseFactor();
    while (tokens[position] === "*" || tokens[position] === "/") {
      const operator = tokens[position];
      position += 1;
      const right = parseFactor();
      value = operator === "*" ? value * right : value / right;
    }
    return value;
  }

  function parseExpression() {
    let value = parseTerm();
    while (tokens[position] === "+" || tokens[position] === "-") {
      const operator = tokens[position];
      position += 1;
      const right = parseTerm();
      value = operator === "+" ? value + right : value - right;
    }
    return value;
  }

  const result = parseExpression();
  if (position !== tokens.length || !Number.isFinite(result)) {
    throw new Error("This calculation is not defined.");
  }
  return Number(result.toPrecision(10)).toString();
}

function appendDigit(digit) {
  if (freshResult) {
    expression = digit === "." ? "0." : digit;
    freshResult = false;
  } else if (digit === ".") {
    const currentNumber = expression.split(/[+\-*/]/).pop() ?? "";
    if (!currentNumber.includes(".")) {
      expression += currentNumber === "" ? "0." : ".";
    }
  } else {
    expression = expression === "0" ? digit : expression + digit;
  }
  renderDisplay();
}

function appendOperator(operator) {
  if (freshResult) {
    freshResult = false;
  }
  if (/[+\-*/]$/.test(expression)) {
    expression = expression.slice(0, -1) + operator;
  } else if (/\d$/.test(expression)) {
    expression += operator;
  }
  renderDisplay();
}

function clearCalculator() {
  expression = "0";
  freshResult = false;
  setStatus("");
  renderDisplay();
}

function backspace() {
  if (freshResult) {
    clearCalculator();
    return;
  }
  expression = expression.slice(0, -1) || "0";
  renderDisplay();
}

function changeSign() {
  if (/[+\-*/]/.test(expression)) {
    return;
  }
  expression = expression.startsWith("-") ? expression.slice(1) : `-${expression}`;
  renderDisplay();
}

function applyPercent() {
  const match = expression.match(/(\d*\.?\d+)$/);
  if (match) {
    expression = expression.slice(0, -match[1].length) + String(Number(match[1]) / 100);
    renderDisplay();
  }
}

async function readError(response) {
  let body;
  try {
    body = await response.json();
  } catch {
    return "The request could not be completed.";
  }
  const detail = body.detail;
  return Array.isArray(detail)
    ? detail.map((issue) => `${issue.loc.join(".")}: ${issue.msg}`).join("; ")
    : typeof detail === "string"
      ? detail
      : "The request could not be completed.";
}

async function getDemoToken() {
  if (demoToken) {
    return demoToken;
  }
  const response = await fetch("/api/demo/session", { method: "POST" });
  if (!response.ok) {
    throw new Error(await readError(response));
  }
  demoToken = (await response.json()).access_token;
  return demoToken;
}

function showLocationError(message, silent = false) {
  if (silent) {
    console.error(`Safety alert location could not be shared${message ? `: ${message}` : "."}`);
    return;
  }
  const detail = message ? ` (${message})` : "";
  setStatus(`Alert queued without location. Allow location access and try again${detail}.`, true);
  incidentStatus.textContent = "Alert queued; location could not be shared.";
}

async function saveLocation(incidentId, token, position, silent = false) {
  if (currentIncidentId !== incidentId) {
    return;
  }
  const response = await fetch(`/api/incidents/${incidentId}/location`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify({
      latitude: position.coords.latitude,
      longitude: position.coords.longitude,
      captured_at: new Date(position.timestamp).toISOString(),
    }),
  });
  if (!response.ok) {
    throw new Error(await readError(response));
  }
  if (!silent) {
    setStatus("Calculation complete.");
    incidentStatus.textContent = "Location shared with trusted contacts.";
  }
}

function requestIncidentLocation(incidentId, token, silent = false) {
  if (!navigator.geolocation) {
    showLocationError("This browser does not support location", silent);
    return;
  }
  if (!silent) {
    setStatus("Calculation complete.");
  }
  navigator.geolocation.getCurrentPosition(
    (position) => {
      if (currentIncidentId !== incidentId) {
        return;
      }
      void saveLocation(incidentId, token, position, silent).catch((error) => {
        showLocationError(error instanceof Error ? error.message : "", silent);
      });
    },
    (error) => showLocationError(error.message, silent),
    { enableHighAccuracy: true, timeout: 10000, maximumAge: 0 },
  );
}

async function refreshIncident(incidentId, token) {
  const response = await fetch(`/api/incidents/${incidentId}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!response.ok) {
    const error = await readError(response);
    setStatus(error, true);
    incidentStatus.textContent = error;
    return;
  }

  const record = await response.json();
  if (incidentId === currentIncidentId) {
    currentIncidentEnded = ["closed", "cancelled"].includes(record.status);
  }
  incidentStatus.textContent = incidentStatusText(record);
  startRecordingButton.disabled = ["closed", "cancelled"].includes(record.status);
  closeIncidentButton.hidden = ["closed", "cancelled"].includes(record.status);
  attemptList.replaceChildren();
  for (const attempt of record.contact_attempts) {
    const item = document.createElement("li");
    const status = attemptLabels[attempt.status] || attempt.status;
    const accepted =
      attempt.accepted_at && attempt.status !== "accepted"
        ? " (Telegram accepted)"
        : "";
    item.textContent =
      `Round ${attempt.round_number}: ${attempt.contact_name} — ` +
      `${status}${accepted}`;
    attemptList.append(item);
  }
  if (record.risk_assessment) {
    const assessment = record.risk_assessment;
    riskAssessment.textContent =
      `Risk: ${assessment.risk_level}. ${assessment.reasons.join(" ")} ` +
      `Next: ${assessment.next_action}`;
  }
}

function setEvidenceStatus(message, isError = false) {
  evidenceStatus.textContent = message;
  evidenceStatus.dataset.error = String(isError);
}

function stopEvidenceStream() {
  if (evidenceStream) {
    for (const track of evidenceStream.getTracks()) {
      track.stop();
    }
    evidenceStream = undefined;
  }
}

function finishEvidenceRecording() {
  if (!evidenceRecorder || evidenceRecorder.state === "inactive") {
    return;
  }
  window.clearTimeout(evidenceStopTimeout);
  evidenceStopTimeout = undefined;
  evidenceRecorder.stop();
}

async function uploadPendingEvidence() {
  if (!pendingEvidence) {
    return;
  }
  retryEvidenceButton.disabled = true;
  setEvidenceStatus("Preparing the recording fingerprint...");
  try {
    const digest = await crypto.subtle.digest(
      "SHA-256",
      await pendingEvidence.blob.arrayBuffer(),
    );
    const fingerprint = Array.from(new Uint8Array(digest), (byte) =>
      byte.toString(16).padStart(2, "0"),
    ).join("");
    const token = await getDemoToken();
    const response = await fetch(
      `/api/incidents/${pendingEvidence.incidentId}/evidence`,
      {
        method: "POST",
        headers: {
          Authorization: `Bearer ${token}`,
          "Content-Type": pendingEvidence.contentType,
          "X-Content-SHA256": fingerprint,
        },
        body: pendingEvidence.blob,
      },
    );
    if (!response.ok) {
      throw new Error(await readError(response));
    }
    savedEvidenceIncidentId = pendingEvidence.incidentId;
    pendingEvidence = undefined;
    retryEvidenceButton.hidden = true;
    verifyEvidenceButton.hidden = false;
    setEvidenceStatus("Recording saved with its SHA-256 fingerprint.");
  } catch (error) {
    retryEvidenceButton.hidden = false;
    setEvidenceStatus(
      error instanceof Error
        ? `${error.message} The recording is still available to retry.`
        : "The recording could not be uploaded. It is still available to retry.",
      true,
    );
  } finally {
    retryEvidenceButton.disabled = false;
    startRecordingButton.disabled = !currentIncidentId || Boolean(pendingEvidence);
  }
}

async function startEvidenceRecording() {
  if (!currentIncidentId) {
    setEvidenceStatus("Start an incident before recording evidence.", true);
    return;
  }
  if (pendingEvidence) {
    setEvidenceStatus("Retry the pending upload before recording again.", true);
    return;
  }
  if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
    setEvidenceStatus("Audio recording is not supported by this browser.", true);
    return;
  }

  startRecordingButton.disabled = true;
  try {
    evidenceStream = await navigator.mediaDevices.getUserMedia({ audio: true });
    const supportedTypes = [
      "audio/webm;codecs=opus",
      "audio/webm",
      "audio/ogg;codecs=opus",
      "audio/mp4",
    ];
    const mimeType = supportedTypes.find((type) =>
      MediaRecorder.isTypeSupported(type),
    );
    evidenceRecorder = mimeType
      ? new MediaRecorder(evidenceStream, { mimeType })
      : new MediaRecorder(evidenceStream);
    evidenceChunks = [];
    let recordingFailed = false;
    const incidentId = currentIncidentId;
    evidenceRecorder.addEventListener("dataavailable", (event) => {
      if (event.data.size > 0) {
        evidenceChunks.push(event.data);
      }
    });
    evidenceRecorder.addEventListener("stop", () => {
      stopEvidenceStream();
      stopRecordingButton.hidden = true;
      if (recordingFailed) {
        evidenceRecorder = undefined;
        evidenceChunks = [];
        startRecordingButton.disabled = !currentIncidentId;
        return;
      }
      const blob = new Blob(evidenceChunks, {
        type: evidenceRecorder.mimeType || evidenceChunks[0]?.type || "audio/webm",
      });
      evidenceRecorder = undefined;
      evidenceChunks = [];
      if (blob.size === 0) {
        setEvidenceStatus("The browser produced an empty recording.", true);
        startRecordingButton.disabled = false;
        return;
      }
      const contentType = blob.type.split(";", 1)[0].toLowerCase();
      pendingEvidence = { blob, contentType, incidentId };
      retryEvidenceButton.hidden = false;
      setEvidenceStatus("Recording complete. Uploading to private storage...");
      void uploadPendingEvidence();
    });
    evidenceRecorder.addEventListener("error", () => {
      recordingFailed = true;
      window.clearTimeout(evidenceStopTimeout);
      evidenceStopTimeout = undefined;
      stopEvidenceStream();
      evidenceRecorder = undefined;
      stopRecordingButton.hidden = true;
      setEvidenceStatus("The browser could not record audio.", true);
    });
    evidenceRecorder.start();
    stopRecordingButton.hidden = false;
    setEvidenceStatus("Recording... it stops automatically after 60 seconds.");
    evidenceStopTimeout = window.setTimeout(finishEvidenceRecording, 60000);
  } catch (error) {
    stopEvidenceStream();
    startRecordingButton.disabled = false;
    setEvidenceStatus(
      error instanceof Error
        ? `Microphone permission or recording failed: ${error.message}`
        : "Microphone permission or recording failed.",
      true,
    );
  }
}

async function verifySavedEvidence() {
  if (!savedEvidenceIncidentId) {
    return;
  }
  verifyEvidenceButton.disabled = true;
  setEvidenceStatus("Verifying the saved recording...");
  try {
    const token = await getDemoToken();
    const response = await fetch(
      `/api/incidents/${savedEvidenceIncidentId}/evidence/verify`,
      {
        method: "POST",
        headers: { Authorization: `Bearer ${token}` },
      },
    );
    if (!response.ok) {
      throw new Error(await readError(response));
    }
    const result = await response.json();
    setEvidenceStatus(
      result.result === "unchanged"
        ? "Verification complete: recording is unchanged."
        : "Verification warning: recording has been altered.",
      result.result === "altered",
    );
  } catch (error) {
    setEvidenceStatus(
      error instanceof Error ? error.message : "The recording could not be verified.",
      true,
    );
  } finally {
    verifyEvidenceButton.disabled = false;
  }
}

function renderCheckInTimer(timer) {
  currentCheckInTimer = timer;
  const active = timer.status === "active";
  const due = active && new Date(timer.deadline).getTime() <= Date.now();
  timerDuration.closest("label").hidden = active;
  startTimerButton.hidden = active;
  confirmTimerButton.hidden = !active || due;
  cancelTimerButton.hidden = !active || due;
  if (active) {
    if (due) {
      setTimerStatus("The deadline passed; the scheduled alert is being processed.");
      return;
    }
    const deadline = new Date(timer.deadline);
    setTimerStatus(`Check-in due by ${deadline.toLocaleString()}.`);
    return;
  }
  if (timer.status === "expired") {
    setTimerStatus("The check-in was missed; the alert is being processed.");
    if (timer.incident_id) {
      currentIncidentId = timer.incident_id;
      currentIncidentEnded = false;
      if (demoToken) {
        void refreshIncident(timer.incident_id, demoToken);
      }
    }
    return;
  }
  setTimerStatus("No active check-in timer.");
}

async function refreshCheckInTimer() {
  const token = await getDemoToken();
  const response = await fetch("/api/check-in-timer", {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!response.ok) {
    throw new Error(await readError(response));
  }
  renderCheckInTimer(await response.json());
  if (
    currentCheckInTimer.status === "active" &&
    new Date(currentCheckInTimer.deadline).getTime() > Date.now()
  ) {
    await sendCheckInHeartbeat(token);
  }
}

async function sendCheckInHeartbeat(token = demoToken) {
  if (!token) {
    return;
  }
  const response = await fetch("/api/check-in-timer/heartbeat", {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
  });
  if (response.status === 409) {
    await refreshCheckInTimer();
    return;
  }
  if (!response.ok) {
    throw new Error(await readError(response));
  }
}

function timerPinIsValid() {
  if (timerPin.value === codes.pin) {
    return true;
  }
  setTimerStatus("Enter the real PIN to change the check-in timer.", true);
  timerPin.focus();
  return false;
}

async function startCheckInTimer() {
  if (!timerPinIsValid()) {
    return;
  }
  const duration = Number(timerDuration.value);
  if (!Number.isInteger(duration) || duration < 1 || duration > 1440) {
    setTimerStatus("Choose a check-in interval from 1 to 1440 minutes.", true);
    return;
  }
  startTimerButton.disabled = true;
  try {
    const token = await getDemoToken();
    const response = await fetch("/api/check-in-timer", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${token}`,
      },
      body: JSON.stringify({ duration_minutes: duration }),
    });
    if (!response.ok) {
      throw new Error(await readError(response));
    }
    timerPin.value = "";
    renderCheckInTimer(await response.json());
    setStatus("Calculation complete.");
  } catch (error) {
    setTimerStatus(
      error instanceof Error ? error.message : "The check-in timer could not be started.",
      true,
    );
  } finally {
    startTimerButton.disabled = false;
  }
}

async function confirmCheckInTimer() {
  if (!timerPinIsValid()) {
    return;
  }
  confirmTimerButton.disabled = true;
  try {
    const token = await getDemoToken();
    const response = await fetch("/api/check-in-timer/confirm", {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!response.ok) {
      throw new Error(await readError(response));
    }
    timerPin.value = "";
    renderCheckInTimer(await response.json());
    setStatus("Calculation complete.");
  } catch (error) {
    setTimerStatus(
      error instanceof Error ? error.message : "The check-in could not be confirmed.",
      true,
    );
  } finally {
    confirmTimerButton.disabled = false;
  }
}

async function cancelCheckInTimer() {
  if (!timerPinIsValid()) {
    return;
  }
  cancelTimerButton.disabled = true;
  try {
    const token = await getDemoToken();
    const response = await fetch("/api/check-in-timer/cancel", {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!response.ok) {
      throw new Error(await readError(response));
    }
    timerPin.value = "";
    await refreshCheckInTimer();
    setStatus("Calculation complete.");
  } catch (error) {
    setTimerStatus(
      error instanceof Error ? error.message : "The check-in timer could not be stopped.",
      true,
    );
  } finally {
    cancelTimerButton.disabled = false;
  }
}

async function startIncident({ silent = false } = {}) {
  if (incidentRequestPending || (silent && currentIncidentId)) {
    return;
  }
  incidentRequestPending = true;
  if (!silent) {
    setStatus("Please wait...", false);
  }
  try {
    const token = await getDemoToken();
    const occurredAt = new Date().toISOString();
    const response = await fetch("/api/incidents", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${token}`,
      },
      body: JSON.stringify({
        button_presses: [{ button: "sos", occurred_at: occurredAt }],
      }),
    });
    if (!response.ok) {
      throw new Error(await readError(response));
    }
    const body = await response.json();
    currentIncidentId = body.alert.incident_id;
    currentIncidentEnded = false;
    startRecordingButton.disabled = false;
    setEvidenceStatus("Recording is available for this incident.");
    if (!silent) {
      incidentStatus.textContent = "Alert queued. Location is being requested.";
      riskAssessment.textContent = "Risk assessment is processing.";
      setStatus("Calculation complete.");
    }
    requestIncidentLocation(currentIncidentId, token, silent);
    if (!silent) {
      void refreshIncident(currentIncidentId, token);
    }
  } catch (error) {
    if (silent) {
      console.error("Safety alert could not be queued.", error);
    } else {
      setStatus(error instanceof Error ? error.message : "The alert could not be queued.", true);
    }
  } finally {
    incidentRequestPending = false;
  }
}

async function cancelIncident() {
  if (!currentIncidentId) {
    expression = "0";
    freshResult = true;
    renderDisplay();
    return;
  }
  try {
    const token = await getDemoToken();
    const response = await fetch(`/api/incidents/${currentIncidentId}/cancel`, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!response.ok) {
      throw new Error(await readError(response));
    }
    currentIncidentId = undefined;
    currentIncidentEnded = false;
    startRecordingButton.disabled = true;
    setEvidenceStatus("Start an incident to record evidence.");
    incidentStatus.textContent = "Alert cancelled. No contact was notified.";
    riskAssessment.textContent = "";
    setStatus("Calculation complete.");
  } catch (error) {
    setStatus(error instanceof Error ? error.message : "The alert could not be cancelled.", true);
  }
  expression = "0";
  freshResult = true;
  renderDisplay();
}

async function loadContacts() {
  contactsStatus.textContent = "Loading trusted contacts...";
  contactList.replaceChildren();
  try {
    const token = await getDemoToken();
    const response = await fetch("/api/contacts", {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!response.ok) {
      throw new Error(await readError(response));
    }
    const contacts = await response.json();
    if (contacts.length === 0) {
      contactsStatus.textContent = "No trusted contacts are available.";
      return;
    }
    contactsStatus.textContent = "";
    for (const contact of contacts) {
      const item = document.createElement("li");
      item.textContent = `${contact.display_name} · ${contact.relationship}`;
      contactList.append(item);
    }
  } catch (error) {
    contactsStatus.textContent =
      error instanceof Error ? error.message : "Trusted contacts could not be loaded.";
  }
}

function openSettings() {
  settingsPanel.hidden = false;
  void loadContacts();
  if (currentIncidentId && demoToken) {
    void refreshIncident(currentIncidentId, demoToken);
  }
}

function setShakeStatus(message, isError = false) {
  shakeStatus.textContent = message;
  shakeStatus.dataset.error = String(isError);
}

function createShakeDetector() {
  return window.ShakeTrigger.createShakeDetector({
    threshold: Number(shakeSensitivityInput.value),
    canTrigger: () =>
      (!currentIncidentId || currentIncidentEnded) &&
      !shakeIncidentPending &&
      !incidentRequestPending,
    now: () => window.performance.now(),
    onShake: () => void triggerShakeIncident(),
  });
}

async function triggerShakeIncident() {
  if (
    (currentIncidentId && !currentIncidentEnded) ||
    shakeIncidentPending ||
    incidentRequestPending
  ) {
    return;
  }
  shakeIncidentPending = true;
  try {
    await startIncident();
  } finally {
    shakeIncidentPending = false;
  }
}

function handleDeviceMotion(event) {
  if (
    shakeEnabled &&
    document.visibilityState !== "hidden" &&
    shakeDetector
  ) {
    shakeDetector.sample(event);
  }
}

async function configureShakeTrigger() {
  const version = ++shakeConfigurationVersion;
  if (!shakeEnabledInput.checked) {
    shakeEnabled = false;
    window.removeEventListener("devicemotion", handleDeviceMotion);
    shakeDetector?.reset();
    shakeDetector = undefined;
    setShakeStatus("Shake trigger is off.");
    return;
  }

  const motionEvent = window.DeviceMotionEvent;
  if (!motionEvent || typeof window.addEventListener !== "function") {
    shakeEnabledInput.checked = false;
    shakeEnabled = false;
    window.removeEventListener("devicemotion", handleDeviceMotion);
    shakeDetector = undefined;
    setShakeStatus("Shake trigger is unavailable in this browser.", true);
    return;
  }

  try {
    if (typeof motionEvent.requestPermission === "function") {
      const permission = await motionEvent.requestPermission();
      if (permission !== "granted") {
        throw new Error("Motion permission was not granted.");
      }
    }
    if (version !== shakeConfigurationVersion) {
      return;
    }
    shakeEnabled = true;
    shakeDetector = createShakeDetector();
    window.addEventListener("devicemotion", handleDeviceMotion, { passive: true });
    setShakeStatus("Shake trigger is on while this page is visible.");
  } catch (error) {
    if (version !== shakeConfigurationVersion) {
      return;
    }
    shakeEnabledInput.checked = false;
    shakeEnabled = false;
    window.removeEventListener("devicemotion", handleDeviceMotion);
    shakeDetector = undefined;
    setShakeStatus(
      error instanceof Error
        ? `Shake trigger could not be enabled: ${error.message}`
        : "Shake trigger could not be enabled.",
      true,
    );
  }
}

function updateShakeSensitivity() {
  shakeSensitivityValue.textContent = `${shakeSensitivityInput.value} m/s²`;
  if (shakeEnabled) {
    shakeDetector = createShakeDetector();
  }
}

async function pressEquals() {
  if (expression === codes.sos) {
    expression = "0";
    freshResult = true;
    renderDisplay();
    await startIncident();
    return;
  }
  if (expression === codes.duress) {
    expression = calculate(expression);
    freshResult = true;
    renderDisplay();
    setStatus("Calculation complete.");
    void startIncident({ silent: true });
    return;
  }
  if (expression === codes.cancel) {
    await cancelIncident();
    return;
  }
  if (expression === codes.pin) {
    openSettings();
  }

  try {
    const result = calculate(expression);
    expression = result;
    freshResult = true;
    renderDisplay(result);
    setStatus("Calculation complete.");
  } catch (error) {
    setStatus(error instanceof Error ? error.message : "Invalid calculation.", true);
  }
}

function pressKey(key) {
  if (/^\d$/.test(key) || key === ".") {
    appendDigit(key);
  } else if (["+", "-", "*", "/"].includes(key)) {
    appendOperator(key);
  } else if (key === "clear") {
    clearCalculator();
  } else if (key === "backspace") {
    backspace();
  } else if (key === "sign") {
    changeSign();
  } else if (key === "percent") {
    applyPercent();
  } else if (key === "=") {
    void pressEquals();
  }
}

document.querySelector(".keypad").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-key]");
  if (button) {
    pressKey(button.dataset.key);
  }
});

document.querySelector("#close-settings").addEventListener("click", () => {
  settingsPanel.hidden = true;
});

shakeEnabledInput.addEventListener("change", () => void configureShakeTrigger());
shakeSensitivityInput.addEventListener("input", updateShakeSensitivity);
document.addEventListener("visibilitychange", () => shakeDetector?.reset());

startTimerButton.addEventListener("click", () => void startCheckInTimer());
confirmTimerButton.addEventListener("click", () => void confirmCheckInTimer());
cancelTimerButton.addEventListener("click", () => void cancelCheckInTimer());
startRecordingButton.addEventListener("click", () => void startEvidenceRecording());
stopRecordingButton.addEventListener("click", finishEvidenceRecording);
retryEvidenceButton.addEventListener("click", () => void uploadPendingEvidence());
verifyEvidenceButton.addEventListener("click", () => void verifySavedEvidence());

closeIncidentButton.addEventListener("click", async () => {
  if (!currentIncidentId) {
    return;
  }
  closeIncidentButton.disabled = true;
  try {
    const token = await getDemoToken();
    const response = await fetch(`/api/incidents/${currentIncidentId}/close`, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!response.ok) {
      throw new Error(await readError(response));
    }
    await refreshIncident(currentIncidentId, token);
  } catch (error) {
    incidentStatus.textContent =
      error instanceof Error ? error.message : "The incident could not be closed.";
    setStatus(incidentStatus.textContent, true);
  } finally {
    closeIncidentButton.disabled = false;
  }
});

window.setInterval(() => {
  if (currentIncidentId && demoToken) {
    void refreshIncident(currentIncidentId, demoToken).catch((error) => {
      console.error("Incident status could not be refreshed.", error);
    });
  }
}, 10000);

window.setInterval(() => {
  if (currentCheckInTimer?.status === "active") {
    void sendCheckInHeartbeat().catch((error) => {
      setTimerStatus(
        error instanceof Error ? error.message : "The app signal could not be sent.",
        true,
      );
    });
  }
}, 30000);

document.addEventListener("keydown", (event) => {
  if (
    event.target instanceof Element &&
    event.target.closest("input, textarea, select, [contenteditable='true']")
  ) {
    return;
  }
  if (/^\d$/.test(event.key) || [".", "+", "-", "*", "/", "="].includes(event.key)) {
    event.preventDefault();
    pressKey(event.key);
  } else if (event.key === "Enter") {
    event.preventDefault();
    pressKey("=");
  } else if (event.key === "Backspace") {
    pressKey("backspace");
  } else if (event.key === "Escape") {
    settingsPanel.hidden = true;
  }
});

renderDisplay();
updateShakeSensitivity();
void refreshCheckInTimer().catch((error) => {
  setTimerStatus(
    error instanceof Error ? error.message : "The check-in timer could not be loaded.",
    true,
  );
});
