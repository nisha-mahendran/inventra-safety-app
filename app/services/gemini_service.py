import logging
from typing import Literal

from google import genai
from google.genai import errors
from pydantic import ValidationError

from app.config import get_settings
from app.schemas import IncidentRequest, RiskAssessment


logger = logging.getLogger(__name__)

_FALLBACK_ASSESSMENT = RiskAssessment(
    risk_level="medium",
    reasons=["Automated risk assessment is unavailable; the alert remains queued."],
    next_action="Follow your established emergency response plan and contact the user directly.",
)

_INSTRUCTION = (
    "Assess the safety risk using only timer events, location, and button presses. "
    "Return a risk level, brief reasons, and one practical next action. "
    "This advice must never delay, cancel, or reorder an alert. "
    "Do not infer or request names, phone numbers, audio, or notes."
)


def assess_risk(
    incident: IncidentRequest,
) -> tuple[RiskAssessment, Literal["gemini", "fallback"]]:
    settings = get_settings()
    if not settings.gemini_api_key:
        return _FALLBACK_ASSESSMENT, "fallback"

    try:
        client = genai.Client(api_key=settings.gemini_api_key)
        interaction = client.interactions.create(
            model=settings.gemini_model,
            input=f"{_INSTRUCTION}\n\nIncident data:\n{incident.model_dump_json(exclude_none=True)}",
            response_format={
                "type": "text",
                "mime_type": "application/json",
                "schema": RiskAssessment.model_json_schema(),
            },
        )
        output_text = interaction.output_text
        if not output_text:
            raise ValueError("Gemini returned no structured output")
        return RiskAssessment.model_validate_json(output_text), "gemini"
    except (errors.APIError, ValidationError, ValueError) as exc:
        logger.warning(
            "Gemini risk assessment failed; using fixed instructions (%s)",
            type(exc).__name__,
        )
        return _FALLBACK_ASSESSMENT, "fallback"
