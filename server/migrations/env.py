from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from kahiye.core.db import required_dsn, sqlalchemy_url
from kahiye.core.models import Base
from kahiye.core.settings import load_settings


def include_name(name: str | None, type_: str, parent_names: object) -> bool:
    return name == "app" if type_ == "schema" else True


url = context.config.attributes.get("url") or sqlalchemy_url(required_dsn(load_settings(), "migrate_database_url"))
with create_engine(url, poolclass=NullPool).connect() as connection:
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        include_schemas=True,
        include_name=include_name,
        version_table_schema="public",
        transaction_per_migration=True,
    )
    with context.begin_transaction():
        context.run_migrations()
