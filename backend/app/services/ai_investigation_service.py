import json
import logging

from anthropic import Anthropic

from app.core.config import settings

logger = logging.getLogger(__name__)

MODEL = "claude-haiku-5-5"


def explain_investigation(
    failure_category: str,
    risk_level: str,
    evidence: dict,
    rule_based_explanation: str,
) -> dict:
    """
    Generate an evidence-grounded explanation.

    AI explains the deterministic diagnosis. It does not change
    failure categories, risk levels, or recovery decisions.
    """

    fallback = {
        "provider": "rule_based",
        "explanation": rule_based_explanation,
        "key_findings": [],
        "customer_impact": "Unable to generate an AI explanation.",
        "recommended_next_step": "Follow the deterministic recovery recommendation.",
    }

    if not settings.ANTHROPIC_API_KEY:
        return fallback

    try:
        client = Anthropic(api_key=settings.ANTHROPIC_API_KEY)

        prompt = {
            "failure_category": failure_category,
            "risk_level": risk_level,
            "evidence": evidence,
            "rule_based_explanation": rule_based_explanation,
        }

        response = client.messages.create(
            model=MODEL,
            max_tokens=500,
            system=(
                "You are a payment operations analyst. Explain the supplied "
                "payment investigation using only the supplied evidence. "
                "Do not invent facts. Do not change the failure category or "
                "risk level. Do not initiate payments, refunds, retries, or "
                "customer messages. Return only valid JSON with keys: "
                "explanation, key_findings, customer_impact, "
                "recommended_next_step."
            ),
            messages=[
                {
                    "role": "user",
                    "content": json.dumps(prompt, default=str),
                }
            ],
        )

        text = "".join(
            block.text
            for block in response.content
            if getattr(block, "type", None) == "text"
        )

        result = json.loads(text)

        required = {
            "explanation",
            "key_findings",
            "customer_impact",
            "recommended_next_step",
        }

        if not required.issubset(result):
            return fallback

        if not isinstance(result["key_findings"], list):
            return fallback

        return {
            "provider": "anthropic",
            "explanation": str(result["explanation"])[:3000],
            "key_findings": [
                str(item)[:500] for item in result["key_findings"][:8]
            ],
            "customer_impact": str(result["customer_impact"])[:1000],
            "recommended_next_step": str(
                result["recommended_next_step"]
            )[:1000],
        }

    except Exception:
        logger.exception("AI investigation explanation failed.")
        return fallback
