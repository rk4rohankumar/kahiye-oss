import asyncio
import json
import re
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID

import procrastinate
import psycopg
import publish
import pytest
from api_harness import make_api_deps
from live_server import serve

from kahiye.api.app import create_app
from kahiye.compiler import check_agent, check_persona, load_platform_texts
from kahiye.contracts import AgentConfig, PersonaConfig
from kahiye.jobs import app as jobs_app
from kahiye.tenants.api_keys import create_api_key
from kahiye.tenants.service import TenantIds, create_tenant
from kahiye.tenants.settings import TenantSettings

EXAMPLES = Path(publish.__file__).parent
FILES = ("persona.json", "checkin.json", "screener.json")
PERSONA_ID = UUID("00000000-0000-4000-8000-000000000099")
LINE = r"^(demo_voice|checkin|screener) v{n} sha256:[0-9a-f]{{64}}$"


def example(name: str) -> dict:
    return json.loads((EXAMPLES / name).read_text())


def agent(name: str) -> AgentConfig:
    return AgentConfig.model_validate(example(name)["config"] | {"default_persona_id": str(PERSONA_ID)})


@pytest.fixture
async def api(pg, rw_engine, auth_engine, monkeypatch) -> AsyncIterator[TenantIds]:
    tenant = await create_tenant(
        rw_engine,
        slug="acme",
        legal_name="Acme Pvt Ltd",
        sector="other",
        timezone="Asia/Kolkata",
        default_locale="hi-IN",
        internal=False,
        tenant_settings=TenantSettings(brand={"hi-IN": "Acme", "en-IN": "Acme"}),
    )
    key = await create_api_key(rw_engine, tenant.tenant_id, name="examples", scopes=("config:write",), env="test")
    connector = procrastinate.PsycopgConnector(conninfo=pg.app_rw_dsn, min_size=1, max_size=2)
    async with jobs_app.with_connector(connector).open_async() as jobs:
        deps = make_api_deps(pg, rw_engine, auth_engine, jobs)
        async with serve(create_app(deps.settings, deps=deps)) as port:
            monkeypatch.setenv("KAHIYE_API_URL", f"http://127.0.0.1:{port}")
            monkeypatch.setenv("KAHIYE_API_KEY", key.token)
            yield tenant


PUBLISHED = """
select p.slug, v.version_no, v.config from app.personas p join app.persona_versions v on v.persona_id = p.id
 where p.slug <> 'starter'
union all
select a.slug, v.version_no, v.config from app.agents a join app.agent_versions v on v.agent_id = a.id
 where a.slug <> 'starter'
 order by 1, 2
"""


def published(pg) -> list[tuple[str, int, dict]]:
    with psycopg.connect(pg.superuser_dsn) as conn:
        return conn.execute(PUBLISHED).fetchall()


async def run(*argv: str) -> int:
    return await asyncio.to_thread(publish.main, list(argv))


def printed(capsys) -> list[str]:
    return [line for line in capsys.readouterr().out.splitlines() if re.match(r"(demo_voice|checkin|screener) ", line)]


async def test_examples_publish_through_the_api(pg, api, capsys):
    assert await run() == 0
    lines = printed(capsys)
    assert [line.split()[0] for line in lines] == ["demo_voice", "checkin", "screener"]
    assert all(re.match(LINE.format(n=1), line) for line in lines)
    first = published(pg)
    assert [(slug, version) for slug, version, _ in first] == [("checkin", 1), ("demo_voice", 1), ("screener", 1)]
    persona_ids = {config["default_persona_id"] for slug, _, config in first if slug != "demo_voice"}
    with psycopg.connect(pg.superuser_dsn) as conn:
        [(demo_id,)] = conn.execute("select id::text from app.personas where slug = 'demo_voice'").fetchall()
    assert persona_ids == {demo_id}
    assert await run() == 0
    assert [line.split()[1] for line in printed(capsys)] == ["v2", "v2", "v2"]
    assert [(slug, version) for slug, version, _ in published(pg)] == [
        ("checkin", 1),
        ("checkin", 2),
        ("demo_voice", 1),
        ("demo_voice", 2),
        ("screener", 1),
        ("screener", 2),
    ]


async def test_publish_script_reports_api_errors(api, monkeypatch, capsys):
    monkeypatch.setenv("KAHIYE_API_KEY", "kh_test_000000000000_" + "x" * 43)
    assert await run() == 1
    assert capsys.readouterr().err == "unauthenticated: a valid API key is required: Authorization: Bearer <key>\n"
    monkeypatch.delenv("KAHIYE_API_URL")
    assert await run() == 2


async def test_publish_script_never_writes_numbers_to_disk(pg, api):
    before = {name: (EXAMPLES / name).read_bytes() for name in FILES}
    assert await run("--transfer-e164", "+919000000071", "--urgent-e164", "+919000000072") == 0
    assert {name: (EXAMPLES / name).read_bytes() for name in FILES} == before
    [checkin] = [config for slug, _, config in published(pg) if slug == "checkin"]
    assert [(t["label"], t["e164"]) for t in checkin["transfer"]["targets"]] == [
        ("Front desk", "+919000000071"),
        ("Urgent line", "+919000000072"),
    ]
    targets = example("checkin.json")["config"]["transfer"]["targets"]
    assert [t["e164"] for t in targets] == ["+919000000005", "+919000000004"]


def test_examples_pass_the_publish_checks():
    platform = load_platform_texts()
    persona = PersonaConfig.model_validate(example("persona.json")["config"])
    assert check_persona(persona, platform, escalation_phrases={}).errors == []
    for name in ("checkin.json", "screener.json"):
        report = check_agent(
            agent(name),
            persona,
            agent_name=example(name)["name"],
            brand={"hi-IN": "Acme", "en-IN": "Acme"},
            legal_name="Acme Pvt Ltd",
            constants={},
            escalation_phrases={},
            platform=platform,
        )
        assert (name, report.errors, report.warnings) == (name, [], [])


def test_screener_has_three_steps_exits_and_a_field_guard():
    screener = agent("screener.json")
    assert screener.flow is not None and screener.mode == "flow"
    assert (screener.flow.initial, list(screener.flow.nodes)) == ("intro", ["intro", "experience", "availability"])
    exits = {
        step: [(e.name, e.to, e.requires_fields) for e in node.exits] for step, node in screener.flow.nodes.items()
    }
    assert exits == {
        "intro": [("next", "experience", [])],
        "experience": [("next", "availability", ["years_experience"]), ("message", "take_message", [])],
        "availability": [],
    }
    assert [(f.key, f.type, f.collect_in_call) for f in screener.fields] == [
        ("years_experience", "number", True),
        ("available_from", "date", True),
    ]
    checkin = agent("checkin.json")
    assert (checkin.mode, checkin.escalation.enabled, checkin.tools.builtins.switch_language) == ("simple", True, True)
    assert [(t.label, t.urgent, t.hours) for t in checkin.transfer.targets] == [
        ("Front desk", False, "24x7"),
        ("Urgent line", True, "24x7"),
    ]
