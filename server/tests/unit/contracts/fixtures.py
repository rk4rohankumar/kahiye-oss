from typing import Any

from test_turn_profile import PSTN_B, PSTN_C

from kahiye.contracts import (
    AgentConfig,
    AudioReadiness,
    CallAccepted,
    CallContact,
    CallCreate,
    CalleeContext,
    CallEscalatedData,
    CallRequest,
    CallSetupInputs,
    CallTokenClaims,
    CompiledCall,
    ComplianceSnapshot,
    ConfigCreate,
    ConfigResource,
    Contract,
    DeliverJob,
    DialJob,
    DraftPut,
    FallbackJob,
    Faults,
    HoursWindow,
    InviteAccept,
    LoginBody,
    Me,
    MembershipView,
    PasswordChange,
    PersonaConfig,
    PostCallJob,
    PreparedCall,
    PrerenderJob,
    PreviewRequest,
    PreviewResponse,
    PublishResult,
    ResetConfirm,
    ResetRequest,
    RollbackBody,
    RoutingDecision,
    SessionView,
    TestCallCreate,
    TestCallStarted,
    TurnProfile,
    TurnProfileRef,
    UserView,
    VersionDetail,
    VersionSummary,
    VoiceOption,
    VoiceSample,
    WebhookContact,
    WebhookEvent,
    config_hash,
)
from kahiye.contracts.authapi import (
    ApiKeyCreate,
    ApiKeyCreated,
    ApiKeyView,
    InvitationCreate,
    InvitationResult,
    MemberPatch,
    MemberView,
    TenantCreate,
    TenantCreated,
    TenantPatch,
    TenantView,
)
from kahiye.contracts.contacts import (
    BulkUpsert,
    ContactAttributeDef,
    ContactPage,
    ContactUpsert,
    ContactView,
    ImportReport,
)
from kahiye.contracts.integrationsapi import ConformanceReport, LookupIntegrationPut, LookupIntegrationView
from kahiye.contracts.lookup import LookupRequest, LookupResponse
from kahiye.contracts.opsapi import (
    AuditEntry,
    AuditPage,
    CallDetail,
    CallPage,
    CallSensitive,
    CallSummary,
    CarrierAccountView,
    NumberPatch,
    NumberRegister,
    NumberView,
    RecordingUrl,
)
from kahiye.contracts.routing import RoutingField, RoutingRule, RuleSetPut, RuleSetRevision, RuleSetView
from kahiye.contracts.webrtc import IceCandidateIn, IcePatch, WebRTCOffer

PERSONA_ID = "0199a6f0-0000-7000-8000-000000000001"
AGENT_ID = "0199a6f0-0000-7000-8000-000000000002"
TOOL_ID = "0199a6f0-0000-7000-8000-0000000000a1"
TENANT_ID = "0199a6f0-0000-7000-8000-000000000010"
CALL_ID = "0199a6f0-0000-7000-8000-000000000020"
CONTACT_ID = "0199a6f0-0000-7000-8000-000000000030"
OTHER_CONTACT_ID = "0199a6f0-0000-7000-8000-000000000031"
AGENT_VERSION_ID = "0199a6f0-0000-7000-8000-000000000040"
PERSONA_VERSION_ID = "0199a6f0-0000-7000-8000-000000000050"
PHONE_NUMBER_ID = "0199a6f0-0000-7000-8000-000000000060"
SECRET_ID = "0199a6f0-0000-7000-8000-000000000070"
SIGNING_SECRET_ID = "0199a6f0-0000-7000-8000-000000000071"
DISCLOSURE_VERSION = "sha256:" + "1" * 64
INPUTS_DIGEST = "sha256:" + "2" * 64
NOT_BEFORE = "2026-10-05T10:00:00+05:30"
CALL_CREATE_FULL = {
    "to": "+919000000002",
    "from_number_id": PHONE_NUMBER_ID,
    "agent": "billing",
    "persona": "asha",
    "contact": {"external_id": "crm-42"},
    "variables": {"name": "Asha", "age": 71, "balance": 1250.5, "vip": True},
    "not_before": NOT_BEFORE,
}

PERSONA_MINIMAL = {
    "display_name": "Demo",
    "tone": "Warm, calm and brief.",
    "languages": ["en-IN"],
    "address_style": "formal",
    "voice_by_language": {"en-IN": {"speaker": "shubh"}},
}
PERSONA_FULL = {
    "schema_version": 1,
    "display_name": "Demo",
    "tone": "Warm, calm and brief.",
    "greeting_style": {"hi-IN": "Namaste! Main aapki kya madad kar sakta hoon?", "en-IN": "Hello! How can I help?"},
    "languages": ["hi-IN", "en-IN"],
    "address_style": "title_surname",
    "honorifics": {"hi-IN": {"position": "suffix", "text": "ji"}},
    "voice_by_language": {
        "hi-IN": {"provider": "sarvam", "model": "bulbul:v3", "speaker": "shubh", "pace": 1.0, "temperature": 0.6},
        "en-IN": {"provider": "sarvam", "model": "bulbul:v3", "speaker": "shubh", "pace": 1.1, "temperature": 0.5},
    },
    "fallback_voice": {
        "provider": "elevenlabs",
        "model": "eleven_flash_v2_5",
        "voice_id": "voice-test-1",
        "stability": 0.8,
        "style": 0.0,
    },
}

AGENT_MINIMAL = {
    "purpose": "service",
    "disclosure_purpose": {"en-IN": "to test the platform"},
    "directions": ["inbound"],
    "mode": "simple",
    "languages": {"default": "en-IN", "allowed": ["en-IN"]},
    "instructions": "Greet the caller and help briefly.",
    "default_persona_id": PERSONA_ID,
}
AGENT_FULL = {
    "schema_version": 1,
    "purpose": "service",
    "disclosure_purpose": {"hi-IN": "platform ki jaanch ke liye", "en-IN": "to test the platform"},
    "directions": ["inbound", "outbound"],
    "mode": "flow",
    "languages": {"default": "hi-IN", "allowed": ["hi-IN", "en-IN"], "code_switch": "hinglish"},
    "instructions": "You are {{ persona.name }}, the demo agent of {{ tenant.brand }}.",
    "post_identity_context": "The caller is {{ contact.name }} on plan {{ vars.plan }}.",
    "variables": [
        {"key": "plan", "type": "string", "default": "basic", "required": True, "description": "Plan name"},
        {"key": "visits", "type": "number", "default": 3, "required": False, "description": "Visit count"},
        {"key": "ratio", "type": "number", "default": 0.5, "required": False, "description": ""},
        {"key": "vip", "type": "boolean", "default": False, "required": False, "description": ""},
        {"key": "note", "type": "string", "default": None, "required": False, "description": ""},
    ],
    "disclosure_template": {"en-IN": "{{ system.automated_notice }} {{ agent.purpose_statement }}."},
    "goals": [{"id": "greet", "text": "Greet the caller", "required": True}],
    "flow": {
        "initial": "intake",
        "nodes": {
            "intake": {
                "instructions": "Ask why the caller is calling.",
                "tools": ["switch_language"],
                "fields": ["reason"],
                "exits": [
                    {"name": "done", "description": "Reason captured", "to": "wrap", "requires_fields": ["reason"]},
                    {
                        "name": "message",
                        "description": "Caller leaves a message",
                        "to": "take_message",
                        "requires_fields": [],
                    },
                ],
                "context_strategy": "append",
            },
            "wrap": {
                "instructions": "Summarise and say goodbye.",
                "tools": [],
                "fields": [],
                "exits": [],
                "context_strategy": "summarize",
            },
        },
    },
    "tools": {
        "tenant": [TOOL_ID],
        "builtins": {"transfer_to_human": True, "switch_language": True, "schedule_callback": True, "send_link": True},
    },
    "send_link_templates": [
        {
            "key": "brochure",
            "channel": "sms",
            "dlt_template_id": "dlt-test-0001",
            "text": "Here is the brochure for {{ vars.plan }}:",
            "url": "https://example.test/brochure",
        }
    ],
    "fields": [
        {
            "key": "reason",
            "type": "enum",
            "enum_values": ["billing", "support"],
            "description": "Why they called",
            "required": True,
            "collect_in_call": True,
            "trend": True,
            "memory_visible": True,
            "pii": False,
        },
        {
            "key": "callback_phone",
            "type": "phone",
            "enum_values": [],
            "description": "",
            "required": False,
            "collect_in_call": True,
            "trend": False,
            "memory_visible": False,
            "pii": True,
        },
    ],
    "outcomes": [{"key": "resolved", "description": "The caller's need was met"}],
    "opening": {"mode": "agent_first", "wait_s": 1.0},
    "identity": {"check": "name_confirm", "on_denied": "take_message"},
    "recording": "on",
    "memory": {"read": True, "write": True},
    "voicemail": {"action": "leave_message", "text": {"en-IN": "Please call us back."}},
    "transfer": {
        "targets": [
            {"label": "Front desk", "e164": "+919000000001", "hours": "24x7", "urgent": True},
            {
                "label": "Billing",
                "e164": "+919000000002",
                "hours": {"days": ["mon", "tue", "wed", "thu", "fri"], "start": "09:00", "end": "18:00"},
                "urgent": False,
            },
        ]
    },
    "escalation": {
        "enabled": True,
        "warm_transfer": False,
        "notify_sms": True,
        "extra_phrases": {"en-IN": ["emergency"]},
    },
    "limits": {"max_duration_s": 900, "silence_probe_s": 10, "max_probes": 3},
    "llm": {"model": "claude-sonnet-5", "max_tokens": 300, "temperature": None, "effort": "low"},
    "stt": {"prompt": "Plan names: basic, plus."},
    "turn_profile": {"name": "pstn_c", "version": 1},
    "default_persona_id": PERSONA_ID,
}

TURN_PROFILE_FULL = PSTN_C | {
    "name": "pstn_c+override",
    "stt": PSTN_C["stt"]
    | {"sample_rate": 8000, "threshold": 0.5, "min_speech_duration_ms": 200, "prefix_padding_ms": 100},
    "user_turn_strategies": {
        "start": [
            {"type": "min_words", "from": "barge_in", "use_interim": True, "ignore": "backchannels"},
            {"type": "vad_min_speech", "from": "barge_in"},
        ],
        "stop": [
            {"type": "speech_timeout", "seconds": 0.6},
            {"type": "external", "timeout_s": 0.2},
            {"type": "smart_turn", "fallback_timeout_s": 1.0},
            {"type": "eager_external", "timeout_s": 0.2, "speculation_timeout_s": 1.0},
        ],
    },
    "barge_in": PSTN_C["barge_in"] | {"clear_during_non_interruptible": False},
    "tts": {"min_buffer_size": 15, "text_aggregation": "token", "interrupt_first": True},
    "reply": {"short_first_sentence": True},
}
FAULTS_FULL = {
    "drop_tool_calls": ["end_call", "opt_out"],
    "stt_fail_after_s": 5.0,
    "llm_ttft_delay_s": 4.0,
    "lookup_hang": True,
    "engine_exit_after_s": 20.0,
    "engine_exit_before_media": False,
}

COMPILED_MINIMAL = {
    "call": {"id": CALL_ID, "tenant_id": TENANT_ID, "direction": "inbound"},
    "versions": {"agent_version_id": AGENT_VERSION_ID, "persona_version_id": PERSONA_VERSION_ID},
    "language": {"pinned": "en-IN", "allowed": ["en-IN"], "code_switch": "none"},
    "fixed_texts": {},
    "flow": {
        "role_message": "You are Demo.",
        "initial_node": "main",
        "nodes": {"main": {"task_messages": [], "pre_identity": True}},
    },
    "providers": {
        "stt": {"language_code": "en-IN"},
        "tts": {"en-IN": {"speaker": "shubh"}},
        "llm": {"primary": {"model": "claude-haiku-4-5"}},
    },
    "turn_profile": {
        "name": "pstn_b",
        "version": 1,
        "config": PSTN_B,
        "hash": config_hash(TurnProfile.model_validate(PSTN_B)),
    },
    "policies": {"recording": False, "limits": {}},
    "compliance": {"disclosure_template_version": DISCLOSURE_VERSION, "recording": False, "purpose": "service"},
}
COMPILED_FULL = {
    "plan_schema_version": 1,
    "call": {
        "id": CALL_ID,
        "tenant_id": TENANT_ID,
        "direction": "outbound",
        "is_test": True,
        "contact_id": CONTACT_ID,
        "candidates": [CONTACT_ID, OTHER_CONTACT_ID],
    },
    "versions": {
        "agent_version_id": None,
        "agent_draft_revision": 4,
        "persona_version_id": PERSONA_VERSION_ID,
        "ruleset_version": 12,
        "memory_digest_version": 3,
    },
    "language": {"pinned": "hi-IN", "allowed": ["hi-IN", "en-IN"], "code_switch": "hinglish"},
    "fixed_texts": {
        "hi-IN": {
            "disclosure": {
                "text": "Yeh ek automated call hai, aur ise record kiya ja raha hai.",
                "audio_key": "disclosure-hi-IN.wav",
            },
            "greeting": {"text": "Namaste!", "audio_key": None},
        },
        "en-IN": {"farewell": {"text": "Thank you for your time. Goodbye.", "audio_key": None}},
    },
    "flow": {
        "role_message": "You are Demo, the demo agent. Ask why the caller is calling.",
        "initial_node": "intake",
        "nodes": {
            "intake": {
                "task_messages": [
                    {"role": "user", "content": "<call connected>"},
                    {"role": "assistant", "content": "Namaste!"},
                ],
                "functions": [
                    {
                        "name": "go_done",
                        "description": "Reason captured",
                        "properties": {},
                        "required": [],
                        "strict": False,
                        "transition_to": "wrap",
                        "requires_fields": ["reason"],
                    },
                    {
                        "name": "save_answers",
                        "description": "Save the caller's answers",
                        "properties": {"reason": {"type": "string", "enum": ["billing", "support"]}},
                        "required": ["reason"],
                        "strict": True,
                        "transition_to": None,
                        "requires_fields": [],
                    },
                ],
                "context_strategy": "append",
                "pre_identity": True,
            },
            "wrap": {
                "task_messages": [
                    {"role": "user", "content": '<platform_note kind="node">Summarise and say goodbye.</platform_note>'}
                ],
                "functions": [],
                "context_strategy": "summarize",
                "pre_identity": False,
            },
        },
    },
    "tools": [
        {"name": "end_call", "kind": "builtin", "executor": None},
        {"name": "save_answers", "kind": "builtin", "executor": None},
        {
            "name": "check_order",
            "kind": "tenant",
            "executor": {
                "url": "https://example.test/tools/order",
                "timeout_ms": 5000,
                "result_mapping": {"mode": "jmespath", "expression": "order.status", "max_chars": 500},
                "auth_secret_id": SECRET_ID,
                "signing_secret_ids": [SIGNING_SECRET_ID],
                "side_effect": False,
            },
        },
    ],
    "providers": {
        "stt": {
            "provider": "sarvam",
            "model": "saaras:v4",
            "language_code": "hi-IN",
            "mode": "codemix",
            "prompt": "Plan names: basic, plus.",
        },
        "tts": PERSONA_FULL["voice_by_language"],
        "tts_fallback": PERSONA_FULL["fallback_voice"],
        "llm": {
            "primary": {
                "model": "claude-sonnet-5",
                "max_tokens": 300,
                "temperature": None,
                "effort": "low",
                "thinking": "disabled",
            },
            "fallbacks": [
                {"model": "claude-haiku-4-5", "max_tokens": 200, "temperature": 0.4, "effort": None, "thinking": None}
            ],
            "ttft_watchdog_s": 3.0,
        },
    },
    "turn_profile": {
        "name": "pstn_c+override",
        "version": 1,
        "config": TURN_PROFILE_FULL,
        "hash": config_hash(TurnProfile.model_validate(TURN_PROFILE_FULL)),
    },
    "policies": {
        "recording": True,
        "memory": {"read": True, "write": False},
        "identity": {"check": "name_confirm", "on_denied": "take_message"},
        "voicemail": {"action": "leave_message"},
        "transfer": {"targets": [{"label": "Front desk", "e164": "+919000000001", "urgent": True}]},
        "escalation": {"phrases": {"en-IN": ["emergency"]}, "enabled": True, "warm_transfer": False},
        "opt_out": {"phrases": {"en-IN": ["stop calling me"]}},
        "decline_recording": {"phrases": {"en-IN": ["do not record"]}},
        "limits": {"max_duration_s": 900, "silence_probe_s": 10, "max_probes": 3},
        "faults": FAULTS_FULL,
        "backchannels": ["ok", "hmm"],
        "opening": {"mode": "wait_for_user", "wait_s": 1.5},
    },
    "extraction": {"fields": AGENT_FULL["fields"], "outcomes": AGENT_FULL["outcomes"]},
    "compliance": {"disclosure_template_version": DISCLOSURE_VERSION, "recording": True, "purpose": "service"},
}

TEST_CALL_FULL = {
    "agent_id": AGENT_ID,
    "draft": False,
    "persona_id": PERSONA_ID,
    "variables": {"name": "Asha", "age": 71, "balance": 1250.5, "vip": True},
    "narrowband": False,
    "faults": FAULTS_FULL,
}
ICE_CANDIDATE_FULL = {"candidate": "candidate:1 1 udp 1 192.0.2.1 5000 typ host", "sdp_mid": "0", "sdp_mline_index": 0}

CALL_REQUEST_FULL = {
    "source": "campaign",
    "agent": "starter",
    "persona": "starter",
    "contact_external_id": "crm-1001",
    "variables": {"plan": "plus"},
    "faults": FAULTS_FULL,
    "turn_profile_override": TURN_PROFILE_FULL,
    "narrowband": False,
}
CALL_SETUP_MINIMAL = {
    "tenant_id": TENANT_ID,
    "direction": "web",
    "call_id": CALL_ID,
    "now": "2026-09-27T10:30:00+05:30",
    "lookup_budget_ms": 1500,
    "retries": 0,
}
CALL_SETUP_FULL = {
    "tenant_id": TENANT_ID,
    "direction": "outbound",
    "phone_number_id": PHONE_NUMBER_ID,
    "from_e164": "+919000000001",
    "to_e164": "+919000000002",
    "carrier_call_id": "carrier-call-1",
    "call_id": CALL_ID,
    "request": CALL_REQUEST_FULL,
    "is_test": True,
    "agent_draft_revision": 4,
    "now": "2026-09-27T10:30:00+05:30",
    "lookup_budget_ms": 5000,
    "retries": 2,
}
CALLEE_FULL = {
    "source": "both",
    "lookup_outcome": "ambiguous",
    "ambiguous": True,
    "contact_id": CONTACT_ID,
    "phone": "+919000000002",
    "external_id": "crm-1001",
    "name": "Demo Contact",
    "first_name": "Demo",
    "timezone": "Asia/Kolkata",
    "language": "hi-IN",
    "attributes": {"segment": "premium", "visits": 4},
    "variables": {"plan": "plus", "visits": 4, "ratio": 0.5, "vip": True},
    "candidates": [
        {
            "contact_id": CONTACT_ID,
            "external_id": "crm-1001",
            "name": "Demo Contact",
            "first_name": "Demo",
            "language": "hi-IN",
            "attributes": {"segment": "premium"},
        },
        {
            "contact_id": OTHER_CONTACT_ID,
            "external_id": None,
            "name": "Other Contact",
            "first_name": None,
            "language": None,
            "attributes": {},
        },
    ],
}
CALL_SETUP_FULL["callee_fixture"] = CALLEE_FULL
CONFIG_HASH = "sha256:" + "3" * 64
PUBLISHED_AT = "2026-10-10T10:00:00Z"
CONFIG_RESOURCE_FULL = {
    "id": AGENT_VERSION_ID,
    "slug": "checkin",
    "name": "Check-in",
    "revision": 3,
    "draft_config": {"instructions": "Check in."},
    "current_version_id": AGENT_VERSION_ID,
    "current_version_no": 2,
}
PREVIEW_REQUEST_FULL = {
    "direction": "inbound",
    "phone_number_id": PHONE_NUMBER_ID,
    "from_e164": "+919000000002",
    "to_e164": "+919000000001",
    "agent": "checkin",
    "persona": "demo_voice",
    "draft": True,
    "variables": {"plan": "plus", "visits": 4, "ratio": 0.5, "vip": True},
    "callee": CALLEE_FULL,
    "live_lookup": True,
    "at": "2026-10-05T22:30:00+05:30",
}
DELIVERY_ID = "0199a6f0-0000-7000-8000-000000000080"
ESCALATED_FULL = {
    "call_id": CALL_ID,
    "contact": {"id": CONTACT_ID, "external_id": "crm-1001"},
    "source": "phrase",
    "reason": "chest pain",
    "phrase": "emergency",
    "target_label": "Urgent line",
    "transfer_status": "connected",
}
ESCALATED_MINIMAL = {"call_id": CALL_ID, "source": "tool", "target_label": "Urgent line", "transfer_status": "failed"}
WEBHOOK_EVENT_FULL = {
    "id": "evt_0123456789abcdef0123",
    "type": "call.escalated",
    "version": "2026-10-01",
    "occurred_at": "2026-10-10T08:00:00Z",
    "tenant_id": TENANT_ID,
    "data": ESCALATED_FULL,
}
DECISION_MINIMAL = {
    "inputs_digest": INPUTS_DIGEST,
    "chosen": {"source": "tenant_default", "rank": 5, "language": "en-IN"},
}
DECISION_FULL = {
    "ruleset_version": 12,
    "inputs_digest": INPUTS_DIGEST,
    "inputs_preview": {"callee.attributes.segment": "premium"},
    "lookup": {
        "outcome": "matched",
        "http_status": 200,
        "latency_ms": 212,
        "attempt": 1,
        "dropped_attributes": ["dob"],
    },
    "override": {"requested": {"agent": "checkin"}, "applied": True, "rejected_reason": None},
    "rules": [{"rule_id": "rule-1", "matched": False, "first_failed_leaf": "callee.attributes.segment in [basic]"}],
    "chosen": {
        "source": "lookup_override",
        "rank": 2,
        "agent_version_id": AGENT_VERSION_ID,
        "persona_version_id": PERSONA_VERSION_ID,
        "language": "hi-IN",
    },
    "warnings": ["rule_agent_direction_mismatch"],
    "candidates": [
        {"contact_id": CONTACT_ID, "agent_version_id": AGENT_VERSION_ID, "rule_id": "rule-1"},
        {"contact_id": None, "agent_version_id": None, "rule_id": None},
    ],
}
COMPLIANCE_MINIMAL = {"purpose": "service", "recording": False, "disclosure_template_version": DISCLOSURE_VERSION}
COMPLIANCE_FULL = {
    "purpose": "service",
    "recording": True,
    "disclosure_template_version": DISCLOSURE_VERSION,
    "outcome": "rescheduled",
    "reason_code": "outside_window",
    "warnings": ["a2p_declaration_draft"],
}


def prepared(callee: dict, decision: dict, compliance: dict, compiled: dict) -> dict:
    digest = config_hash(CompiledCall.model_validate(compiled))
    return {
        "callee": callee,
        "decision": decision,
        "compliance": compliance,
        "compiled": compiled,
        "config_hash": digest,
    }


AUTH_USER_FULL = {"id": TENANT_ID, "email": "a@x.test", "display_name": "Asha", "is_platform_admin": True}
AUTH_MEMBERSHIP = {"tenant_id": TENANT_ID, "slug": "acme", "role": "editor", "status": "frozen"}
AUTH_SESSION_FULL = {
    "id": CALL_ID,
    "current": True,
    "created_at": PUBLISHED_AT,
    "last_seen_at": PUBLISHED_AT,
    "ip": "127.0.0.1",
    "user_agent": "tests",
}
VERSION_SUMMARY_FULL = {
    "id": AGENT_VERSION_ID,
    "version_no": 2,
    "config_hash": CONFIG_HASH,
    "published_at": PUBLISHED_AT,
    "published_by_email": "owner@example.test",
}
AUTH_MEMBER_FULL = {
    "user_id": CONTACT_ID,
    "email": "member@example.test",
    "display_name": "Asha",
    "status": "active",
    "role": "admin",
    "created_at": PUBLISHED_AT,
}
AUTH_TENANT_FULL = {
    "id": TENANT_ID,
    "slug": "acme",
    "legal_name": "Acme Test Pvt Ltd",
    "status": "active",
    "personal_data_enabled": True,
}
AUTH_API_KEY_FULL = {
    "id": SECRET_ID,
    "prefix": "kh_test_ab",
    "name": "ci",
    "scopes": ["calls:write"],
    "created_at": PUBLISHED_AT,
    "last_used_at": PUBLISHED_AT,
    "revoked_at": PUBLISHED_AT,
}


NUMBER_VIEW_FULL = {
    "id": SECRET_ID,
    "e164": "+919000000021",
    "alias": "Helpline",
    "carrier_account_id": TENANT_ID,
    "series": "landline_10d",
    "purposes": ["service", "transactional"],
    "inbound_enabled": True,
    "inbound_default_agent_id": PERSONA_ID,
    "inbound_reserve_slots": 2,
    "paused_at": PUBLISHED_AT,
}

CALL_SUMMARY_FULL = {
    "id": CALL_ID,
    "direction": "outbound",
    "status": "ended",
    "ended_reason": "goals_met",
    "from_e164": "+919000000021",
    "to_e164": "+919000000022",
    "agent_version_id": AGENT_VERSION_ID,
    "requested_at": PUBLISHED_AT,
    "answered_at": PUBLISHED_AT,
    "ended_at": PUBLISHED_AT,
    "billable_seconds": 42,
    "cost_inr": "3.25",
    "is_test": False,
}
CALL_SUMMARY_MINIMAL = {
    "id": CALL_ID,
    "direction": "web",
    "status": "queued",
    "ended_reason": None,
    "from_e164": None,
    "to_e164": None,
    "agent_version_id": None,
    "requested_at": PUBLISHED_AT,
    "answered_at": None,
    "ended_at": None,
    "billable_seconds": None,
    "cost_inr": None,
    "is_test": True,
}
CALL_DETAIL_FULL = CALL_SUMMARY_FULL | {
    "latency": {"ttfa_ms": 900},
    "usage": {"llm_tokens": 1200},
    "recording_status": "uploaded",
    "persona_version_id": PERSONA_VERSION_ID,
    "webhook_deliveries": [{"event_type": "call.ended", "status": "delivered", "attempt": 1, "last_status_code": 200}],
}
AUDIT_ENTRY_FULL = {
    "id": SECRET_ID,
    "created_at": PUBLISHED_AT,
    "actor_kind": "user",
    "actor_id": CONTACT_ID,
    "actor_email": "admin@example.test",
    "action": "call.viewed",
    "resource_type": "call",
    "resource_id": CALL_ID,
    "before": {"alias": "a"},
    "after": {"alias": "b"},
    "ip": "127.0.0.1",
}
AUDIT_ENTRY_MINIMAL = {
    "id": SECRET_ID,
    "created_at": PUBLISHED_AT,
    "actor_kind": "system",
    "actor_id": None,
    "actor_email": None,
    "action": "number.registered",
    "resource_type": "number",
    "resource_id": None,
    "before": None,
    "after": None,
    "ip": None,
}
RULE_ID = "0199a6f0-0000-7000-8000-000000000090"
RULE_FULL = {
    "id": RULE_ID,
    "name": "Premium members inbound",
    "enabled": False,
    "conditions": {
        "all": [
            {"field": "call.direction", "op": "eq", "value": "inbound"},
            {
                "any": [
                    {"field": "callee.attributes.segment", "op": "in", "value": ["premium", "gold"]},
                    {"field": "call.local_time", "op": "time_between", "value": ["22:00", "06:00"]},
                ]
            },
            {"not": {"field": "lookup.outcome", "op": "missing"}},
        ]
    },
    "agent_id": AGENT_ID,
    "persona_id": PERSONA_ID,
    "variables": {"priority": "high", "tier": 2, "ratio": 0.5, "vip": True},
}
RULE_MINIMAL = {
    "name": "Everyone",
    "conditions": {"field": "callee.found", "op": "exists"},
    "agent_id": AGENT_ID,
}
RULE_ISSUE = {
    "loc": ["rules", 0, "conditions", "all", 0, "op"],
    "code": "rule_agent_direction_mismatch",
    "message": "agent takes inbound calls only",
    "severity": "warning",
}
LOOKUP_REQUEST_FULL = {
    "version": "2026-10-01",
    "request_id": "req_0192f3a1c7b24e0f9a1d",
    "call": {
        "id": CALL_ID,
        "direction": "outbound",
        "from": "+919000000021",
        "to": "+919000000002",
        "number_id": PHONE_NUMBER_ID,
        "campaign": {"id": TENANT_ID, "name": "October check-ins"},
        "is_test": True,
    },
    "contact": {"phone": "+919000000002", "external_id": "crm-1001", "contact_id": CONTACT_ID},
}
LOOKUP_CONTACT_FULL = {
    "external_id": "crm-1001",
    "name": "Demo Contact",
    "first_name": "Demo",
    "language": "hi-IN",
    "timezone": "Asia/Kolkata",
    "attributes": {"segment": "premium", "visits": 4},
}
CONTACT_VIEW_FULL = {
    "id": CONTACT_ID,
    "phone_e164": "+919000000002",
    "external_id": "crm-1001",
    "name": "Demo Contact",
    "language": "hi-IN",
    "timezone": "Asia/Kolkata",
    "attributes": {"segment": "premium"},
    "source": "csv",
    "calls_count": 3,
    "last_called_at": PUBLISHED_AT,
    "last_outcome": "completed",
    "created_at": PUBLISHED_AT,
    "updated_at": PUBLISHED_AT,
}
CONTACT_VIEW_MINIMAL = CONTACT_VIEW_FULL | {
    "external_id": None,
    "name": None,
    "language": None,
    "timezone": None,
    "attributes": {},
    "source": "unknown",
    "calls_count": 0,
    "last_called_at": None,
    "last_outcome": None,
}
CONTACT_UPSERT_FULL = {
    "phone": "90000 00002",
    "external_id": "crm-1001",
    "name": "Demo Contact",
    "language": "hi-IN",
    "timezone": "Asia/Kolkata",
    "attributes": {"segment": "premium", "visits": 4, "dob": None},
}
LOOKUP_VIEW_FULL = {
    "id": SECRET_ID,
    "url": "https://crm.example.test/kahiye/lookup",
    "auth_type": "header",
    "header_name": "X-Api-Key",
    "enabled": True,
    "conformance_passed_at": PUBLISHED_AT,
    "signing_secret": "whsec_test",
}

FULL: dict[type[Contract], dict[str, Any]] = {
    TurnProfileRef: {"name": "pstn_c", "version": 1},
    HoursWindow: {"days": ["mon", "tue", "wed", "thu", "fri"], "start": "09:00", "end": "18:00"},
    TurnProfile: TURN_PROFILE_FULL,
    Faults: FAULTS_FULL,
    PersonaConfig: PERSONA_FULL,
    AgentConfig: AGENT_FULL,
    CompiledCall: COMPILED_FULL,
    CallRequest: CALL_REQUEST_FULL,
    CallSetupInputs: CALL_SETUP_FULL,
    CalleeContext: CALLEE_FULL,
    RoutingDecision: DECISION_FULL,
    ComplianceSnapshot: COMPLIANCE_FULL,
    PreparedCall: prepared(CALLEE_FULL, DECISION_FULL, COMPLIANCE_FULL, COMPILED_FULL),
    CallTokenClaims: {"call_id": CALL_ID, "tenant_id": TENANT_ID, "exp": 1790500576, "kid": 255, "purpose": "callback"},
    PrerenderJob: {"tenant_id": TENANT_ID, "agent_id": AGENT_VERSION_ID},
    PostCallJob: {"call_id": CALL_ID, "tenant_id": TENANT_ID},
    DialJob: {"call_id": CALL_ID, "tenant_id": TENANT_ID},
    FallbackJob: {"tenant_id": TENANT_ID},
    CallContact: {"external_id": "crm-42"},
    CallCreate: CALL_CREATE_FULL,
    CallAccepted: {"id": CALL_ID, "status": "queued", "not_before": NOT_BEFORE},
    TestCallCreate: TEST_CALL_FULL,
    TestCallStarted: {
        "call_id": CALL_ID,
        "offer_url": "http://127.0.0.1:8101/webrtc/r1/offer?token=t",
        "expires_at": NOT_BEFORE,
    },
    WebRTCOffer: {"sdp": "v=0", "type": "offer", "pc_id": "pc-1", "restart_pc": True},
    IceCandidateIn: ICE_CANDIDATE_FULL,
    IcePatch: {"pc_id": "pc-1", "candidates": [ICE_CANDIDATE_FULL]},
    ConfigCreate: {"slug": "checkin", "name": "Check-in", "config": {"instructions": "Check in."}},
    DraftPut: {"config": {"instructions": "Check in."}},
    ConfigResource: CONFIG_RESOURCE_FULL,
    PublishResult: {
        "version_id": AGENT_VERSION_ID,
        "version_no": 2,
        "config_hash": CONFIG_HASH,
        "warnings": ["identity.check none with memory.write writes memory without confirming identity"],
    },
    VersionSummary: {
        "id": AGENT_VERSION_ID,
        "version_no": 2,
        "config_hash": CONFIG_HASH,
        "published_at": PUBLISHED_AT,
        "published_by_email": "owner@example.test",
    },
    RollbackBody: {"version_id": AGENT_VERSION_ID},
    PreviewRequest: PREVIEW_REQUEST_FULL,
    PreviewResponse: {
        "routing_trace": DECISION_FULL,
        "compiled": COMPILED_FULL,
        "config_hash": CONFIG_HASH,
        "warnings": ["rule_agent_direction_mismatch"],
    },
    WebhookContact: {"id": CONTACT_ID, "external_id": "crm-1001"},
    CallEscalatedData: ESCALATED_FULL,
    WebhookEvent: WEBHOOK_EVENT_FULL,
    LoginBody: {"email": "a@x.test", "password": "pw"},
    MembershipView: AUTH_MEMBERSHIP,
    UserView: AUTH_USER_FULL,
    Me: {"user": AUTH_USER_FULL, "memberships": [AUTH_MEMBERSHIP]},
    SessionView: AUTH_SESSION_FULL,
    PasswordChange: {"current_password": "old", "new_password": "new"},
    ResetRequest: {"email": "a@x.test"},
    ResetConfirm: {"token": "t", "new_password": "new"},
    InviteAccept: {"token": "t", "password": "pw", "display_name": "Asha"},
    DeliverJob: {"delivery_id": DELIVERY_ID, "tenant_id": TENANT_ID},
    InvitationCreate: {"email": "new@example.test", "role": "viewer"},
    InvitationResult: {"member": AUTH_MEMBER_FULL, "email_sent": True},
    MemberPatch: {"role": "analyst"},
    MemberView: AUTH_MEMBER_FULL,
    TenantCreate: {
        "slug": "acme",
        "legal_name": "Acme Test Pvt Ltd",
        "sector": "utilities",
        "timezone": "Asia/Kolkata",
        "default_locale": "en-IN",
        "owner_email": "owner@example.test",
    },
    TenantView: AUTH_TENANT_FULL,
    TenantCreated: AUTH_TENANT_FULL | {"owner": AUTH_MEMBER_FULL, "email_sent": True},
    TenantPatch: {"status": "suspended", "personal_data_enabled": False},
    ApiKeyCreate: {"name": "ci", "scopes": ["calls:write"]},
    ApiKeyView: AUTH_API_KEY_FULL,
    ApiKeyCreated: {"key": AUTH_API_KEY_FULL, "secret": "kh_test_secret"},
    VersionDetail: VERSION_SUMMARY_FULL | {"config": {"name": "C"}},
    AudioReadiness: {
        "persona_version_id": PERSONA_VERSION_ID,
        "persona_slug": "asha",
        "locale": "hi-IN",
        "ready": 3,
        "pending": 2,
        "failed": 1,
        "missing": 4,
    },
    VoiceOption: {"speaker": "anushka", "label": "Anushka", "gender": "female", "locales": ["hi-IN", "en-IN"]},
    CarrierAccountView: {"id": SECRET_ID, "provider": "plivo", "auth_id": "MAXXXXXXXXXXXXXXXXXX"},
    NumberRegister: {
        "e164": "+919000000021",
        "alias": "Helpline",
        "carrier_account_id": TENANT_ID,
        "series": "landline_10d",
        "purposes": ["service"],
        "inbound_reserve_slots": 5,
        "inbound_default_agent_id": PERSONA_ID,
    },
    NumberPatch: {
        "alias": "Helpline",
        "inbound_reserve_slots": 5,
        "inbound_enabled": True,
        "inbound_default_agent_id": PERSONA_ID,
        "paused": False,
    },
    NumberView: NUMBER_VIEW_FULL,
    CallSummary: CALL_SUMMARY_FULL,
    CallPage: {"items": [CALL_SUMMARY_FULL], "next_cursor": "MjAyNnxpZA"},
    CallDetail: CALL_DETAIL_FULL,
    CallSensitive: {
        "turns": [
            {
                "seq": 1,
                "role": "assistant",
                "source": "llm",
                "spoken_text": "Namaste",
                "interrupted": False,
                "t_start_ms": 0,
                "t_end_ms": 900,
                "node": "greet",
                "language": "hi-IN",
                "latency_ms": 700,
            }
        ],
        "events": [{"seq": 1, "type": "llm.context_initial", "payload": {"messages": []}, "created_at": PUBLISHED_AT}],
        "routing_trace": {"matched": "default"},
        "compiled": {"plan_schema_version": 1},
        "fields": {"interested": True},
    },
    RecordingUrl: {"url": "https://storage.example.test/rec.wav?X-Amz-Expires=300", "expires_at": PUBLISHED_AT},
    AuditEntry: AUDIT_ENTRY_FULL,
    AuditPage: {"items": [AUDIT_ENTRY_FULL], "next_cursor": "MjAyNnxpZA"},
    VoiceSample: {
        "locale": "hi-IN",
        "voice": {
            "provider": "sarvam",
            "model": "bulbul:v3",
            "speaker": "anushka",
            "pace": 1.0,
            "temperature": 0.5,
        },
        "text": "Namaste",
    },
    RoutingRule: RULE_FULL,
    RuleSetPut: {
        "rules": [RULE_FULL, RULE_MINIMAL | {"id": None, "enabled": True, "persona_id": None, "variables": {}}],
        "default_agent_id": AGENT_ID,
    },
    RuleSetView: {"ruleset_version": 4, "rules": [RULE_FULL], "default_agent_id": AGENT_ID, "warnings": [RULE_ISSUE]},
    RuleSetRevision: {
        "ruleset_version": 3,
        "replaced_at": PUBLISHED_AT,
        "actor_kind": "user",
        "actor_label": "owner@example.test",
        "rules": [RULE_FULL],
        "default_agent_id": AGENT_ID,
    },
    RoutingField: {
        "field": "callee.source",
        "type": "enum",
        "ops": ["eq", "neq", "in", "not_in", "exists", "missing"],
        "enum_values": ["upload", "lookup", "both", "none"],
        "label": "Callee source",
    },
    LookupRequest: LOOKUP_REQUEST_FULL,
    LookupResponse: {
        "found": True,
        "contact": LOOKUP_CONTACT_FULL,
        "candidates": [LOOKUP_CONTACT_FULL, LOOKUP_CONTACT_FULL | {"external_id": "crm-1002"}],
        "routing": {"agent": "checkin", "persona": "demo_voice"},
        "variables": {"next_visit_date": "2026-10-02", "visits": 4, "ratio": 0.5, "vip": True},
    },
    ContactAttributeDef: {
        "key": "segment",
        "type": "enum",
        "enum_values": ["basic", "premium"],
        "label": "Segment",
        "prompt_visible": True,
        "sensitive": True,
        "pii": True,
    },
    ContactUpsert: CONTACT_UPSERT_FULL,
    ContactView: CONTACT_VIEW_FULL,
    ContactPage: {"items": [CONTACT_VIEW_FULL], "next_cursor": "MjAyNnxpZA"},
    BulkUpsert: {"contacts": [CONTACT_UPSERT_FULL]},
    ImportReport: {
        "inserted": 3,
        "updated": 2,
        "adopted": 1,
        "merged": 1,
        "rejected": 1,
        "issues": [{"row": 4, "code": "phone_invalid", "message": "not a phone number", "field": "phone"}],
        "ignored_columns": ["notes"],
    },
    LookupIntegrationPut: {
        "url": "https://crm.example.test/kahiye/lookup",
        "auth": {"type": "header", "header_name": "X-Api-Key", "token": "tok_test"},
    },
    LookupIntegrationView: LOOKUP_VIEW_FULL,
    ConformanceReport: {
        "passed": False,
        "cases": [
            {"name": "matched", "passed": True, "detail": "ok"},
            {"name": "unmatched", "passed": False, "detail": "expected found=false"},
        ],
        "checked_at": PUBLISHED_AT,
    },
}
MINIMAL: dict[type[Contract], dict[str, Any]] = {
    TurnProfileRef: {"name": "pstn_c", "version": 1},
    HoursWindow: {"days": ["sun"], "start": "10:00", "end": "11:00"},
    TurnProfile: PSTN_B,
    Faults: {"lookup_hang": True},
    PersonaConfig: PERSONA_MINIMAL,
    AgentConfig: AGENT_MINIMAL,
    CompiledCall: COMPILED_MINIMAL,
    CallRequest: {"source": "api"},
    CallSetupInputs: CALL_SETUP_MINIMAL,
    CalleeContext: {},
    RoutingDecision: DECISION_MINIMAL,
    ComplianceSnapshot: COMPLIANCE_MINIMAL,
    PreparedCall: prepared({}, DECISION_MINIMAL, COMPLIANCE_MINIMAL, COMPILED_MINIMAL),
    CallTokenClaims: {"call_id": CALL_ID, "tenant_id": TENANT_ID, "exp": 0, "kid": 0, "purpose": "media"},
    PrerenderJob: {"tenant_id": TENANT_ID},
    PostCallJob: {"call_id": CALL_ID, "tenant_id": TENANT_ID},
    DialJob: {"call_id": CALL_ID, "tenant_id": TENANT_ID},
    FallbackJob: {"tenant_id": TENANT_ID},
    CallContact: {},
    CallCreate: {"to": "+919000000002"},
    CallAccepted: {"id": CALL_ID, "status": "queued", "not_before": NOT_BEFORE},
    TestCallCreate: {"agent_id": AGENT_ID},
    TestCallStarted: {
        "call_id": CALL_ID,
        "offer_url": "http://127.0.0.1:8101/webrtc/r1/offer?token=t",
        "expires_at": NOT_BEFORE,
    },
    WebRTCOffer: {"sdp": "v=0", "type": "offer"},
    IceCandidateIn: {"candidate": "c", "sdp_mid": None, "sdp_mline_index": None},
    IcePatch: {"pc_id": "pc-1", "candidates": []},
    ConfigCreate: {"slug": "c", "name": "C", "config": {}},
    DraftPut: {"config": {}},
    ConfigResource: CONFIG_RESOURCE_FULL | {"current_version_id": None, "current_version_no": None},
    PublishResult: {"version_id": AGENT_VERSION_ID, "version_no": 1, "config_hash": CONFIG_HASH, "warnings": []},
    VersionSummary: {
        "id": AGENT_VERSION_ID,
        "version_no": 1,
        "config_hash": CONFIG_HASH,
        "published_at": PUBLISHED_AT,
        "published_by_email": None,
    },
    RollbackBody: {"version_id": AGENT_VERSION_ID},
    PreviewRequest: {"direction": "outbound"},
    PreviewResponse: {
        "routing_trace": DECISION_MINIMAL,
        "compiled": COMPILED_MINIMAL,
        "config_hash": CONFIG_HASH,
        "warnings": [],
    },
    WebhookContact: {"id": CONTACT_ID},
    CallEscalatedData: ESCALATED_MINIMAL,
    WebhookEvent: WEBHOOK_EVENT_FULL | {"data": ESCALATED_MINIMAL},
    DeliverJob: {"delivery_id": DELIVERY_ID, "tenant_id": TENANT_ID},
    LoginBody: {"email": "a@x.test", "password": "pw"},
    MembershipView: AUTH_MEMBERSHIP,
    UserView: AUTH_USER_FULL | {"display_name": None, "is_platform_admin": False},
    Me: {"user": AUTH_USER_FULL | {"display_name": None}, "memberships": []},
    SessionView: AUTH_SESSION_FULL | {"ip": None, "user_agent": None, "current": False},
    PasswordChange: {"current_password": "old", "new_password": "new"},
    ResetRequest: {"email": "a@x.test"},
    ResetConfirm: {"token": "t", "new_password": "new"},
    InviteAccept: {"token": "t", "password": "pw", "display_name": "A"},
    InvitationCreate: {"email": "new@example.test", "role": "viewer"},
    InvitationResult: {"member": AUTH_MEMBER_FULL | {"display_name": None}, "email_sent": False},
    MemberPatch: {"role": "analyst"},
    MemberView: AUTH_MEMBER_FULL | {"display_name": None},
    TenantCreate: {
        "slug": "acme",
        "legal_name": "A",
        "sector": "other",
        "timezone": "UTC",
        "default_locale": "en-IN",
        "owner_email": "o@x.test",
    },
    TenantView: AUTH_TENANT_FULL,
    TenantCreated: AUTH_TENANT_FULL | {"owner": AUTH_MEMBER_FULL | {"display_name": None}, "email_sent": False},
    TenantPatch: {},
    ApiKeyCreate: {"name": "ci", "scopes": ["calls:write"]},
    ApiKeyView: AUTH_API_KEY_FULL | {"last_used_at": None, "revoked_at": None},
    ApiKeyCreated: {
        "key": AUTH_API_KEY_FULL | {"last_used_at": None, "revoked_at": None},
        "secret": "kh_test_secret",
    },
    VersionDetail: VERSION_SUMMARY_FULL | {"published_by_email": None, "config": {}},
    AudioReadiness: {
        "persona_version_id": PERSONA_VERSION_ID,
        "persona_slug": "asha",
        "locale": "hi-IN",
        "ready": 0,
        "pending": 0,
        "failed": 0,
        "missing": 0,
    },
    VoiceOption: {"speaker": "anushka", "label": "Anushka", "gender": "male", "locales": []},
    CarrierAccountView: {"id": SECRET_ID, "provider": "plivo", "auth_id": "MAXXXXXXXXXXXXXXXXXX"},
    NumberRegister: {
        "e164": "+919000000021",
        "carrier_account_id": TENANT_ID,
        "series": "landline_10d",
        "purposes": ["service"],
    },
    NumberPatch: {},
    NumberView: NUMBER_VIEW_FULL | {"alias": None, "inbound_default_agent_id": None, "paused_at": None},
    CallSummary: CALL_SUMMARY_MINIMAL,
    CallPage: {"items": [], "next_cursor": None},
    CallDetail: CALL_SUMMARY_MINIMAL
    | {
        "latency": None,
        "usage": None,
        "recording_status": "none",
        "persona_version_id": None,
        "webhook_deliveries": [],
    },
    CallSensitive: {"turns": [], "events": [], "routing_trace": None, "compiled": None, "fields": {}},
    RecordingUrl: {"url": "https://storage.example.test/rec.wav", "expires_at": PUBLISHED_AT},
    AuditEntry: AUDIT_ENTRY_MINIMAL,
    AuditPage: {"items": [], "next_cursor": None},
    VoiceSample: {"locale": "hi-IN", "voice": {"speaker": "anushka"}, "text": "Namaste"},
    RoutingRule: RULE_MINIMAL,
    RuleSetPut: {"rules": [], "default_agent_id": AGENT_ID},
    RuleSetView: {"ruleset_version": 0, "rules": [], "default_agent_id": AGENT_ID, "warnings": []},
    RuleSetRevision: {
        "ruleset_version": 1,
        "replaced_at": PUBLISHED_AT,
        "actor_kind": "system",
        "actor_label": None,
        "rules": [],
        "default_agent_id": AGENT_ID,
    },
    RoutingField: {"field": "call.weekday", "type": "weekday", "ops": ["weekday_in"], "label": "Weekday"},
    LookupRequest: LOOKUP_REQUEST_FULL
    | {
        "call": LOOKUP_REQUEST_FULL["call"] | {"from": None, "to": None, "number_id": None, "is_test": False},
        "contact": {"phone": "+919000000002", "external_id": None, "contact_id": None},
    },
    LookupResponse: {},
    ContactAttributeDef: {"key": "visits", "type": "number", "label": "Visits"},
    ContactUpsert: {"phone": "+919000000002"},
    ContactView: CONTACT_VIEW_MINIMAL,
    ContactPage: {"items": [], "next_cursor": None},
    BulkUpsert: {"contacts": [{"phone": "+919000000002"}]},
    ImportReport: {
        "inserted": 0,
        "updated": 0,
        "adopted": 0,
        "merged": 0,
        "rejected": 0,
        "issues": [],
        "ignored_columns": [],
    },
    LookupIntegrationPut: {"url": "https://crm.example.test/lookup"},
    LookupIntegrationView: LOOKUP_VIEW_FULL
    | {"auth_type": "none", "header_name": None, "enabled": False, "conformance_passed_at": None},
    ConformanceReport: {"passed": True, "cases": [], "checked_at": PUBLISHED_AT},
}
