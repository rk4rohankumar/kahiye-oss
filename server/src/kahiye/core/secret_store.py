from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from kahiye.core.kms import Kms, secret_context
from kahiye.core.models.tenancy import Secret

Sealed = tuple[UUID, bytes]


async def load_sealed(conn: AsyncConnection, secret_ids: Sequence[UUID]) -> tuple[Sealed, ...]:
    """Ciphertexts for the given secret ids, in the given order; a missing id raises KeyError."""
    rows = await conn.execute(select(Secret.id, Secret.ciphertext).where(Secret.id.in_(secret_ids)))
    found = {secret_id: ciphertext for secret_id, ciphertext in rows}
    return tuple((secret_id, found[secret_id]) for secret_id in secret_ids)


def unseal(kms: Kms, tenant_id: UUID, sealed: Sealed) -> str:
    secret_id, ciphertext = sealed
    return kms.decrypt(ciphertext, secret_context(tenant_id, secret_id)).decode()
