import re
from pathlib import Path

import pytest

RUNBOOKS = Path(__file__).resolve().parents[3] / "docs/runbooks"
BREACH = [
    "# Runbook: personal data breach",
    "## When this applies",
    "## 1. Detect and record",
    "## 2. Contain",
    "## 3. Notify the tenant immediately",
    "## 4. Tenant notice template (affected people, without delay)",
    "## 5. Board report template (within 72 hours)",
    "## 6. CERT-In report (within 6 hours)",
    "## 7. Close out",
]
CREDENTIAL = [
    "# Runbook: credential compromise",
    "## When this applies",
    "## 1. Contain",
    "## 2. Rotate within 3 business days",
    "## 3. Police complaint within 3 business days",
    "## 4. Review headers and templates within 10 business days",
    "## 5. Per-credential rotation steps",
    "### Plivo auth token",
    "### Provider API keys",
    "### Database role passwords",
    "### Token keys",
    "### Phone-HMAC key",
    "### CSRF key",
    "### Tenant API keys",
    "### KMS key",
    "### GHCR read token",
    "## 6. Record and close",
]

REAL_LINE = [
    "# Runbook: real-line calls (sub-project 2)",
    "## 1. Network preflight",
    "## 2. Choose the variant",
    "## 3. Place the calls",
    "## 4. The echo case",
    "## 5. Fault drills",
    "## 6. Review",
    "## 7. Report",
]
AGENTS_LIVE = [
    "# Runbook: agents live (sub-project 3)",
    "## 1. Budget and network preflight",
    "## 2. Reset, migrate, seed and publish",
    "## 3. The sandbox",
    "## 4. Drills",
    "### 4.1 Two agents through the API",
    "### 4.2 switch_language",
    "### 4.3 transfer_to_human",
    "### 4.4 Opt-out phrase with the tool dropped",
    "### 4.5 Escalation phrase and the sandbox",
    "### 4.6 A spoken don't-record request",
    "### 4.7 Talking over the disclosure",
    "### 4.8 The pre-disclosure hello (outbound)",
    "## 5. Echo case",
    "## 6. Faults hygiene",
    "## 7. Report",
]


def read(name: str) -> str:
    return (RUNBOOKS / name).read_text(encoding="utf-8")


def headings(text: str) -> list[str]:
    prose = re.sub(r"^```.*?^```", "", text, flags=re.MULTILINE | re.DOTALL)
    return [line for line in prose.splitlines() if re.match(r"#{1,3} ", line)]


@pytest.mark.parametrize(
    "name, expected",
    [
        ("breach.md", BREACH),
        ("credential-compromise.md", CREDENTIAL),
        ("real-line-calls.md", REAL_LINE),
        ("agents-live.md", AGENTS_LIVE),
    ],
    ids=["breach", "credential-compromise", "real-line-calls", "agents-live"],
)
def test_runbooks_have_the_required_sections(name, expected):
    assert headings(read(name)) == expected


def test_runbooks_name_the_legal_clocks():
    breach = read("breach.md")
    credential = read("credential-compromise.md")
    for clock in ("immediately", "without delay", "72 hours", "6 hours"):
        assert clock in breach
    for clock in ("3 business days", "10 business days"):
        assert clock in credential


def test_credential_runbook_names_the_real_commands_and_variables():
    credential = read("credential-compromise.md")
    for needle in (
        "kahiye api-keys revoke --prefix",
        "kahiye api-keys create --tenant",
        "kahiye bootstrap-db",
        "kahiye seed-dev",
        "KAHIYE_TOKEN_ACTIVE_KID",
        "KAHIYE_TOKEN_KEY_",
        "KAHIYE_PHONE_HMAC_KEY",
        "KAHIYE_CSRF_KEY",
        "/kahiye/{env}/",
    ):
        assert needle in credential


def test_real_line_runbook_names_the_preflight_commands_and_the_2026_10_06_finding():
    preflight = read("real-line-calls.md").split("## 2.")[0]
    for needle in (
        "networkQuality -s",
        "ping -c 100 -i 0.2 8.8.8.8",
        "0.0% packet loss",
        "2026-10-06",
        "10-15% packet loss",
        "1.8 Mbps downlink",
        "about 19 messages a second instead of 50",
        "the bot heard nothing",
        "media_in_per_s_p5",
        "media_rate_low",
    ):
        assert needle in preflight


def test_real_line_runbook_names_the_real_commands():
    runbook = read("real-line-calls.md")
    for needle in (
        "kahiye turn-profile set --number",
        "kahiye smoke-call --tenant demo --to",
        "_turn_profile_override",
        "kahiye faults set --number",
        '{"stt_fail_after_s": 20}',
        '{"llm_ttft_delay_s": 5}',
        "evals/stt_replay.py --wav",
        "fetch_recording.py",
        'trash "$TMPDIR/<call_id>.wav"',
        "kahiye turn-report --tenant demo --since",
        "docs/experiments/sp2-real-line/review.csv",
        "call_id,cell,carrier,handset,setting,echo_case,false_interruptions,missed_barge_ins,"
        "truncated_short_replies,abandoned_turns,notes",
    ):
        assert needle in runbook


def test_agents_live_runbook_has_its_sections_and_commands():
    runbook = read("agents-live.md")
    preflight = runbook.split("## 2.")[0]
    for needle in (
        "networkQuality -s",
        "ping -c 100 -i 0.2 8.8.8.8 | tail -2",
        "media_in_per_s_p5 >= 45",
        "media_rate_low",
    ):
        assert needle in preflight
    for needle in (
        "pg_dump -U postgres -d kahiye",
        'test -s "$TMPDIR/kahiye-before-sp3.dump"',
        "models[kind].model_validate(json.loads(config))",
        "pg_restore -U postgres -d postgres --create",
        "uv run kahiye migrate",
        'uv run kahiye seed-dev --number "$DEV_DID" --fallback-e164 "$HUMAN" --webhook-url',
        "uv run kahiye api-keys create --tenant demo --name sp3-publish --scopes config:write",
        '../examples/agents/publish.py \\\n  --transfer-e164 "$HUMAN" --urgent-e164 "$URGENT"',
        'KAHIYE_API_KEY="$SP3_PUBLISH_KEY"',
        "uv run kahiye audio prerender --tenant demo",
        "delete from app.dnc_entries where call_id = '$CALL_ID' and source = 'in_call_phrase'",
        'smoke-call --tenant demo --to "$ECHO_PHONE" --agent checkin',
        "uv run uvicorn webhook_sink:app --app-dir ../examples/webhook-sink --host 127.0.0.1 --port 8787",
        "ngrok http 8787",
        '"_faults": {"drop_tool_calls": ["opt_out"]}',
        '"_faults": {"drop_tool_calls": ["escalate"]}',
        '"_faults": {"drop_tool_calls": ["decline_recording"]}',
        "export CALL_ID=",
        "escalation_paged",
        "phrase_echo_suppressed",
        "opener_gate_dropped",
        'uv run kahiye faults set --number "$DEV_DID" --clear',
        "docs/experiments/sp3-agents/results.md",
    ):
        assert needle in runbook
    results = (RUNBOOKS.parent / "experiments/sp3-agents/results.md").read_text(encoding="utf-8")
    for row in range(1, 10):
        assert f"\n| {row} | " in results
