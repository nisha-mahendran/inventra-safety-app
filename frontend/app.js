const form = document.querySelector("#incident-form");
const incidentData = document.querySelector("#incident-data");
const submitButton = document.querySelector("#submit-button");
const cancelButton = document.querySelector("#cancel-button");
const statusMessage = document.querySelector("#status");
const result = document.querySelector("#result");

const occurredAt = new Date().toISOString();
incidentData.value = JSON.stringify(
  {
    timer_events: [{ event: "started", occurred_at: occurredAt }],
    location: {
      latitude: 37.7749,
      longitude: -122.4194,
      captured_at: occurredAt,
    },
    button_presses: [{ button: "sos", occurred_at: occurredAt }],
  },
  null,
  2,
);

async function readError(response) {
  const body = await response.json();
  const detail = body.detail;
  return Array.isArray(detail)
    ? detail.map((issue) => `${issue.loc.join(".")}: ${issue.msg}`).join("; ")
    : typeof detail === "string"
      ? detail
      : "The request could not be completed.";
}

async function getDemoToken() {
  const response = await fetch("/api/demo/session", { method: "POST" });
  if (!response.ok) {
    throw new Error(await readError(response));
  }
  return (await response.json()).access_token;
}

async function refreshIncident(incidentId, token) {
  for (let attempt = 0; attempt < 10; attempt += 1) {
    await new Promise((resolve) => setTimeout(resolve, 1000));
    const response = await fetch(`/api/incidents/${incidentId}`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!response.ok) {
      statusMessage.textContent = await readError(response);
      statusMessage.dataset.error = "true";
      return;
    }
    const record = await response.json();
    result.textContent = JSON.stringify(record, null, 2);
    if (record.risk_assessment !== null) {
      const deliveryStatus =
        record.status === "failed"
          ? "Contact notification failed."
          : record.status === "responding"
            ? "A contact is responding."
            : `Alert ${record.status}.`;
      const adviceStatus =
        record.risk_assessment_source === "fallback"
          ? "Fixed safety instructions are shown."
          : "Gemini risk advice is ready.";
      statusMessage.textContent = `${deliveryStatus} ${adviceStatus}`;
      return;
    }
  }
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  statusMessage.textContent = "Queuing alert...";
  statusMessage.removeAttribute("data-error");
  result.textContent = "";
  submitButton.disabled = true;
  cancelButton.hidden = true;

  try {
    const [payload, token] = await Promise.all([
      Promise.resolve(JSON.parse(incidentData.value)),
      getDemoToken(),
    ]);
    const response = await fetch("/api/incidents", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${token}`,
      },
      body: JSON.stringify(payload),
    });
    if (!response.ok) {
      throw new Error(await readError(response));
    }
    const body = await response.json();
    statusMessage.textContent =
      "Alert queued. You can cancel it for five seconds; delivery and risk advice are processing.";
    result.textContent = JSON.stringify(body, null, 2);
    const cancelUntil = Date.parse(body.alert.queued_at) + 5000;
    const cancelWindowRemaining = Math.max(0, cancelUntil - Date.now());
    cancelButton.hidden = cancelWindowRemaining === 0;
    window.setTimeout(() => {
      cancelButton.hidden = true;
    }, cancelWindowRemaining);
    void refreshIncident(body.alert.incident_id, token);
  } catch (error) {
    statusMessage.textContent =
      error instanceof SyntaxError
        ? "Enter valid JSON before submitting."
        : error instanceof Error
          ? error.message
          : "The incident could not be submitted.";
    statusMessage.dataset.error = "true";
  } finally {
    submitButton.disabled = false;
  }
});

cancelButton.addEventListener("click", async () => {
  const incidentId = JSON.parse(result.textContent).alert?.incident_id;
  if (!incidentId) {
    return;
  }
  cancelButton.disabled = true;
  try {
    const token = await getDemoToken();
    const response = await fetch(`/api/incidents/${incidentId}/cancel`, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!response.ok) {
      throw new Error(await readError(response));
    }
    statusMessage.textContent = "Alert cancelled. No contact was notified.";
    cancelButton.hidden = true;
  } catch (error) {
    statusMessage.textContent =
      error instanceof Error ? error.message : "The alert could not be cancelled.";
    statusMessage.dataset.error = "true";
  } finally {
    cancelButton.disabled = false;
  }
});
