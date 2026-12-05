import pytest
from fixtures import FULL, MINIMAL
from pydantic import BaseModel
from test_contract_rules import contract_models

from kahiye.contracts import config_hash

CASES = [pytest.param(m, p, id=f"full-{m.__name__}") for m, p in FULL.items()] + [
    pytest.param(m, p, id=f"minimal-{m.__name__}") for m, p in MINIMAL.items()
]


def collect(value: object, found: set[type[BaseModel]]) -> None:
    if isinstance(value, BaseModel):
        found.add(type(value))
        for name in type(value).model_fields:
            collect(getattr(value, name), found)
    elif isinstance(value, list):
        for item in value:
            collect(item, found)
    elif isinstance(value, dict):
        for item in value.values():
            collect(item, found)


@pytest.mark.parametrize("model, payload", CASES)
def test_every_top_level_contract_round_trips_full_and_minimal(model, payload):
    instance = model.model_validate(payload)
    from_dict = model.model_validate(instance.model_dump(mode="json"))
    from_json = model.model_validate_json(instance.model_dump_json())
    assert from_dict == instance
    assert from_json == instance
    assert config_hash(from_dict) == config_hash(from_json) == config_hash(instance)


@pytest.mark.parametrize("model", list(FULL), ids=lambda m: m.__name__)
def test_full_fixtures_set_every_field(model):
    assert model.model_validate(FULL[model]).model_dump(mode="json") == FULL[model]


def test_full_fixtures_exercise_every_contract_model():
    found: set[type[BaseModel]] = set()
    for model, payload in FULL.items():
        collect(model.model_validate(payload), found)
    assert sorted(m.__name__ for m in contract_models() - found) == []


def test_registry_keys_match():
    assert set(FULL) == set(MINIMAL)
    assert {m.__name__ for m in FULL} == {
        "TurnProfileRef",
        "HoursWindow",
        "TurnProfile",
        "Faults",
        "PersonaConfig",
        "AgentConfig",
        "CompiledCall",
        "CallRequest",
        "CallSetupInputs",
        "CalleeContext",
        "RoutingDecision",
        "ComplianceSnapshot",
        "PreparedCall",
        "CallTokenClaims",
        "PrerenderJob",
        "PostCallJob",
        "DialJob",
        "FallbackJob",
        "CallContact",
        "CallCreate",
        "CallAccepted",
        "TestCallCreate",
        "TestCallStarted",
        "WebRTCOffer",
        "IceCandidateIn",
        "IcePatch",
        "ConfigCreate",
        "DraftPut",
        "ConfigResource",
        "PublishResult",
        "VersionSummary",
        "RollbackBody",
        "PreviewRequest",
        "PreviewResponse",
        "WebhookContact",
        "CallEscalatedData",
        "WebhookEvent",
        "DeliverJob",
        "LoginBody",
        "MembershipView",
        "UserView",
        "Me",
        "SessionView",
        "PasswordChange",
        "ResetRequest",
        "ResetConfirm",
        "InviteAccept",
        "ApiKeyCreate",
        "ApiKeyCreated",
        "ApiKeyView",
        "AudioReadiness",
        "InvitationCreate",
        "InvitationResult",
        "MemberPatch",
        "MemberView",
        "TenantCreate",
        "TenantCreated",
        "TenantPatch",
        "TenantView",
        "VersionDetail",
        "VoiceOption",
        "VoiceSample",
        "CarrierAccountView",
        "NumberPatch",
        "NumberRegister",
        "NumberView",
        "CallSummary",
        "CallPage",
        "CallDetail",
        "CallSensitive",
        "RecordingUrl",
        "AuditEntry",
        "AuditPage",
        "RoutingRule",
        "RuleSetPut",
        "RuleSetView",
        "RuleSetRevision",
        "RoutingField",
        "LookupRequest",
        "LookupResponse",
        "ContactAttributeDef",
        "ContactUpsert",
        "ContactView",
        "ContactPage",
        "BulkUpsert",
        "ImportReport",
        "LookupIntegrationPut",
        "LookupIntegrationView",
        "ConformanceReport",
    }
