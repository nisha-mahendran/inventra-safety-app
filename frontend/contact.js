const statusMessage = document.querySelector("#status");
const locationMessage = document.querySelector("#location");
const instructionsMessage = document.querySelector("#instructions");
const respondButton = document.querySelector("#respond-button");
const incidentId = window.location.pathname.split("/").pop();
const token = new URLSearchParams(window.location.hash.slice(1)).get("token");

async function showIncident() {
  if (!token) {
    statusMessage.textContent = "This incident link is invalid or expired.";
    statusMessage.dataset.error = "true";
    return;
  }

  const response = await fetch(
    `/api/contact/incidents/${encodeURIComponent(incidentId)}?token=${encodeURIComponent(token)}`,
  );
  const incident = await response.json();
  if (!response.ok) {
    statusMessage.textContent = incident.detail || "The incident could not be loaded.";
    statusMessage.dataset.error = "true";
    return;
  }

  const location = incident.events.find((item) => item.event_type === "location");
  locationMessage.textContent = location
    ? `Last shared location: ${location.data.latitude}, ${location.data.longitude}`
    : "No location was shared.";
  instructionsMessage.textContent =
    "Contact the user and follow your emergency plan.";
  statusMessage.textContent =
    incident.status === "responding"
      ? "A contact is responding."
      : incident.status === "delivered"
        ? "Please respond to this alert."
        : `Incident status: ${incident.status}.`;
  respondButton.hidden = incident.status !== "delivered";
}

respondButton.addEventListener("click", async () => {
  respondButton.disabled = true;
  try {
    const response = await fetch(
      `/api/contact/incidents/${encodeURIComponent(incidentId)}/respond?token=${encodeURIComponent(token)}`,
      { method: "POST" },
    );
    const body = await response.json();
    if (!response.ok) {
      throw new Error(body.detail || "Your response could not be saved.");
    }
    statusMessage.textContent = "Thank you. Your response was recorded.";
    respondButton.hidden = true;
  } catch (error) {
    statusMessage.textContent =
      error instanceof Error ? error.message : "Your response could not be saved.";
    statusMessage.dataset.error = "true";
    respondButton.disabled = false;
  }
});

showIncident().catch((error) => {
  statusMessage.textContent =
    error instanceof Error ? error.message : "The incident could not be loaded.";
  statusMessage.dataset.error = "true";
});
