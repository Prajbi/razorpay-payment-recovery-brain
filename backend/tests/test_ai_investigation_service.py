import json
from types import SimpleNamespace

from app.services import ai_investigation_service as ai


def test_missing_api_key_uses_rule_based_fallback(monkeypatch):
    monkeypatch.setattr(ai.settings, "ANTHROPIC_API_KEY", "")

    result = ai.explain_investigation(
        "card_declined",
        "medium",
        {"payment_count": 1},
        "Card payment was declined.",
    )

    assert result["provider"] == "rule_based"
    assert result["explanation"] == "Card payment was declined."


def test_valid_ai_response_is_parsed(monkeypatch):
    monkeypatch.setattr(ai.settings, "ANTHROPIC_API_KEY", "test-key")

    expected = {
        "explanation": "The card payment was declined.",
        "key_findings": ["One failed card attempt"],
        "customer_impact": "Customer could not complete payment.",
        "recommended_next_step": "Offer another payment method.",
    }

    class FakeMessages:
        def create(self, **kwargs):
            assert kwargs["model"] == "claude-haiku-5-5"
            return SimpleNamespace(
                content=[
                    SimpleNamespace(
                        type="text",
                        text=json.dumps(expected),
                    )
                ]
            )

    class FakeAnthropic:
        def __init__(self, **kwargs):
            self.messages = FakeMessages()

    monkeypatch.setattr(ai, "Anthropic", FakeAnthropic)

    result = ai.explain_investigation(
        "card_declined",
        "medium",
        {"payment_count": 1},
        "Card payment was declined.",
    )

    assert result["provider"] == "anthropic"
    assert result["explanation"] == expected["explanation"]
    assert result["key_findings"] == expected["key_findings"]


def test_invalid_ai_json_uses_fallback(monkeypatch):
    monkeypatch.setattr(ai.settings, "ANTHROPIC_API_KEY", "test-key")

    class FakeMessages:
        def create(self, **kwargs):
            return SimpleNamespace(
                content=[
                    SimpleNamespace(type="text", text="not valid JSON")
                ]
            )

    class FakeAnthropic:
        def __init__(self, **kwargs):
            self.messages = FakeMessages()

    monkeypatch.setattr(ai, "Anthropic", FakeAnthropic)

    result = ai.explain_investigation(
        "card_declined",
        "medium",
        {},
        "Rule-based explanation.",
    )

    assert result["provider"] == "rule_based"
    assert result["explanation"] == "Rule-based explanation."


def test_api_error_uses_fallback(monkeypatch):
    monkeypatch.setattr(ai.settings, "ANTHROPIC_API_KEY", "test-key")

    class FakeMessages:
        def create(self, **kwargs):
            raise RuntimeError("Simulated API failure")

    class FakeAnthropic:
        def __init__(self, **kwargs):
            self.messages = FakeMessages()

    monkeypatch.setattr(ai, "Anthropic", FakeAnthropic)

    result = ai.explain_investigation(
        "card_declined",
        "medium",
        {},
        "Rule-based explanation.",
    )

    assert result["provider"] == "rule_based"
    assert result["explanation"] == "Rule-based explanation."
