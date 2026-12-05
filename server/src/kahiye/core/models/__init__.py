import uuid
from datetime import datetime
from typing import Annotated

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, MetaData, Text, func
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import DeclarativeBase, mapped_column

NAMING = {
    "pk": "%(table_name)s_pkey",
    "uq": "%(table_name)s_%(column_0_N_name)s_key",
    "ix": "%(table_name)s_%(column_0_N_name)s_idx",
    "fk": "%(table_name)s_%(column_0_N_name)s_fkey",
    "ck": "%(table_name)s_%(constraint_name)s_check",
}

CreatedAt = Annotated[datetime, mapped_column(server_default=func.now())]
UpdatedAt = Annotated[datetime, mapped_column(server_default=func.now(), onupdate=func.now())]
TenantFk = Annotated[uuid.UUID, mapped_column(ForeignKey("app.tenants.id"))]
UserFk = Annotated[uuid.UUID, mapped_column(ForeignKey("app.users.id"))]


class Base(DeclarativeBase):
    metadata = MetaData(schema="app", naming_convention=NAMING)
    type_annotation_map = {datetime: DateTime(timezone=True), str: Text(), list[str]: ARRAY(Text())}


def one_of(column: str, *values: str) -> CheckConstraint:
    return CheckConstraint(f"{column} IN ({', '.join(f"'{v}'" for v in values)})", name=column)


from kahiye.core.models import auth, config, integrations, platform, runtime, telephony, tenancy  # noqa: E402, F401
