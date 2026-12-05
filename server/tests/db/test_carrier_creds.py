from collections.abc import Mapping
from uuid import UUID

import pytest
from factories import PLIVO_AUTH_ID, insert_carrier_account, insert_tenant
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.kms import LocalKms, secret_context
from kahiye.core.models.telephony import CarrierAccount
from kahiye.core.models.tenancy import Secret
from kahiye.telephony.base import CarrierCreds
from kahiye.telephony.creds import SECRET_TTL_S, CarrierCredsError, SecretCache

KMS = LocalKms(bytes(range(32)))


class CountingKms:
    def __init__(self, inner: LocalKms = KMS):
        self.inner = inner
        self.decrypts = 0

    def encrypt(self, plaintext: bytes, context: Mapping[str, str]) -> tuple[bytes, str]:
        return self.inner.encrypt(plaintext, context)

    def decrypt(self, ciphertext: bytes, context: Mapping[str, str]) -> bytes:
        self.decrypts += 1
        return self.inner.decrypt(ciphertext, context)


async def seeded_account(engine: AsyncEngine, *, slug: str = "acme", encrypt: bool = True) -> tuple[UUID, UUID]:
    tenant = await insert_tenant(engine, slug=slug)
    account_id = await insert_carrier_account(engine, tenant.tenant_id)
    if encrypt:
        async with tenant_tx(engine, tenant.tenant_id) as conn:
            secret_id = await conn.scalar(select(CarrierAccount.token_secret_id).where(CarrierAccount.id == account_id))
            assert secret_id is not None
            ciphertext, _ = KMS.encrypt(b"plivo-test-token", secret_context(tenant.tenant_id, secret_id))
            await conn.execute(update(Secret).where(Secret.id == secret_id).values(ciphertext=ciphertext))
    return tenant.tenant_id, account_id


async def test_carrier_creds_decrypt_once_per_ttl(rw_engine: AsyncEngine):
    tenant_id, account_id = await seeded_account(rw_engine)
    kms, clock = CountingKms(), [1000.0]
    cache = SecretCache(kms, clock=lambda: clock[0])
    async with tenant_tx(rw_engine, tenant_id) as conn:
        creds = await cache.carrier_creds(conn, account_id)
    assert creds == CarrierCreds(account_id, PLIVO_AUTH_ID, "plivo-test-token", "https://api.plivo.com")
    clock[0] += 299
    assert await cache.carrier_creds(conn, account_id) is creds
    assert kms.decrypts == 1
    clock[0] += 2
    async with tenant_tx(rw_engine, tenant_id) as conn:
        assert await cache.carrier_creds(conn, account_id) == creds
    assert (kms.decrypts, SECRET_TTL_S) == (2, 300.0)


async def test_carrier_creds_wrap_kms_failures(rw_engine: AsyncEngine):
    tenant_id, account_id = await seeded_account(rw_engine)
    wrong_key = SecretCache(LocalKms(bytes(range(1, 33))))
    async with tenant_tx(rw_engine, tenant_id) as conn:
        with pytest.raises(CarrierCredsError, match="cannot decrypt"):
            await wrong_key.carrier_creds(conn, account_id)
        with pytest.raises(CarrierCredsError, match="no carrier account"):
            await SecretCache(KMS).carrier_creds(conn, new_id())
    other_tenant, unreadable = await seeded_account(rw_engine, slug="other", encrypt=False)
    async with tenant_tx(rw_engine, other_tenant) as conn:
        with pytest.raises(CarrierCredsError, match="cannot decrypt"):
            await SecretCache(KMS).carrier_creds(conn, unreadable)


async def test_carrier_creds_are_read_under_rls(rw_engine: AsyncEngine):
    tenant_id, account_id = await seeded_account(rw_engine)
    other = await insert_tenant(rw_engine, slug="other")
    async with tenant_tx(rw_engine, other.tenant_id) as conn:
        with pytest.raises(CarrierCredsError, match="no carrier account"):
            await SecretCache(KMS).carrier_creds(conn, account_id)


def test_carrier_creds_repr_hides_the_token():
    creds = CarrierCreds(new_id(), PLIVO_AUTH_ID, "plivo-test-token", "https://api.plivo.com")
    assert "plivo-test-token" not in repr(creds)
    assert "MAXXXXXXXXXXXXXXXXXX" in repr(creds)
