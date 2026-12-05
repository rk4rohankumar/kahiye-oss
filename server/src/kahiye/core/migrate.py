from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from kahiye.core.db import required_dsn, sqlalchemy_url
from kahiye.core.settings import DEPLOYED, SERVER_DIR, Settings

MIGRATIONS_DIR = SERVER_DIR / "migrations"


class MigrateRefused(Exception):
    pass


def alembic_config(dsn: str) -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    config.set_main_option("path_separator", "os")
    config.set_main_option("prepend_sys_path", str(MIGRATIONS_DIR))
    config.attributes["url"] = sqlalchemy_url(dsn)
    return config


def current_revision(dsn: str) -> str | None:
    with create_engine(sqlalchemy_url(dsn), poolclass=NullPool).connect() as conn:
        return MigrationContext.configure(conn, opts={"version_table_schema": "public"}).get_current_revision()


def migrate(settings: Settings, to: str = "head") -> None:
    dsn = required_dsn(settings, "migrate_database_url")
    config = alembic_config(dsn)
    script = ScriptDirectory.from_config(config)
    target = script.get_revision(to) if to != "base" else None
    current = current_revision(dsn)
    below = {rev.revision for rev in script.iterate_revisions(current, "base")} - {current} if current else set()
    if to == "base" or (target is not None and target.revision in below):
        if settings.env in DEPLOYED:
            raise MigrateRefused(f"migrate --to {to} downgrades from {current}; refused when KAHIYE_ENV={settings.env}")
        command.downgrade(config, to)
    else:
        command.upgrade(config, to)
