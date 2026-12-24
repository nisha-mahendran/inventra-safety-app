const statusMessage = document.querySelector("#status");
const locationMessage = document.querySelector("#location");
const instructionsMessage = document.querySelector("#instructions");
const respondButton = document.querySelector("#respond-button");
const closeButton = document.querySelector("#close-button");
const attemptList = document.querySelector("#attempt-list");
const incidentId = window.location.pathname.split("/").pop();
const token = new URLSearchParams(window.location.hash.slice(1)).get("token");

const attemptLabels = {
  sending: "Sending",
  accepted: "Accepted by Telegram",
  responding: "Responding",
  no_response: "No response",
  failed: "Failed",
};

function statusText(incident) {
  if (incident.status === "responding") {
    return "A trusted contact is responding.";
  }
  if (incident.status === "accepted") {
    return "Telegram accepted the alert; a contact response has not been recorded.";
  }
  if (incident.status === "no_response") {
    return "No contact responded after the escalation rounds.";
  }
  if (incident.status === "failed") {
    return "Alert delivery failed.";
  }
  if (incident.status === "closed") {
    return `Incident closed by ${incident.closed_by || "an authorized person"}.`;
  }
  return `Incident status: ${incident.status}.`;
}

async function showIncident() {
  if (!token) {
    statusMessage.textContent = "This incident link is invalid or expired.";
    statusMessage.dataset.error = "true";
    return;
  }

  delete statusMessage.dataset.error;
  const response = await fetch(
    `/api/contact/incidents/${encodeURIComponent(incidentId)}?token=${encodeURIComponent(token)}`,
  );
  const incident = await response.json();
  if (!response.ok) {
    statusMessage.textContent = incident.detail || "The incident could not be loaded.";
    statusMessage.dataset.error = "true";
    return;
  }

  const location = incident.events
    .filter((item) => item.event_type === "location")
    .sort((left, right) => new Date(right.occurred_at) - new Date(left.occurred_at))[0];
  locationMessage.textContent = location
    ? `Last shared location: ${location.data.latitude}, ${location.data.longitude} ` +
      `(captured at ${new Date(location.occurred_at).toLocaleString()})`
    : "No location was shared.";
  const missedTimer = incident.events.find(
    (item) =>
      item.event_type === "timer" &&
      item.data.event === "missed" &&
      item.data.reachability,
  );
  if (missedTimer) {
    const reachability =
      missedTimer.data.reachability === "unreachable"
        ? "The user's app has not sent a signal for at least 60 seconds."
        : "The user's app sent a signal within the last 60 seconds.";
    instructionsMessage.textContent =
      `${reachability} Contact the user and follow your emergency plan.`;
  } else {
    instructionsMessage.textContent =
      "Contact the user and follow your emergency plan.";
  }
  statusMessage.textContent = statusText(incident);
  attemptList.replaceChildren();
  for (const attempt of incident.contact_attempts) {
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
  respondButton.hidden = !["accepted", "no_response", "sending"].includes(
    incident.status,
  );
  closeButton.hidden = ["closed", "cancelled"].includes(incident.status);
}

async function postAction(button, action, successMessage) {
  button.disabled = true;
  try {
    const response = await fetch(
      `/api/contact/incidents/${encodeURIComponent(incidentId)}/${action}?token=${encodeURIComponent(token)}`,
      { method: "POST" },
    );
    const body = await response.json();
    if (!response.ok) {
      throw new Error(body.detail || "The action could not be saved.");
    }
    statusMessage.textContent = successMessage;
    await showIncident();
  } catch (error) {
    statusMessage.textContent =
      error instanceof Error ? error.message : "The action could not be saved.";
    statusMessage.dataset.error = "true";
    button.disabled = false;
  }
}

respondButton.addEventListener("click", () =>
  void postAction(respondButton, "respond", "Thank you. Your response was recorded."),
);
closeButton.addEventListener("click", () =>
  void postAction(closeButton, "close", "The incident was closed."),
);

showIncident().catch((error) => {
  statusMessage.textContent =
    error instanceof Error ? error.message : "The incident could not be loaded.";
  statusMessage.dataset.error = "true";
});

window.setInterval(() => {
  if (token) {
    void showIncident().catch((error) => {
      statusMessage.textContent =
        error instanceof Error ? error.message : "The incident could not be loaded.";
      statusMessage.dataset.error = "true";
    });
  }
}, 10000);
