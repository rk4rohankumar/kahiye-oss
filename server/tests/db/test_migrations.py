import json
from importlib.resources import files

import psycopg
import pytest
from alembic import command
from alembic.script import ScriptDirectory
from typer.testing import CliRunner

from kahiye.cli import app
from kahiye.core.migrate import MigrateRefused, alembic_config, current_revision, migrate

runner = CliRunner()
PSTN_V1 = json.loads((files("kahiye") / "profiles" / "pstn_v1.json").read_text())
PROFILES_AND_DEFAULT = (
    "select array_agg(name || ' v' || version || ' ' || status order by name, version),"
    " (select default_turn_profile from app.platform_settings) from app.turn_profiles"
)


def head(pg) -> str | None:
    return ScriptDirectory.from_config(alembic_config(pg.owner_dsn)).get_current_head()


def test_alembic_check_reports_no_drift(pg):
    command.check(alembic_config(pg.owner_dsn))


def test_downgrade_to_base_and_upgrade_again(pg):
    migrate(pg.settings, to="base")
    assert current_revision(pg.owner_dsn) is None
    with psycopg.connect(pg.superuser_dsn) as conn:
        left = conn.execute(
            "select c.relnamespace::regnamespace::text, c.relname from pg_class c"
            " where c.relnamespace in ('app'::regnamespace, 'platform'::regnamespace, 'public'::regnamespace)"
            " union all select p.pronamespace::regnamespace::text, p.proname from pg_proc p"
            " where p.pronamespace in ('app'::regnamespace, 'platform'::regnamespace, 'public'::regnamespace)"
            " union all select t.typnamespace::regnamespace::text, t.typname from pg_type t"
            " where starts_with(t.typname, 'procrastinate_')"
        ).fetchall()
    assert sorted(left) == [("public", "alembic_version"), ("public", "alembic_version_pkc")]
    migrate(pg.settings, to="head")
    assert current_revision(pg.owner_dsn) == head(pg)
    with psycopg.connect(pg.superuser_dsn) as conn:
        seeds = conn.execute(
            "select (select count(*) from app.platform_settings), (select count(*) from app.turn_profiles)"
        ).fetchall()
    assert seeds == [(1, 4)]


@pytest.mark.parametrize("env", ["staging", "prod"])
def test_migrate_refuses_downgrade_in_staging_and_prod(pg, env):
    with pytest.raises(MigrateRefused, match=f"refused when KAHIYE_ENV={env}"):
        migrate(pg.settings.model_copy(update={"env": env}), to="0001")
    assert current_revision(pg.owner_dsn) == head(pg)


def test_migrate_cli_upgrades_to_head_and_refuses_a_staging_downgrade(pg, cli_env, monkeypatch):
    result = runner.invoke(app, ["migrate"])
    assert (result.exit_code, result.stdout) == (0, "migrated to head\n")
    monkeypatch.setenv("KAHIYE_ENV", "staging")
    result = runner.invoke(app, ["migrate", "--to", "0001"])
    assert result.exit_code == 1
    assert "refused when KAHIYE_ENV=staging" in result.stderr
    assert current_revision(pg.owner_dsn) == head(pg)


def test_pstn_v1_row_and_default_after_upgrade(pg):
    with psycopg.connect(pg.superuser_dsn) as conn:
        [(profiles, default)] = conn.execute(PROFILES_AND_DEFAULT).fetchall()
        [(config,)] = conn.execute(
            "select config from app.turn_profiles where name = 'pstn_v1' and version = 1"
        ).fetchall()
    assert profiles == ["pstn_a v1 active", "pstn_b v1 active", "pstn_c v1 active", "pstn_v1 v1 active"]
    assert (config, default) == (PSTN_V1, {"name": "pstn_v1", "version": 1})


def test_downgrade_restores_pstn_c_as_default(pg):
    migrate(pg.settings, to="0005")
    try:
        with psycopg.connect(pg.superuser_dsn) as conn:
            [(profiles, default)] = conn.execute(PROFILES_AND_DEFAULT).fetchall()
        assert profiles == ["pstn_a v1 active", "pstn_b v1 active", "pstn_c v1 active"]
        assert default == {"name": "pstn_c", "version": 1}
    finally:
        migrate(pg.settings, to="head")
    assert current_revision(pg.owner_dsn) == head(pg)
