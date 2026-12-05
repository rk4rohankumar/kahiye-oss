from collections.abc import Sequence

from alembic import op

TENANT_EXPR = "nullif(current_setting('app.tenant_id', true), '')::uuid"


def enable_tenant_rls(table: str, key: str = "tenant_id") -> None:
    op.execute(f"ALTER TABLE app.{table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE app.{table} FORCE ROW LEVEL SECURITY")
    check = f"{key} = {TENANT_EXPR}"
    op.execute(f"CREATE POLICY tenant_isolation ON app.{table} USING ({check}) WITH CHECK ({check})")


def grant_tenant_table(table: str) -> None:
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON app.{table} TO app_rw")
    op.execute(f"GRANT SELECT ON app.{table} TO ops_ro")


def grant_platform_resolver_read(table: str, columns: Sequence[str]) -> None:
    op.execute(f"CREATE POLICY platform_resolver_read ON app.{table} FOR SELECT TO platform_resolver USING (true)")
    op.execute(f"GRANT SELECT ({', '.join(columns)}) ON app.{table} TO platform_resolver")


def create_definer(signature: str, create_sql: str) -> None:
    op.execute(create_sql)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {signature} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO app_rw")
    op.execute(f"ALTER FUNCTION {signature} OWNER TO platform_resolver")


def drop_definer(signature: str) -> None:
    op.execute(f"DROP FUNCTION {signature}")
