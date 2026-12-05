import base64
import os
import re
from enum import StrEnum
from ipaddress import IPv4Network
from pathlib import Path
from typing import Annotated, Any, Literal, Self, get_args

from pydantic import AfterValidator, Field, SecretStr, StringConstraints, field_validator, model_validator
from pydantic.fields import FieldInfo
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

Env = Literal["dev", "test", "staging", "prod"]
ENVS: tuple[Env, ...] = get_args(Env)
LOCAL: frozenset[Env] = frozenset({"dev", "test"})
DEPLOYED: frozenset[Env] = frozenset({"staging", "prod"})

SERVER_DIR = Path(__file__).resolve().parents[3]
ENV_FILE: Path | None = SERVER_DIR / ".env"

ICE_SCHEMES = ("stun:", "turn:", "turns:")
TOKEN_KEY = re.compile(r"^kahiye_token_key_(0|[1-9]\d*)$", re.ASCII)


class Role(StrEnum):
    api = "api"
    engine = "engine"
    worker = "worker"


class SettingsError(Exception):
    def __init__(self, missing: list[str]):
        super().__init__("missing settings: " + ", ".join(missing))
        self.missing = missing


def _dsn(value: SecretStr) -> SecretStr:
    if not value.get_secret_value().startswith("postgresql://"):
        raise ValueError("must be a postgresql:// URL")
    return value


def _key32(value: SecretStr) -> SecretStr:
    if len(base64.b64decode(value.get_secret_value(), validate=True)) != 32:
        raise ValueError("must be base64 of exactly 32 bytes")
    return value


HttpUrlStr = Annotated[str, StringConstraints(pattern=r"^https?://[^\s/]+(/\S*)?$")]
Host = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")]
Email = Annotated[str, StringConstraints(pattern=r"^[^@\s]+@[^@\s]+$")]
PostgresDsn = Annotated[SecretStr, AfterValidator(_dsn)]
Key32 = Annotated[SecretStr, AfterValidator(_key32)]
Kid = Annotated[int, Field(ge=0, le=255)]

ALL_ROLES = frozenset(Role)
ALL_ENVS = frozenset(ENVS)
API = frozenset({Role.api})
ENGINE = frozenset({Role.engine})
ENGINE_WORKER = frozenset({Role.engine, Role.worker})

REQUIRED: dict[str, tuple[frozenset[Role], frozenset[Env]]] = {
    "base_domain": (ALL_ROLES, DEPLOYED),
    "voice_base_url": (ALL_ROLES, frozenset({"dev"})),
    "fallback_base_url": (ALL_ROLES, DEPLOYED),
    "replica_id": (ENGINE, ALL_ENVS),
    "engine_host": (ENGINE, DEPLOYED),
    "engine_az": (ENGINE, DEPLOYED),
    "database_url": (ALL_ROLES, ALL_ENVS),
    "auth_database_url": (API, ALL_ENVS),
    "token_keys": (ALL_ROLES, ALL_ENVS),
    "phone_hmac_key": (ALL_ROLES, ALL_ENVS),
    "csrf_key": (API, ALL_ENVS),
    "kms_key_id": (ALL_ROLES, DEPLOYED),
    "dev_kms_key": (ALL_ROLES, LOCAL),
    "s3_endpoint_url": (ALL_ROLES, LOCAL),
    "aws_access_key_id": (ALL_ROLES, LOCAL),
    "aws_secret_access_key": (ALL_ROLES, LOCAL),
    "sarvam_api_key": (ENGINE_WORKER, DEPLOYED),
    "anthropic_api_key": (ENGINE_WORKER, DEPLOYED),
    "elevenlabs_api_key": (ENGINE_WORKER, DEPLOYED),
    "deepgram_api_key": (ENGINE, DEPLOYED),
    "sentry_dsn": (ALL_ROLES, DEPLOYED),
}
DEV_ONLY: frozenset[str] = frozenset(
    {"dev_kms_key", "s3_endpoint_url", "carrier_media_base_url", "aws_access_key_id", "aws_secret_access_key"}
)


class EnvironExtras(PydanticBaseSettingsSource):
    """Unknown KAHIYE_* process variables, so numbered token keys arrive and typos trip extra="forbid"."""

    def get_field_value(self, field: FieldInfo, field_name: str) -> tuple[Any, str, bool]:
        return None, field_name, False

    def __call__(self) -> dict[str, Any]:
        fields = self.settings_cls.model_fields
        known = {f"KAHIYE_{name.upper()}" for name, field in fields.items() if field.validation_alias is None}
        return {k.lower(): v for k, v in os.environ.items() if k.startswith("KAHIYE_") and v and k not in known}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="KAHIYE_", extra="forbid", env_ignore_empty=True, frozen=True, hide_input_in_errors=True
    )

    env: Env
    base_domain: Host | None = None
    aws_region: str = "ap-south-1"
    voice_base_url: HttpUrlStr | None = Field(
        default_factory=lambda d: (
            f"https://voice.{d['base_domain']}" if d["base_domain"] and d["env"] != "dev" else None
        )
    )
    fallback_base_url: HttpUrlStr | None = Field(
        default_factory=lambda d: (
            f"https://kahiye-{d['env']}-fallback.s3.{d['aws_region']}.amazonaws.com" if d["env"] in DEPLOYED else None
        )
    )
    app_origin: HttpUrlStr = Field(
        default_factory=lambda d: f"https://app.{d['base_domain']}" if d["base_domain"] else "http://localhost:3000"
    )
    carrier_media_base_url: HttpUrlStr | None = None
    replica_id: str | None = None
    engine_bind: str = "127.0.0.1"
    engine_port: int = 8101
    engine_host: str | None = Field(default_factory=lambda d: "localhost" if d["env"] in LOCAL else None)
    engine_az: str | None = Field(default_factory=lambda d: "local" if d["env"] in LOCAL else None)
    engine_cap: int | None = None
    provider_mode: Literal["live", "fake"] = "live"
    api_port: int = 8000
    api_internal_url: HttpUrlStr = "http://127.0.0.1:8000"
    trusted_proxy_hops: int = Field(default_factory=lambda d: 1 if d["env"] in DEPLOYED else 0)
    webrtc_ice_servers: str = "stun:stun.l.google.com:19302"
    database_url: PostgresDsn | None = None
    auth_database_url: PostgresDsn | None = None
    migrate_database_url: PostgresDsn | None = None
    bootstrap_database_url: PostgresDsn | None = None
    db_pool_size: int = 5
    db_max_overflow: int = 2
    token_keys: dict[Kid, Key32] = {}
    token_active_kid: Kid = 1
    phone_hmac_key: Key32 | None = None
    csrf_key: Key32 | None = None
    dev_kms_key: Key32 | None = None
    kms_key_id: str | None = None
    s3_sse_kms_key_id: str | None = Field(default_factory=lambda d: d["kms_key_id"])
    s3_endpoint_url: HttpUrlStr | None = None
    aws_access_key_id: SecretStr | None = Field(default=None, validation_alias="AWS_ACCESS_KEY_ID")
    aws_secret_access_key: SecretStr | None = Field(default=None, validation_alias="AWS_SECRET_ACCESS_KEY")
    bucket_recordings: str = Field(default_factory=lambda d: f"kahiye-{d['env']}-recordings")
    bucket_exports: str = Field(default_factory=lambda d: f"kahiye-{d['env']}-exports")
    bucket_audio_cache: str = Field(default_factory=lambda d: f"kahiye-{d['env']}-audio-cache")
    bucket_fallback: str = Field(default_factory=lambda d: f"kahiye-{d['env']}-fallback")
    sarvam_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    deepgram_api_key: SecretStr | None = None
    elevenlabs_api_key: SecretStr | None = None
    email_backend: Literal["ses", "console"] = Field(
        default_factory=lambda d: "ses" if d["env"] in DEPLOYED else "console"
    )
    email_from: Email = Field(default_factory=lambda d: f"no-reply@{d['base_domain'] or 'localhost'}")
    sentry_dsn: SecretStr | None = None
    plivo_auth_id: str | None = None
    plivo_auth_token: SecretStr | None = None
    vpc_cidr: IPv4Network | None = None

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return init_settings, EnvironExtras(settings_cls), env_settings, dotenv_settings

    @model_validator(mode="before")
    @classmethod
    def _fold_token_keys(cls, data: dict[str, Any]) -> dict[str, Any]:
        if data.get("env") not in ENVS:
            raise ValueError("KAHIYE_ENV must be dev, test, staging or prod")
        if "token_keys" in data:
            raise ValueError("KAHIYE_TOKEN_KEYS is not a setting; use KAHIYE_TOKEN_KEY_<kid>")
        keys = {int(m[1]): v for k, v in data.items() if (m := TOKEN_KEY.match(k))}
        if not keys:
            return data
        return {k: v for k, v in data.items() if not TOKEN_KEY.match(k)} | {"token_keys": keys}

    @field_validator("webrtc_ice_servers")
    @classmethod
    def _check_ice_servers(cls, value: str) -> str:
        if value.strip() != "none" and not all(i.strip().startswith(ICE_SCHEMES) for i in value.split(",")):
            raise ValueError(
                "webrtc_ice_servers must be 'none' or a comma-separated list of stun:, turn: or turns: URLs"
            )
        return value

    def ice_server_urls(self) -> list[str]:
        if self.webrtc_ice_servers.strip() == "none":
            return []
        return [i.strip() for i in self.webrtc_ice_servers.split(",")]

    @model_validator(mode="after")
    def _refuse_misplaced(self) -> Self:
        if self.env in DEPLOYED:
            if dev_only := [self._variable(f) for f in sorted(DEV_ONLY) if getattr(self, f) is not None]:
                raise ValueError(f"{', '.join(dev_only)} not allowed when KAHIYE_ENV={self.env}")
            if self.email_backend == "console":
                raise ValueError(f"KAHIYE_EMAIL_BACKEND=console not allowed when KAHIYE_ENV={self.env}")
        if self.provider_mode == "fake" and self.env != "test":
            raise ValueError("KAHIYE_PROVIDER_MODE=fake is allowed only when KAHIYE_ENV=test")
        return self

    def _variable(self, field: str) -> str:
        if field == "token_keys":
            return f"KAHIYE_TOKEN_KEY_{self.token_active_kid}"
        alias = type(self).model_fields[field].validation_alias
        return alias if isinstance(alias, str) else f"KAHIYE_{field.upper()}"

    def _absent(self, field: str) -> bool:
        if field == "token_keys":
            return self.token_active_kid not in self.token_keys
        return getattr(self, field) is None

    def missing_for(self, role: Role) -> list[str]:
        return [
            self._variable(field)
            for field, (roles, envs) in REQUIRED.items()
            if role in roles and self.env in envs and self._absent(field)
        ]

    def require_role(self, role: Role) -> None:
        if missing := self.missing_for(role):
            raise SettingsError(missing)

    def require(self, *fields: str) -> None:
        if missing := [self._variable(f) for f in fields if self._absent(f)]:
            raise SettingsError(missing)


def load_settings() -> Settings:
    return Settings(_env_file=None if "KAHIYE_ENV" in os.environ else ENV_FILE)  # pyright: ignore[reportCallIssue]
