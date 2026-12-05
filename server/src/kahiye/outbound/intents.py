import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

import procrastinate
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from kahiye.callsetup import (
    PrepareRefused,
    faults_allowed,
    find_published_agent,
    find_published_persona,
    load_default_agent,
)
from kahiye.contracts import (
    FAULTS_KEY,
    OVERRIDE_KEY,
    RESERVED_KEYS,
    AgentConfig,
    CallAccepted,
    CallCreate,
    CallRequest,
    Faults,
    TurnProfile,
    canonical_json,
)
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.runtime import Call
from kahiye.core.models.telephony import PhoneNumber
from kahiye.core.models.tenancy import Tenant
from kahiye.core.settings import Env
from kahiye.outbound.dial import defer_dial


class IntentError(Exception):
    def __init__(self, status: int, code: str, message: str, errors: list[dict[str, Any]] | None = None):
        super().__init__(message)
        self.status, self.code, self.message, self.errors = status, code, message, errors


@dataclass(frozen=True)
class Requester:
    kind: Literal["api_key", "system"]
    id: UUID | None


@dataclass(frozen=True)
class IntentResult:
    accepted: CallAccepted
    created: bool


def request_hash(body: CallCreate) -> bytes:
    return hashlib.sha256(canonical_json(body)).digest()


async def replayed(conn: AsyncConnection, idempotency_key: str, digest: bytes) -> IntentResult | None:
    row = (
        await conn.execute(
            select(Call.id, Call.status, Call.not_before, Call.idempotency_request_hash).where(
                Call.idempotency_key == idempotency_key
            )
        )
    ).one_or_none()
    if row is None:
        return None
    if row.idempotency_request_hash != digest:
        raise IntentError(409, "idempotency_key_reused", "this Idempotency-Key was sent with a different body")
    return IntentResult(
        CallAccepted(id=row.id, status=row.status, not_before=row.not_before.astimezone(UTC)), created=False
    )


async def call_agent(conn: AsyncConnection, tenant_id: UUID, slug: str | None) -> AgentConfig:
    try:
        if slug is None:
            return (await load_default_agent(conn, tenant_id)).agent
        agent = await find_published_agent(conn, slug)
    except PrepareRefused as err:
        raise IntentError(404, "agent_not_found", str(err)) from err
    if agent is None:
        raise IntentError(404, "agent_not_found", f"agent {slug} is not published")
    return agent.config


async def caller_number(conn: AsyncConnection, number_id: UUID | None, purpose: str) -> tuple[UUID, str]:
    live = select(PhoneNumber.id, PhoneNumber.e164).where(PhoneNumber.released_at.is_(None))
    if number_id is not None:
        if (row := (await conn.execute(live.where(PhoneNumber.id == number_id))).one_or_none()) is None:
            raise IntentError(404, "number_not_found", f"number {number_id} does not exist or was released")
        return row.id, row.e164
    candidates = (
        await conn.execute(live.where(PhoneNumber.paused_at.is_(None), PhoneNumber.purposes.contains([purpose])))
    ).all()
    if len(candidates) != 1:
        message = f"{len(candidates)} live numbers serve {purpose} calls: pass from_number_id"
        raise IntentError(422, "from_number_required", message)
    return candidates[0].id, candidates[0].e164


async def create_call_intent(
    db: AsyncEngine,
    jobs: procrastinate.App,
    *,
    tenant_id: UUID,
    body: CallCreate,
    idempotency_key: str,
    requester: Requester,
    now: datetime,
    env: Env,
) -> IntentResult:
    digest = request_hash(body)
    async with tenant_tx(db, tenant_id) as conn:
        if (replay := await replayed(conn, idempotency_key, digest)) is not None:
            return replay
        tenant = (await conn.execute(select(Tenant.status, Tenant.internal).where(Tenant.id == tenant_id))).one()
        if tenant.status == "frozen":
            raise IntentError(403, "tenant_frozen", "this tenant is frozen: its account is read-only")
        reserved = any(key in body.variables for key in RESERVED_KEYS)
        if reserved and not faults_allowed(env, tenant.internal):
            raise IntentError(422, "faults_not_allowed", "fault injection is not allowed for this tenant")
        if body.persona is not None and body.agent is None:
            # A rank's persona applies only with that rank's agent (§7.7); route() would ignore it.
            error = {"loc": ["body", "persona"], "msg": "a persona needs an agent", "type": "persona_without_agent"}
            raise IntentError(422, "persona_without_agent", "a persona needs an agent", [error])
        agent = await call_agent(conn, tenant_id, body.agent)
        if "outbound" not in agent.directions:
            raise IntentError(
                422, "agent_not_outbound", f"agent {body.agent or 'default'} does not take outbound calls"
            )
        if body.persona is not None and await find_published_persona(conn, body.persona) is None:
            raise IntentError(404, "persona_not_found", f"persona {body.persona} is not published")
        number_id, from_e164 = await caller_number(conn, body.from_number_id, agent.purpose)
        request = CallRequest(
            source="api",
            agent=body.agent,
            persona=body.persona,
            contact_external_id=body.contact.external_id,
            variables={key: value for key, value in body.variables.items() if key not in RESERVED_KEYS},
            faults=None if FAULTS_KEY not in body.variables else Faults.model_validate(body.variables[FAULTS_KEY]),
            turn_profile_override=(
                None if OVERRIDE_KEY not in body.variables else TurnProfile.model_validate(body.variables[OVERRIDE_KEY])
            ),
        )
        not_before = (body.not_before or now).astimezone(UTC)
        call_id = await conn.scalar(
            insert(Call)
            .values(
                id=new_id(),
                tenant_id=tenant_id,
                direction="outbound",
                status="queued",
                not_before=not_before,
                request=request.model_dump(mode="json"),
                from_e164=from_e164,
                to_e164=body.to,
                phone_number_id=number_id,
                requested_by_kind=requester.kind,
                requested_by_id=requester.id,
                idempotency_key=idempotency_key,
                idempotency_request_hash=digest,
                is_test=False,
            )
            .on_conflict_do_nothing(index_elements=["tenant_id", "idempotency_key"])
            .returning(Call.id)
        )
        if call_id is None:
            replay = await replayed(conn, idempotency_key, digest)
            assert replay is not None
            return replay
    if not_before <= now:
        await defer_dial(jobs, call_id=call_id, tenant_id=tenant_id)
    return IntentResult(CallAccepted(id=call_id, status="queued", not_before=not_before), created=True)
