import asyncio
import time
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine

from kahiye.core.db import tenant_tx
from kahiye.core.models.runtime import Call, CallSnapshot, CallTurn

TERMINAL = ("blocked", "ended", "not_connected", "failed")
NO_SNAPSHOT_DEADLINE_S = 600 + 60


@dataclass(frozen=True)
class SmokeReport:
    call_id: UUID
    status: str
    ended_reason: str | None
    user_turns: int
    ttfa_ms: int | None

    def line(self) -> str:
        return (
            f"call {self.call_id} status {self.status} ended_reason {self.ended_reason}"
            f" user_turns {self.user_turns} ttfa_ms {self.ttfa_ms}"
        )


async def read_report(db: AsyncEngine, tenant_id: UUID, call_id: UUID) -> tuple[SmokeReport, int | None]:
    limits = CallSnapshot.compiled["policies"]["limits"]["max_duration_s"].as_integer()
    user_turns = (
        select(func.count())
        .select_from(CallTurn)
        .where(CallTurn.call_id == call_id, CallTurn.role == "user")
        .scalar_subquery()
    )
    async with tenant_tx(db, tenant_id) as conn:
        row = (
            await conn.execute(
                select(
                    Call.status,
                    Call.ended_reason,
                    Call.latency["ttfa_ms"].as_integer().label("ttfa_ms"),
                    user_turns.label("user_turns"),
                    limits.label("max_duration_s"),
                )
                .outerjoin(CallSnapshot, CallSnapshot.call_id == Call.id)
                .where(Call.id == call_id)
            )
        ).one()
    return SmokeReport(call_id, row.status, row.ended_reason, row.user_turns, row.ttfa_ms), row.max_duration_s


async def wait_for_terminal(
    db: AsyncEngine, tenant_id: UUID, call_id: UUID, *, deadline_s: float = NO_SNAPSHOT_DEADLINE_S, poll_s: float = 1.0
) -> SmokeReport:
    started = time.monotonic()
    while True:
        report, max_duration_s = await read_report(db, tenant_id, call_id)
        limit = deadline_s if max_duration_s is None else max_duration_s + 60
        if report.status in TERMINAL or time.monotonic() - started >= limit:
            return report
        await asyncio.sleep(poll_s)
