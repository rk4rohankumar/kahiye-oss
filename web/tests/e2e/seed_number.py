"""Seed one phone number into an e2e tenant without the carrier: registration calls Plivo, which e2e never reaches."""

import asyncio
import sys
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy import insert

from kahiye.core.db import create_engine, required_dsn, tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.telephony import CarrierAccount, PhoneNumber
from kahiye.core.models.tenancy import Secret
from kahiye.core.settings import load_settings

PLACEHOLDER_AUTH_ID = "MAXXXXXXXXXXXXXXXXXX"
OWNER_DEV_PG_PORT = 55432


def guarded_dsn() -> str:
    """Only an e2e stack may be seeded: env must be test and the database must not be the owner's dev Postgres."""
    settings = load_settings()
    dsn = required_dsn(settings, "database_url")
    if settings.env != "test":
        sys.exit(f"refusing to seed: KAHIYE_ENV is {settings.env}, not test")
    port = urlsplit(dsn).port
    if port is None or port == OWNER_DEV_PG_PORT:
        sys.exit(f"refusing to seed: database port {port} is not an e2e stack port")
    return dsn


async def main(tenant_id: UUID, e164: str) -> None:
    engine = create_engine(guarded_dsn())
    try:
        async with tenant_tx(engine, tenant_id) as conn:
            secret_id, account_id, number_id = new_id(), new_id(), new_id()
            await conn.execute(
                insert(Secret).values(
                    id=secret_id,
                    tenant_id=tenant_id,
                    name="plivo-auth-token",
                    purpose="carrier",
                    ciphertext=b"\x00",
                    kms_key_id="local",
                )
            )
            await conn.execute(
                insert(CarrierAccount).values(
                    id=account_id,
                    tenant_id=tenant_id,
                    provider="plivo",
                    auth_id=PLACEHOLDER_AUTH_ID,
                    token_secret_id=secret_id,
                    api_base="https://api.plivo.com",
                    pacing_key=PLACEHOLDER_AUTH_ID,
                )
            )
            await conn.execute(
                insert(PhoneNumber).values(
                    id=number_id,
                    tenant_id=tenant_id,
                    e164=e164,
                    alias="E2E desk",
                    carrier_account_id=account_id,
                    series="landline_10d",
                    purposes=["service"],
                    inbound_enabled=False,
                    inbound_reserve_slots=0,
                )
            )
    finally:
        await engine.dispose()
    print(number_id)


if __name__ == "__main__":
    asyncio.run(main(UUID(sys.argv[1]), sys.argv[2]))
