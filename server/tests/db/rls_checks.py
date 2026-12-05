import psycopg

PLATFORM_ALLOWLIST = frozenset(
    {
        "users",
        "user_credentials",
        "user_sessions",
        "auth_tokens",
        "auth_throttle",
        "platform_settings",
        "platform_dnc",
        "engine_replicas",
        "engine_slots",
        "turn_profiles",
    }
)
EXPECTED_DEFINERS = frozenset(
    {
        "is_platform_dnc(bytea)",
        "engine_heartbeat(text,text,text,text,integer,text,text)",
        "release_engine_slot(uuid,text)",
        "list_tenants(text[])",
        "resolve_api_key(text)",
        "resolve_inbound_number(text)",
        "reserve_engine_slot(uuid,uuid,text)",
        "open_engine_slots(text)",
        "due_webhook_deliveries(timestamp with time zone,integer)",
        "stale_webhook_deliveries(timestamp with time zone)",
        "user_memberships(uuid)",
    }
)
AUTH_ONLY = ("user_credentials", "user_sessions", "auth_tokens", "auth_throttle")
PUBLIC_USER_COLUMNS = ("id", "email", "display_name", "status", "is_platform_admin")
DML = ("SELECT", "INSERT", "UPDATE", "DELETE")
RESOLVER_COLUMNS = {
    "tenants": ("id", "status", "slug"),
    "memberships": ("tenant_id", "user_id", "role"),
    "api_keys": ("id", "tenant_id", "prefix", "secret_hash", "scopes", "revoked_at"),
    "phone_numbers": (
        "id",
        "tenant_id",
        "e164",
        "carrier_account_id",
        "released_at",
        "inbound_enabled",
        "inbound_reserve_slots",
    ),
    "platform_dnc": ("phone_hmac",),
    "webhook_deliveries": (
        "id",
        "tenant_id",
        "integration_id",
        "queue",
        "status",
        "next_attempt_at",
        "created_at",
        "updated_at",
    ),
}
RESOLVER_POLICY_TABLES = frozenset({"tenants", "api_keys", "phone_numbers", "webhook_deliveries", "memberships"})
RESOLVER_READ = ("SELECT", ["platform_resolver"], "true", None)
POLICIES = """
select tablename, policyname, cmd, roles, qual, with_check from pg_policies where schemaname = 'app' order by 1, 2
"""
TABLES = """
select c.relname, c.relrowsecurity, c.relforcerowsecurity,
       exists (select 1 from pg_attribute a where a.attrelid = c.oid and a.attname = 'tenant_id' and not a.attisdropped)
  from pg_class c where c.relnamespace = 'app'::regnamespace and c.relkind in ('r', 'p') order by c.relname
"""
DEFINERS = """
select p.oid::regprocedure::text, p.proowner::regrole::text, p.prosecdef, p.proconfig,
       array(select case when a.grantee = 0 then 'PUBLIC' else a.grantee::regrole::text end
               from aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
              where a.privilege_type = 'EXECUTE' and a.grantee <> p.proowner order by 1)
  from pg_proc p where p.pronamespace = 'platform'::regnamespace order by 1
"""
GRANTS = """
select c.relname, case when a.grantee = 0 then 'PUBLIC' else a.grantee::regrole::text end, a.privilege_type
  from pg_class c, aclexplode(c.relacl) a
 where c.relnamespace = 'app'::regnamespace and c.relkind = 'r' and a.grantee <> c.relowner
union all
select c.relname || '(' || att.attname || ')',
       case when a.grantee = 0 then 'PUBLIC' else a.grantee::regrole::text end, a.privilege_type
  from pg_class c join pg_attribute att on att.attrelid = c.oid, aclexplode(att.attacl) a
 where c.relnamespace = 'app'::regnamespace and c.relkind = 'r'
"""


def policy_expr(col: str) -> str:
    return f"({col} = (NULLIF(current_setting('app.tenant_id'::text, true), ''::text))::uuid)"


def tenant_tables(conn: psycopg.Connection) -> list[str]:
    return [
        name
        for name, _, _, has_tenant_id in conn.execute(TABLES).fetchall()
        if name == "tenants" or (has_tenant_id and name not in PLATFORM_ALLOWLIST)
    ]


def rls_violations(conn: psycopg.Connection) -> list[str]:
    policies = {}
    resolver_tables = set()
    violations = []
    for table, name, *policy in conn.execute(POLICIES).fetchall():
        if name == "tenant_isolation":
            policies[table] = tuple(policy)
        elif name == "platform_resolver_read" and table in RESOLVER_POLICY_TABLES:
            resolver_tables.add(table)
            if tuple(policy) != RESOLVER_READ:
                violations.append(f"{table}: platform_resolver_read policy is {tuple(policy)}")
        else:
            violations.append(f"{table}: unexpected policy {name}")
    violations += [f"{t}: no platform_resolver_read policy" for t in sorted(RESOLVER_POLICY_TABLES - resolver_tables)]
    for name, enabled, forced, has_tenant_id in conn.execute(TABLES).fetchall():
        if name in PLATFORM_ALLOWLIST:
            continue
        if not has_tenant_id and name != "tenants":
            violations.append(f"{name}: no tenant_id and not on the platform allowlist")
            continue
        if not enabled:
            violations.append(f"{name}: row level security not enabled")
        if not forced:
            violations.append(f"{name}: row level security not forced")
        expr = policy_expr("id" if name == "tenants" else "tenant_id")
        if name not in policies:
            violations.append(f"{name}: no tenant_isolation policy")
        elif policies[name] != ("ALL", ["public"], expr, expr):
            violations.append(f"{name}: tenant_isolation policy is {policies[name]}")
    return violations


def definer_violations(conn: psycopg.Connection) -> list[str]:
    violations = []
    found = set()
    for signature, owner, security_definer, config, executors in conn.execute(DEFINERS).fetchall():
        name = signature.removeprefix("platform.")
        found.add(name)
        if owner != "platform_resolver":
            violations.append(f"{name}: owned by {owner}")
        if not security_definer:
            violations.append(f"{name}: not SECURITY DEFINER")
        if config != ["search_path=pg_catalog, app"]:
            violations.append(f"{name}: search_path not pinned")
        if executors != ["app_rw"]:
            violations.append(f"{name}: EXECUTE granted to {executors}, not ['app_rw']")
    if found != EXPECTED_DEFINERS:
        violations.append(
            f"platform functions differ: unexpected {sorted(found - EXPECTED_DEFINERS)},"
            f" missing {sorted(EXPECTED_DEFINERS - found)}"
        )
    return violations


def grant_violations(conn: psycopg.Connection) -> list[str]:
    tables = [name for name, *_ in conn.execute(TABLES).fetchall()]
    expected = {(t, "app_rw", p) for t in tenant_tables(conn) if t != "audit_log" for p in DML}
    expected |= {("audit_log", "app_rw", p) for p in DML[:2]}
    expected |= {
        ("platform_settings", "app_rw", "SELECT"),
        ("platform_settings", "app_rw", "UPDATE"),
        ("turn_profiles", "app_rw", "SELECT"),
        ("platform_dnc", "app_rw", "INSERT"),
    }
    expected |= {(t, "app_auth", p) for t in AUTH_ONLY for p in DML}
    expected |= {("users", "app_auth", p) for p in DML[:3]}
    expected |= {(f"users({c})", "app_rw", "SELECT") for c in PUBLIC_USER_COLUMNS}
    expected |= {(t, "ops_ro", "SELECT") for t in tables if t != "users" and t not in AUTH_ONLY}
    expected |= {(t, "platform_resolver", p) for t in ("engine_replicas", "engine_slots") for p in DML[:3]}
    expected |= {(f"{t}({c})", "platform_resolver", "SELECT") for t, cols in RESOLVER_COLUMNS.items() for c in cols}
    actual = set(conn.execute(GRANTS).fetchall())
    return [f"missing: {' '.join(g)}" for g in sorted(expected - actual)] + [
        f"unexpected: {' '.join(g)}" for g in sorted(actual - expected)
    ]
