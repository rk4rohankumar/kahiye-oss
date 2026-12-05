import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest

from kahiye.api import contacts

CALLER = SimpleNamespace(tenant_id=uuid4(), actor=None)
DEPS = SimpleNamespace(db=None)


@pytest.fixture
def audits(monkeypatch) -> list[dict]:
    written: list[dict] = []

    @asynccontextmanager
    async def fake_tx(db, tenant_id):
        yield None

    async def fake_audit(conn, tenant_id, actor, action, kind, ident, *, after):
        written.append(after)

    monkeypatch.setattr(contacts, "tenant_tx", fake_tx)
    monkeypatch.setattr(contacts, "write_audit", fake_audit)
    return written


async def test_an_error_and_a_cancellation_are_audited_apart(audits):
    with pytest.raises(ValueError, match="boom"):
        async with contacts._audited(DEPS, CALLER, "contacts.imported"):  # type: ignore[arg-type]
            raise ValueError("boom")

    async def cancelled() -> None:
        async with contacts._audited(DEPS, CALLER, "contacts.imported"):  # type: ignore[arg-type]
            await asyncio.sleep(10)

    task = asyncio.create_task(cancelled())
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert audits == [{"interrupted": True, "cause": "error"}, {"interrupted": True, "cause": "cancelled"}]


async def test_a_failing_audit_never_masks_the_original_error(audits, monkeypatch):
    async def broken_audit(*args, **kwargs):
        raise RuntimeError("audit down")

    monkeypatch.setattr(contacts, "write_audit", broken_audit)
    with pytest.raises(ValueError, match="boom"):
        async with contacts._audited(DEPS, CALLER, "contacts.imported"):  # type: ignore[arg-type]
            raise ValueError("boom")
