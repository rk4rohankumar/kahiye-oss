"""procrastinate 3.10.0 schema in public

Revision ID: 0002
Revises: 0001
Create Date: 2026-09-27
"""

from collections.abc import Sequence
from pathlib import Path

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA_SQL = Path(__file__).parents[1] / "procrastinate_3_10_0_schema.sql"
NAMES = ("jobs", "events", "periodic_defers", "workers")
TABLES = ", ".join(f"public.procrastinate_{name}" for name in NAMES)
SEQUENCES = ", ".join(f"public.procrastinate_{name}_id_seq" for name in NAMES)
DROP_FUNCTIONS = """
DO $$
DECLARE
  f regprocedure;
BEGIN
  FOR f IN SELECT p.oid::regprocedure FROM pg_proc p
            WHERE p.pronamespace = 'public'::regnamespace AND starts_with(p.proname, 'procrastinate_') LOOP
    EXECUTE 'DROP FUNCTION ' || f;
  END LOOP;
END $$
"""


def upgrade() -> None:
    op.execute("SET LOCAL search_path = public")
    driver = op.get_bind().connection.driver_connection
    assert driver is not None
    driver.execute(SCHEMA_SQL.read_text())
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {TABLES} TO app_rw")
    op.execute(f"GRANT USAGE, SELECT ON {SEQUENCES} TO app_rw")
    op.execute("RESET search_path")


def downgrade() -> None:
    op.execute(f"DROP TABLE {TABLES} CASCADE")
    op.execute(DROP_FUNCTIONS)
    op.execute(
        "DROP TYPE public.procrastinate_job_status, public.procrastinate_job_event_type,"
        " public.procrastinate_job_to_defer_v1"
    )
