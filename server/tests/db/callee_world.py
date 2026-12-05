"""Shared set-up for prepare_call's callee tests: Gate 0, declared attributes, contacts, rules and a lookup."""

from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from kahiye.callee.breaker import Breakers
from kahiye.callee.conformance import CaseResult, ConformanceReport
from kahiye.callee.contacts import by_key, load_defs, upsert_contact
from kahiye.callee.lookup import LookupClient
from kahiye.contracts.contacts import ContactUpsert
from kahiye.contracts.integrationsapi import LookupIntegrationPut
from kahiye.core.audit import SYSTEM
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.kms import Kms, LocalKms
from kahiye.core.models.config import ContactAttribute, RoutingRuleRow
from kahiye.core.models.runtime import Contact
from kahiye.core.models.telephony import PhoneNumber
from kahiye.core.models.tenancy import Tenant
from kahiye.core.safe_http import SafeHttp
from kahiye.tenants.integrations import mark_conformance, put_lookup

KMS = LocalKms(bytes(range(32)))
LOOKUP_URL = "https://lookup.example.test/kahiye/lookup"
PINNED_URL = "https://203.0.113.10:443/kahiye/lookup"


async def pinned(host: str, port: int) -> list[str]:
    return ["203.0.113.10"]


def lookup_client(http: httpx.AsyncClient, kms: Kms = KMS) -> LookupClient:
    return LookupClient(SafeHttp(http, resolver=pinned), kms, Breakers())


async def gate_on(engine: AsyncEngine, tenant_id: UUID, **settings: Any) -> None:
    values = {"personal_data_enabled": True} | settings
    async with tenant_tx(engine, tenant_id) as conn:
        current = await conn.scalar(select(Tenant.settings).where(Tenant.id == tenant_id))
        await conn.execute(update(Tenant).where(Tenant.id == tenant_id).values(settings=(current or {}) | values))


async def declare(engine: AsyncEngine, tenant_id: UUID, key: str, type_: str = "string", **flags: Any) -> None:
    async with tenant_tx(engine, tenant_id) as conn:
        await conn.execute(
            insert(ContactAttribute).values(id=new_id(), tenant_id=tenant_id, key=key, type=type_, label=key, **flags)
        )


async def upload(engine: AsyncEngine, tenant_id: UUID, phone: str, **fields: Any) -> UUID:
    async with tenant_tx(engine, tenant_id) as conn:
        defs = by_key(await load_defs(conn))
        row = ContactUpsert.model_validate({"phone": phone} | fields)
        outcome = await upsert_contact(conn, tenant_id, row, phone=phone, source="csv", defs=defs)
    return outcome.contact_id


async def add_rule(
    engine: AsyncEngine,
    tenant_id: UUID,
    conditions: dict[str, Any],
    agent_id: UUID,
    *,
    persona_id: UUID | None = None,
    variables: dict[str, Any] | None = None,
) -> UUID:
    rule_id = new_id()
    async with tenant_tx(engine, tenant_id) as conn:
        position = await conn.scalar(select(func.count()).select_from(RoutingRuleRow))
        await conn.execute(
            insert(RoutingRuleRow).values(
                id=rule_id,
                tenant_id=tenant_id,
                position=(position or 0) + 1,
                name=f"rule {rule_id.hex[-6:]}",
                conditions=conditions,
                agent_id=agent_id,
                persona_id=persona_id,
                variables=variables or {},
            )
        )
        await conn.execute(update(Tenant).values(ruleset_version=Tenant.ruleset_version + 1))
    return rule_id


async def configure_lookup(engine: AsyncEngine, tenant_id: UUID, kms: Kms = KMS) -> UUID:
    view, _ = await put_lookup(engine, kms, tenant_id, SYSTEM, LookupIntegrationPut(url=LOOKUP_URL))
    report = ConformanceReport([CaseResult("unmatched", True, "ok")])
    await mark_conformance(engine, tenant_id, view.id, report)
    return view.id


async def set_number_default(engine: AsyncEngine, tenant_id: UUID, number_id: UUID, agent_id: UUID) -> None:
    async with tenant_tx(engine, tenant_id) as conn:
        await conn.execute(
            update(PhoneNumber).where(PhoneNumber.id == number_id).values(inbound_default_agent_id=agent_id)
        )


async def contacts(engine: AsyncEngine, tenant_id: UUID) -> list[Any]:
    async with tenant_tx(engine, tenant_id) as conn:
        return list((await conn.execute(select(Contact).order_by(Contact.created_at, Contact.id))).all())


def premium_rule() -> dict[str, Any]:
    return {"all": [{"field": "callee.attributes.segment", "op": "eq", "value": "premium"}]}
