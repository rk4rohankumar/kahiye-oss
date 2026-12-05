import base64
from dataclasses import dataclass, fields
from typing import Any
from uuid import UUID

import procrastinate
import psycopg
from procrastinate.periodic import PeriodicRegistry
from psycopg import sql
from pydantic import SecretStr
from sqlalchemy import func, insert, select, text
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.ext.asyncio import AsyncEngine

from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.auth import User, UserCredential
from kahiye.core.models.config import (
    Agent,
    AgentVersion,
    AudioCacheEntry,
    ContactAttribute,
    Persona,
    PersonaVersion,
    RoutingRuleRow,
)
from kahiye.core.models.platform import PlatformDnc
from kahiye.core.models.runtime import Call, CallEvent, CallSnapshot, CallTurn, Contact
from kahiye.core.models.telephony import A2pDeclaration, CallingPolicy, CarrierAccount, DncEntry, PhoneNumber
from kahiye.core.models.tenancy import ApiKey, AuditLog, Membership, Secret, Tenant
from kahiye.core.phone import phone_hmac
from kahiye.core.settings import Settings
from kahiye.core.storage import Bucket, Storage
from kahiye.jobs import app as jobs_app

CONFIG = {"schema_version": 1}
CONFIG_HASH = "sha256:" + "0" * 64
PLIVO_AUTH_ID = "MAXXXXXXXXXXXXXXXXXX"
TEST_PHONE_HMAC_KEY = SecretStr(base64.b64encode(bytes(range(32))).decode())


@dataclass(frozen=True)
class TenantRows:
    tenant_id: UUID
    persona_id: UUID
    persona_version_id: UUID
    agent_id: UUID
    agent_version_id: UUID


async def insert_tenant(engine: AsyncEngine, *, slug: str, status: str = "active") -> TenantRows:
    rows = TenantRows(*(new_id() for _ in fields(TenantRows)))
    async with tenant_tx(engine, rows.tenant_id) as conn:
        await conn.execute(
            insert(Tenant).values(
                id=rows.tenant_id,
                slug=slug,
                legal_name=f"{slug} Pvt Ltd",
                sector="other",
                status=status,
                timezone="Asia/Kolkata",
                default_locale="hi-IN",
                default_agent_id=rows.agent_id,
            )
        )
        await conn.execute(
            insert(Persona).values(
                id=rows.persona_id,
                tenant_id=rows.tenant_id,
                slug="starter",
                name="Starter",
                draft_config=CONFIG,
                current_version_id=rows.persona_version_id,
            )
        )
        await conn.execute(
            insert(PersonaVersion).values(
                id=rows.persona_version_id,
                tenant_id=rows.tenant_id,
                persona_id=rows.persona_id,
                version_no=1,
                config=CONFIG,
                config_hash=CONFIG_HASH,
            )
        )
        await conn.execute(
            insert(Agent).values(
                id=rows.agent_id,
                tenant_id=rows.tenant_id,
                slug="starter",
                name="Starter",
                draft_config=CONFIG,
                current_version_id=rows.agent_version_id,
            )
        )
        await conn.execute(
            insert(AgentVersion).values(
                id=rows.agent_version_id,
                tenant_id=rows.tenant_id,
                agent_id=rows.agent_id,
                version_no=1,
                config=CONFIG,
                config_hash=CONFIG_HASH,
            )
        )
    return rows


async def insert_user(
    auth_engine: AsyncEngine,
    *,
    email: str,
    status: str = "active",
    is_platform_admin: bool = False,
    password_hash: str | None = None,
) -> UUID:
    user_id = new_id()
    async with auth_engine.begin() as conn:
        await conn.execute(
            insert(User).values(id=user_id, email=email, status=status, is_platform_admin=is_platform_admin)
        )
        if password_hash is not None:
            await conn.execute(insert(UserCredential).values(user_id=user_id, password_hash=password_hash))
    return user_id


async def insert_membership(engine: AsyncEngine, tenant_id: UUID, user_id: UUID, role: str) -> None:
    async with tenant_tx(engine, tenant_id) as conn:
        await conn.execute(insert(Membership).values(tenant_id=tenant_id, user_id=user_id, role=role))


async def insert_carrier_account(engine: AsyncEngine, tenant_id: UUID) -> UUID:
    async with tenant_tx(engine, tenant_id) as conn:
        secret = upsert(Secret).values(
            id=new_id(),
            tenant_id=tenant_id,
            name="plivo-auth-token",
            purpose="carrier",
            ciphertext=b"\x00",
            kms_key_id="local",
        )
        secret_id = (
            await conn.execute(
                secret.on_conflict_do_update(
                    index_elements=["tenant_id", "name"], set_={"updated_at": func.now()}
                ).returning(Secret.id)
            )
        ).scalar_one()
        account = upsert(CarrierAccount).values(
            id=new_id(),
            tenant_id=tenant_id,
            provider="plivo",
            auth_id=PLIVO_AUTH_ID,
            token_secret_id=secret_id,
            api_base="https://api.plivo.com",
            pacing_key=PLIVO_AUTH_ID,
        )
        return (
            await conn.execute(
                account.on_conflict_do_update(
                    index_elements=["tenant_id", "provider", "auth_id"], set_={"updated_at": func.now()}
                ).returning(CarrierAccount.id)
            )
        ).scalar_one()


async def insert_phone_number(
    engine: AsyncEngine,
    tenant_id: UUID,
    *,
    e164: str,
    inbound_enabled: bool = True,
    inbound_reserve_slots: int = 2,
    released: bool = False,
) -> UUID:
    carrier_account_id = await insert_carrier_account(engine, tenant_id)
    phone_number_id = new_id()
    async with tenant_tx(engine, tenant_id) as conn:
        await conn.execute(
            insert(PhoneNumber).values(
                id=phone_number_id,
                tenant_id=tenant_id,
                e164=e164,
                carrier_account_id=carrier_account_id,
                series="landline_10d",
                purposes=["service"],
                inbound_enabled=inbound_enabled,
                inbound_reserve_slots=inbound_reserve_slots,
                released_at=func.now() if released else None,
            )
        )
    return phone_number_id


async def insert_call(engine: AsyncEngine, tenant_id: UUID, **columns: Any) -> UUID:
    call_id = new_id()
    async with tenant_tx(engine, tenant_id) as conn:
        values = {"id": call_id, "tenant_id": tenant_id, "direction": "outbound", "status": "queued"} | columns
        await conn.execute(insert(Call).values(values))
    return call_id


async def heartbeat(engine: AsyncEngine, replica_id: str, *, state: str = "ready", cap: int = 2) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "select platform.engine_heartbeat(:replica_id, 'localhost', 'local', :state, :cap, 'sha-test', 'test')"
            ),
            {"replica_id": replica_id, "state": state, "cap": cap},
        )


async def reserve(engine: AsyncEngine, call_id: UUID, tenant_id: UUID, direction: str) -> str | None:
    async with engine.begin() as conn:
        result = await conn.execute(
            text("select platform.reserve_engine_slot(:call_id, :tenant_id, :direction)"),
            {"call_id": call_id, "tenant_id": tenant_id, "direction": direction},
        )
        return result.scalar_one()


async def add_tenant_dnc(engine: AsyncEngine, tenant_id: UUID, e164: str) -> None:
    async with tenant_tx(engine, tenant_id) as conn:
        digest = phone_hmac(TEST_PHONE_HMAC_KEY, e164)
        await conn.execute(
            insert(DncEntry).values(id=new_id(), tenant_id=tenant_id, phone_hmac=digest, source="manual")
        )


async def add_platform_dnc(engine: AsyncEngine, e164: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(insert(PlatformDnc).values(phone_hmac=phone_hmac(TEST_PHONE_HMAC_KEY, e164), source="test"))


def insert_row(conn: psycopg.Connection, table: str, **values: object) -> None:
    columns = sql.SQL(", ").join(map(sql.Identifier, values))
    placeholders = sql.SQL(", ").join(sql.Placeholder() * len(values))
    conn.execute(
        sql.SQL("insert into app.{} ({}) values ({})").format(sql.Identifier(table), columns, placeholders),
        list(values.values()),
    )


async def insert_every_tenant_table(
    engine: AsyncEngine, tenant_id: UUID, *, e164: str = "+919000000001", user_id: UUID
) -> None:
    carrier_account_id = await insert_carrier_account(engine, tenant_id)
    a2p_declaration_id, phone_number_id, contact_id, call_id, integration_id = (new_id() for _ in range(5))
    async with tenant_tx(engine, tenant_id) as conn:
        persona_version_id = (await conn.execute(select(PersonaVersion.id))).scalar_one()
        agent_id, agent_version_id = (await conn.execute(select(AgentVersion.agent_id, AgentVersion.id))).one()
        for statement in (
            insert(ApiKey).values(
                id=new_id(),
                tenant_id=tenant_id,
                prefix=f"kh_test_{tenant_id.hex[-12:]}",
                secret_hash=b"\x00",
                name="ci",
                scopes=["read"],
            ),
            insert(Membership).values(tenant_id=tenant_id, user_id=user_id, role="viewer"),
            insert(AuditLog).values(
                id=new_id(), tenant_id=tenant_id, actor_kind="system", action="probe", resource_type="tenant"
            ),
            insert(AudioCacheEntry).values(
                id=new_id(),
                tenant_id=tenant_id,
                cache_key="k",
                kind="greeting",
                locale="hi-IN",
                persona_version_id=persona_version_id,
                format="ulaw8k",
                object_key="k.ulaw",
            ),
            insert(A2pDeclaration).values(
                id=a2p_declaration_id, tenant_id=tenant_id, cli_ranges=[e164], purposes=["service"]
            ),
            insert(PhoneNumber).values(
                id=phone_number_id,
                tenant_id=tenant_id,
                e164=e164,
                carrier_account_id=carrier_account_id,
                series="landline_10d",
                purposes=["service"],
                a2p_declaration_id=a2p_declaration_id,
                inbound_default_agent_id=agent_id,
                inbound_reserve_slots=2,
            ),
            insert(CallingPolicy).values(
                id=new_id(),
                tenant_id=tenant_id,
                purpose="service",
                windows=[{"days": ["mon"], "start": "09:00", "end": "21:00"}],
            ),
            insert(Contact).values(id=contact_id, tenant_id=tenant_id, phone_e164="+919000000009", source="api"),
            insert(Call).values(
                id=call_id,
                tenant_id=tenant_id,
                direction="inbound",
                status="ended",
                phone_number_id=phone_number_id,
                contact_id=contact_id,
                agent_version_id=agent_version_id,
                persona_version_id=persona_version_id,
            ),
            insert(CallSnapshot).values(
                call_id=call_id, tenant_id=tenant_id, compiled={}, config_hash=CONFIG_HASH, plan_schema_version=1
            ),
            insert(CallTurn).values(
                id=new_id(),
                tenant_id=tenant_id,
                call_id=call_id,
                seq=1,
                role="assistant",
                source="llm",
                spoken_text="Namaste",
            ),
            insert(CallEvent).values(id=new_id(), tenant_id=tenant_id, call_id=call_id, seq=1, type="node_enter"),
            insert(RoutingRuleRow).values(
                id=new_id(),
                tenant_id=tenant_id,
                position=1,
                name="probe",
                conditions={"field": "call.direction", "op": "eq", "value": "inbound"},
                agent_id=agent_id,
            ),
            insert(ContactAttribute).values(id=new_id(), tenant_id=tenant_id, key="plan", type="string", label="Plan"),
            insert(DncEntry).values(
                id=new_id(),
                tenant_id=tenant_id,
                phone_hmac=phone_hmac(TEST_PHONE_HMAC_KEY, e164),
                source="in_call_tool",
                call_id=call_id,
            ),
        ):
            await conn.execute(statement)
        await conn.execute(
            text(
                "insert into app.integrations (id, tenant_id, kind, url)"
                " values (:id, :tenant_id, 'webhook', 'https://hooks.example.test/kahiye')"
            ),
            {"id": integration_id, "tenant_id": tenant_id},
        )
        await conn.execute(
            text(
                "insert into app.webhook_deliveries (id, tenant_id, event_id, integration_id, event_type, payload_ref,"
                " queue) values (:id, :tenant_id, :event_id, :integration_id, 'call.escalated', :ref, 'urgent')"
            ),
            {
                "id": new_id(),
                "tenant_id": tenant_id,
                "event_id": "evt_" + "0" * 20,
                "integration_id": integration_id,
                "ref": f'{{"call_id": "{call_id}", "event_seq": 1}}',
            },
        )


def minio_fields(minio: dict[str, str]) -> dict[str, str]:
    return {
        "s3_endpoint_url": f"http://{minio['endpoint']}",
        "AWS_ACCESS_KEY_ID": minio["access_key"],
        "AWS_SECRET_ACCESS_KEY": minio["secret_key"],
    }


def minio_env(minio: dict[str, str]) -> dict[str, str]:
    fields = minio_fields(minio)
    return fields | {"KAHIYE_S3_ENDPOINT_URL": fields.pop("s3_endpoint_url")}


def ensure_bucket(settings: Settings, bucket: Bucket) -> Storage:
    storage = Storage(settings)
    name = storage.bucket_name(bucket)
    if name not in {b["Name"] for b in storage.client.list_buckets()["Buckets"]}:
        storage.client.create_bucket(Bucket=name, CreateBucketConfiguration={"LocationConstraint": settings.aws_region})
    return storage


def worker_app(dsn: str) -> procrastinate.App:
    jobs = jobs_app.with_connector(procrastinate.PsycopgConnector(conninfo=dsn))
    jobs.periodic_registry = PeriodicRegistry()
    return jobs
