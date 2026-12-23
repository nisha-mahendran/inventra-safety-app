const form = document.querySelector("#incident-form");
const incidentData = document.querySelector("#incident-data");
const submitButton = document.querySelector("#submit-button");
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

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  statusMessage.textContent = "Submitting incident and assessing risk...";
  statusMessage.removeAttribute("data-error");
  result.textContent = "";
  submitButton.disabled = true;

  try {
    const payload = JSON.parse(incidentData.value);
    const response = await fetch("/api/incidents", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const body = await response.json();
    if (!response.ok) {
      const detail = body.detail;
      const message = Array.isArray(detail)
        ? detail
            .map((issue) => `${issue.loc.join(".")}: ${issue.msg}`)
            .join("; ")
        : typeof detail === "string"
          ? detail
          : "The incident could not be submitted.";
      throw new Error(message);
    }

    statusMessage.textContent =
      body.risk_assessment_source === "gemini"
        ? "Alert queued. Gemini risk advice is ready."
        : "Alert queued. Gemini is unavailable; fixed safety instructions are shown.";
    result.textContent = JSON.stringify(body, null, 2);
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
