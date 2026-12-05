import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, Index, LargeBinary, text
from sqlalchemy.dialects.postgresql import INET
from sqlalchemy.orm import Mapped, mapped_column

from kahiye.core.models import Base, CreatedAt, UpdatedAt, UserFk, one_of


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("email = lower(btrim(email))", name="email"),
        one_of("status", "invited", "active", "disabled"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(unique=True)
    display_name: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default="invited")
    is_platform_admin: Mapped[bool] = mapped_column(server_default=text("false"))
    last_login_at: Mapped[datetime | None]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class UserCredential(Base):
    __tablename__ = "user_credentials"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("app.users.id"), primary_key=True)
    password_hash: Mapped[str]
    password_changed_at: Mapped[CreatedAt]
    failed_login_count: Mapped[int] = mapped_column(server_default=text("0"))
    lockout_count: Mapped[int] = mapped_column(server_default=text("0"))
    locked_until: Mapped[datetime | None]
    totp_secret_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary)
    totp_enabled_at: Mapped[datetime | None]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class UserSession(Base):
    __tablename__ = "user_sessions"
    __table_args__ = (
        one_of("revoked_reason", "logout", "password_changed", "password_reset", "user_revoked"),
        Index("user_sessions_user_id_idx", "user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    token_hash: Mapped[bytes] = mapped_column(unique=True)
    user_id: Mapped[UserFk]
    last_seen_at: Mapped[CreatedAt]
    idle_expires_at: Mapped[datetime]
    absolute_expires_at: Mapped[datetime]
    ip: Mapped[str | None] = mapped_column(INET)
    user_agent: Mapped[str | None]
    revoked_at: Mapped[datetime | None]
    revoked_reason: Mapped[str | None]
    mfa_verified_at: Mapped[datetime | None]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class AuthToken(Base):
    __tablename__ = "auth_tokens"
    __table_args__ = (one_of("kind", "invite", "password_reset"), Index("auth_tokens_user_id_idx", "user_id"))

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UserFk]
    kind: Mapped[str]
    token_hash: Mapped[bytes] = mapped_column(unique=True)
    expires_at: Mapped[datetime]
    consumed_at: Mapped[datetime | None]
    created_by: Mapped[UserFk | None]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]


class AuthThrottle(Base):
    __tablename__ = "auth_throttle"

    bucket_key: Mapped[str] = mapped_column(primary_key=True)
    window_started_at: Mapped[datetime]
    attempts: Mapped[int]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]
