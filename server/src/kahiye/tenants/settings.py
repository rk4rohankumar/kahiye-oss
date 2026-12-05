from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from kahiye.contracts import E164, Locale


class TenantData(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FloorAttestation(TenantData):
    by: str
    at: AwareDatetime
    note: str


RecordingDays = Literal[30, 60, 90, 180, 365, 730]


class Retention(TenantData):
    recordings_days: RecordingDays = 90
    transcripts_days: int = Field(default=365, gt=0)
    floor_attestation: FloorAttestation | None = None


class TenantLimits(TenantData):
    max_concurrent_calls: int | None = Field(default=None, gt=0)
    max_calls_per_contact_per_day: int | None = None
    inbound_lookup_budget_ms: int = Field(default=1500, ge=300, le=2500)
    inbound_reserve_slots: int = Field(default=2, ge=0)


class TenantMemory(TenantData):
    categories: list[str] = []
    excluded_categories: list[str] = []
    write_requires_consent: bool = False


class DriftSample(TenantData):
    first_calls: int = 50
    rate: float = Field(default=0.1, ge=0, le=1)


class TenantSettings(TenantData):
    brand: dict[Locale, str] = {}
    constants: dict[str, str | int | float | bool] = {}
    retention: Retention = Field(default_factory=Retention)
    recording_default: Literal["on", "off"] = "on"
    postcall_model: str | None = None
    memory_model: str | None = None
    limits: TenantLimits = Field(default_factory=TenantLimits)
    fallback_e164: E164 | None = None
    fallback_locale: Locale | None = None
    ops_alert_e164: E164 | None = None
    escalation_phrases: dict[Locale, list[str]] = {}
    primary_candidate_policy: Literal["first", "most_recent"] = "first"
    memory: TenantMemory = Field(default_factory=TenantMemory)
    webhooks_include_sensitive_facts: bool = False
    drift_sample: DriftSample = Field(default_factory=DriftSample)
    personal_data_enabled: bool = False
