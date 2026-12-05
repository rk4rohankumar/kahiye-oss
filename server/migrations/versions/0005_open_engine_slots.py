"""platform.open_engine_slots for the replica-startup release and the reconciler

Revision ID: 0005
Revises: 0004
Create Date: 2026-09-28
"""

from collections.abc import Sequence

from rls import create_definer, drop_definer

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SIGNATURE = "platform.open_engine_slots(text)"
OPEN_ENGINE_SLOTS = """
CREATE FUNCTION platform.open_engine_slots(for_replica text DEFAULT NULL)
RETURNS TABLE (call_id uuid, tenant_id uuid, replica_id text, direction text, reserved_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, app
AS $$
  SELECT s.call_id, s.tenant_id, s.replica_id, s.direction, s.reserved_at FROM app.engine_slots s
   WHERE s.released_at IS NULL AND (for_replica IS NULL OR s.replica_id = for_replica)
   ORDER BY s.reserved_at, s.call_id
$$
"""


def upgrade() -> None:
    create_definer(SIGNATURE, OPEN_ENGINE_SLOTS)


def downgrade() -> None:
    drop_definer(SIGNATURE)
