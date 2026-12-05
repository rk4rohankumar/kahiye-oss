from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

from compile_fixtures import compile_inputs
from factories import insert_call, insert_tenant
from sqlalchemy import insert, select, update

from kahiye.compiler import compile_call
from kahiye.contracts import AgentConfig, CalleeContext, CompiledCall
from kahiye.contracts.callsetup import CalleeCandidate
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.runtime import Call, Contact
from kahiye.engine.session import CallSession
from kahiye.engine.socket import ClaimedCall
from kahiye.engine.tools.builtins import bind_identity
from kahiye.telephony.base import CarrierCreds

AGENT_A, AGENT_B = UUID(int=0xA), UUID(int=0xB)
CREDS = CarrierCreds(UUID(int=9), "MAXXXXXXXXXXXXXXXXXX", "token", "https://plivo.invalid")


async def ambiguous_call(engine, *, second_routes_to: UUID = AGENT_A, is_test: bool = False) -> SimpleNamespace:
    tenant = await insert_tenant(engine, slug="acme")
    contacts = [new_id(), new_id()]
    async with tenant_tx(engine, tenant.tenant_id) as conn:
        for contact_id, name in zip(contacts, ("Asha Verma", "Ravi Kumar"), strict=True):
            await conn.execute(
                insert(Contact).values(
                    id=contact_id, tenant_id=tenant.tenant_id, phone_e164="+919000000002", name=name, source="csv"
                )
            )
    trace = {
        "inputs_digest": "sha256:test",
        "chosen": {"source": "rule", "rank": 3, "agent_version_id": str(AGENT_A), "language": "hi-IN"},
        "warnings": ["lookup_skipped"],
        "candidates": [
            {"contact_id": str(contacts[0]), "agent_version_id": str(AGENT_A), "rule_id": "r_first"},
            {"contact_id": str(contacts[1]), "agent_version_id": str(second_routes_to), "rule_id": "r_second"},
        ],
    }
    call_id = await insert_call(
        engine,
        tenant.tenant_id,
        direction="inbound",
        status="in_progress",
        is_test=is_test,
        routing_trace=trace,
        agent_version_id=tenant.agent_version_id,
    )
    callee = CalleeContext(
        source="upload",
        ambiguous=True,
        candidates=[
            CalleeCandidate(contact_id=contacts[0], name="Asha Verma", first_name="Asha"),
            CalleeCandidate(contact_id=contacts[1], name="Ravi Kumar", first_name="Ravi"),
        ],
    )
    plan = gate_plan(callee)
    info = plan.call.model_copy(update={"id": call_id, "tenant_id": tenant.tenant_id, "is_test": is_test})
    return SimpleNamespace(tenant_id=tenant.tenant_id, call_id=call_id, contacts=contacts, plan=plan, info=info)


def gate_plan(callee: CalleeContext) -> CompiledCall:
    agent = compile_inputs().agent.model_dump(mode="json") | {"memory": {"read": True}}
    return compile_call(compile_inputs(agent=AgentConfig.model_validate(agent), callee=callee))


def session_for(engine, world: SimpleNamespace, info: Any = None) -> CallSession:
    now = datetime.now(UTC)
    compiled = world.plan.model_copy(update={"call": info or world.info})
    call = ClaimedCall(world.call_id, world.tenant_id, "carrier-1", compiled, CREDS, now, now, None, None)
    deps = SimpleNamespace(db=engine, adapter=None, settings=None)
    return CallSession(cast(Any, deps), cast(Any, None), call)


def events(session: CallSession) -> list[tuple[str, dict[str, Any]]]:
    return [(row.type, row.payload) for row in session.record.events]


async def the_call(engine, world: SimpleNamespace) -> Any:
    async with tenant_tx(engine, world.tenant_id) as conn:
        return (await conn.execute(select(Call).where(Call.id == world.call_id))).one()


async def test_confirming_candidate_two_binds_its_contact(rw_engine):
    world = await ambiguous_call(rw_engine)
    session = session_for(rw_engine, world)
    await session.confirm_identity(2)
    row = await the_call(rw_engine, world)
    assert row.contact_id == world.contacts[1]
    assert row.routing_trace["warnings"] == ["lookup_skipped"]
    assert events(session) == [("identity_confirmed", {"candidate": 2, "contact_id": str(world.contacts[1])})]


async def test_mismatched_route_is_traced_and_agent_kept(rw_engine):
    world = await ambiguous_call(rw_engine, second_routes_to=AGENT_B)
    before = await the_call(rw_engine, world)
    session = session_for(rw_engine, world)
    await session.confirm_identity(2)
    row = await the_call(rw_engine, world)
    assert row.contact_id == world.contacts[1]
    assert row.agent_version_id == before.agent_version_id
    assert row.routing_trace["warnings"] == ["lookup_skipped", "identity_route_mismatch"]
    assert row.routing_trace["chosen"] == before.routing_trace["chosen"]
    assert events(session) == [
        ("identity_confirmed", {"candidate": 2, "contact_id": str(world.contacts[1])}),
        (
            "identity_route_mismatch",
            {"contact_id": str(world.contacts[1]), "would_route_agent_version_id": str(AGENT_B), "rule_id": "r_second"},
        ),
    ]


async def test_confirming_the_matching_candidate_reports_no_mismatch(rw_engine):
    world = await ambiguous_call(rw_engine, second_routes_to=AGENT_B)
    session = session_for(rw_engine, world)
    await session.confirm_identity(1)
    row = await the_call(rw_engine, world)
    assert (row.contact_id, row.routing_trace["warnings"]) == (world.contacts[0], ["lookup_skipped"])
    assert [kind for kind, _ in events(session)] == ["identity_confirmed"]


async def test_second_confirmation_does_not_rebind(rw_engine):
    world = await ambiguous_call(rw_engine, second_routes_to=AGENT_B)
    session = session_for(rw_engine, world)
    await session.confirm_identity(2)
    await session.confirm_identity(1)
    await session.confirm_identity(2)
    row = await the_call(rw_engine, world)
    assert row.contact_id == world.contacts[1]
    assert row.routing_trace["warnings"] == ["lookup_skipped", "identity_route_mismatch"]
    assert [kind for kind, _ in events(session)] == ["identity_confirmed", "identity_route_mismatch"]


async def test_bind_identity_returns_none_once_bound(rw_engine):
    world = await ambiguous_call(rw_engine)
    first = await bind_identity(
        rw_engine, tenant_id=world.tenant_id, call_id=world.call_id, contact_id=world.contacts[0]
    )
    again = await bind_identity(
        rw_engine, tenant_id=world.tenant_id, call_id=world.call_id, contact_id=world.contacts[1]
    )
    assert first is not None and first["mismatch"] is False
    assert first["route"] == {
        "contact_id": str(world.contacts[0]),
        "agent_version_id": str(AGENT_A),
        "rule_id": "r_first",
    }
    assert again is None
    assert (await the_call(rw_engine, world)).contact_id == world.contacts[0]


async def test_test_calls_record_the_confirmation_without_binding(rw_engine):
    world = await ambiguous_call(rw_engine, is_test=True)
    session = session_for(rw_engine, world)
    await session.confirm_identity(2)
    await session.confirm_identity(1)
    assert (await the_call(rw_engine, world)).contact_id is None
    assert events(session) == [("identity_confirmed", {"candidate": 2, "contact_id": str(world.contacts[1])})]


async def test_a_call_without_candidates_binds_nothing(rw_engine):
    world = await ambiguous_call(rw_engine)
    session = session_for(rw_engine, world, world.info.model_copy(update={"candidates": []}))
    await session.confirm_identity(1)
    assert (await the_call(rw_engine, world)).contact_id is None
    assert events(session) == []


async def test_a_passed_single_callee_gate_is_recorded_without_binding(rw_engine):
    world = await ambiguous_call(rw_engine)
    known = world.contacts[0]
    session = session_for(rw_engine, world, world.info.model_copy(update={"candidates": [], "contact_id": known}))
    await session.confirm_identity(None)
    await session.confirm_identity(None)
    row = await the_call(rw_engine, world)
    assert (row.contact_id, row.routing_trace["warnings"]) == (None, ["lookup_skipped"])
    assert events(session) == [("identity_confirmed", {"candidate": None, "contact_id": str(known)})]


async def test_a_contact_missing_from_the_trace_is_not_a_mismatch(rw_engine):
    world = await ambiguous_call(rw_engine, second_routes_to=AGENT_B)
    async with tenant_tx(rw_engine, world.tenant_id) as conn:
        trace = (await conn.execute(select(Call.routing_trace))).scalar_one()
        assert trace is not None
        await conn.execute(update(Call).values(routing_trace=trace | {"candidates": trace["candidates"][:1]}))
    session = session_for(rw_engine, world)
    await session.confirm_identity(2)
    row = await the_call(rw_engine, world)
    assert (row.contact_id, row.routing_trace["warnings"]) == (world.contacts[1], ["lookup_skipped"])
    assert [kind for kind, _ in events(session)] == ["identity_confirmed"]
    async with tenant_tx(rw_engine, world.tenant_id) as conn:
        await conn.execute(update(Call).values(contact_id=None))
    again = await bind_identity(
        rw_engine, tenant_id=world.tenant_id, call_id=world.call_id, contact_id=world.contacts[1]
    )
    assert again == {"mismatch": False, "route": None}


async def test_an_ended_call_is_never_bound(rw_engine):
    world = await ambiguous_call(rw_engine, second_routes_to=AGENT_B)
    async with tenant_tx(rw_engine, world.tenant_id) as conn:
        await conn.execute(update(Call).values(status="ended"))
    session = session_for(rw_engine, world)
    await session.confirm_identity(2)
    row = await the_call(rw_engine, world)
    assert (row.contact_id, row.routing_trace["warnings"]) == (None, ["lookup_skipped"])
    assert events(session) == []
