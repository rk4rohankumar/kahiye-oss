import pytest
from pydantic import ValidationError

from kahiye.tenants.settings import TenantSettings


def test_tenant_settings_defaults_match_the_spec():
    settings = TenantSettings()
    assert (settings.retention.recordings_days, settings.retention.transcripts_days) == (90, 365)
    assert settings.retention.floor_attestation is None
    assert settings.recording_default == "on"
    assert (settings.limits.inbound_lookup_budget_ms, settings.limits.inbound_reserve_slots) == (1500, 2)
    assert (settings.limits.max_concurrent_calls, settings.limits.max_calls_per_contact_per_day) == (None, None)
    assert (settings.drift_sample.first_calls, settings.drift_sample.rate) == (50, 0.1)
    assert settings.primary_candidate_policy == "first"
    assert (settings.personal_data_enabled, settings.webhooks_include_sensitive_facts) == (False, False)
    assert settings.memory.model_dump() == {
        "categories": [],
        "excluded_categories": [],
        "write_requires_consent": False,
    }
    assert TenantSettings.model_validate(settings.model_dump(mode="json")) == settings


@pytest.mark.parametrize(
    "payload",
    [
        {"colour": "blue"},
        {"retention": {"recordings_days": 45}},
        {"retention": {"recordings_days": 90, "keep": True}},
        {"limits": {"inbound_lookup_budget_ms": 3000}},
        {"fallback_e164": "9000000002"},
        {"brand": {"hindi": "Sahayak"}},
    ],
)
def test_tenant_settings_reject_unknown_keys_and_bad_retention(payload):
    with pytest.raises(ValidationError):
        TenantSettings.model_validate(payload)


@pytest.mark.parametrize("value", [0, -1])
def test_max_concurrent_calls_must_be_positive(value):
    with pytest.raises(ValidationError, match="greater than 0"):
        TenantSettings.model_validate({"limits": {"max_concurrent_calls": value}})
    assert TenantSettings.model_validate({"limits": {"max_concurrent_calls": 1}}).limits.max_concurrent_calls == 1
