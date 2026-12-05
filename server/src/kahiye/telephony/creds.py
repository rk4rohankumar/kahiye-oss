import asyncio
import time
from collections.abc import Callable
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from kahiye.core.kms import Kms, KmsError, secret_context
from kahiye.core.models.telephony import CarrierAccount
from kahiye.core.models.tenancy import Secret
from kahiye.telephony.base import CarrierCreds

SECRET_TTL_S = 300.0


class CarrierCredsError(Exception):
    pass


class SecretCache:
    def __init__(self, kms: Kms, *, ttl_s: float = SECRET_TTL_S, clock: Callable[[], float] = time.monotonic):
        self.kms = kms
        self.ttl_s = ttl_s
        self.clock = clock
        self._cached: dict[UUID, tuple[float, CarrierCreds]] = {}

    async def carrier_creds(self, conn: AsyncConnection, carrier_account_id: UUID) -> CarrierCreds:
        now = self.clock()
        if (hit := self._cached.get(carrier_account_id)) and now - hit[0] < self.ttl_s:
            return hit[1]
        query = (
            select(
                CarrierAccount.tenant_id, CarrierAccount.auth_id, CarrierAccount.api_base, Secret.id, Secret.ciphertext
            )
            .join(
                Secret, (Secret.tenant_id == CarrierAccount.tenant_id) & (Secret.id == CarrierAccount.token_secret_id)
            )
            .where(CarrierAccount.id == carrier_account_id)
        )
        if (row := (await conn.execute(query)).one_or_none()) is None:
            raise CarrierCredsError(f"no carrier account {carrier_account_id}")
        context = secret_context(row.tenant_id, row.id)
        try:
            token = (await asyncio.to_thread(self.kms.decrypt, row.ciphertext, context)).decode()
        except (KmsError, ValueError) as err:
            raise CarrierCredsError(f"cannot decrypt the token of carrier account {carrier_account_id}: {err}") from err
        creds = CarrierCreds(carrier_account_id, row.auth_id, token, row.api_base)
        self._cached[carrier_account_id] = (now, creds)
        return creds
