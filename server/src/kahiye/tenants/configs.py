from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

import procrastinate
from psycopg.errors import UniqueViolation
from sqlalchemy import func, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from kahiye.compiler import CheckError, CheckReport, PlatformTexts, check_agent, check_persona
from kahiye.contracts import AgentConfig, PersonaConfig, config_hash
from kahiye.core.audit import Actor, write_audit
from kahiye.core.db import tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.auth import User
from kahiye.core.models.config import Agent, AgentVersion, Persona, PersonaVersion
from kahiye.core.models.platform import TurnProfileRow
from kahiye.core.models.telephony import PhoneNumber
from kahiye.core.models.tenancy import Tenant
from kahiye.jobs.audio import defer_prerender
from kahiye.tenants.settings import TenantSettings

Kind = Literal["persona", "agent"]
TABLES = {"persona": (Persona, PersonaVersion), "agent": (Agent, AgentVersion)}
MODELS: dict[Kind, type[PersonaConfig] | type[AgentConfig]] = {"persona": PersonaConfig, "agent": AgentConfig}


@dataclass(frozen=True)
class ConfigRow:
    id: UUID
    slug: str
    name: str
    revision: int
    draft_config: dict[str, Any]
    current_version_id: UUID | None
    current_version_no: int | None


@dataclass(frozen=True)
class VersionRow:
    id: UUID
    version_no: int
    config_hash: str
    published_at: datetime
    published_by_email: str | None = None


@dataclass(frozen=True)
class VersionDetailRow(VersionRow):
    config: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PublishOutcome:
    version: VersionRow
    warnings: list[str]


class RevisionMismatch(Exception):
    def __init__(self, revision: int) -> None:
        super().__init__(f"the draft is at revision {revision}")
        self.revision = revision


class SlugTaken(Exception):
    pass


class NotFound(Exception):
    pass


class PublishRejected(Exception):
    def __init__(self, errors: list[CheckError]) -> None:
        super().__init__("the draft cannot be published")
        self.errors = errors


def _parent_of(kind: Kind) -> Any:
    _, versions = TABLES[kind]
    return versions.persona_id if kind == "persona" else versions.agent_id


async def _row(conn: AsyncConnection, kind: Kind, config_id: UUID, *, lock: bool = False) -> ConfigRow:
    parent, versions = TABLES[kind]
    query = (
        select(
            parent.id,
            parent.slug,
            parent.name,
            parent.revision,
            parent.draft_config,
            parent.current_version_id,
            versions.version_no,
        )
        .outerjoin(versions, versions.id == parent.current_version_id)
        .where(parent.id == config_id, parent.archived_at.is_(None))
    )
    found = (await conn.execute(query.with_for_update(of=parent) if lock else query)).one_or_none()
    if found is None:
        raise NotFound(f"{kind} {config_id} does not exist")
    return ConfigRow(*found)


async def insert_published(
    conn: AsyncConnection,
    kind: Kind,
    tenant_id: UUID,
    config_id: UUID,
    model: PersonaConfig | AgentConfig,
    *,
    version_id: UUID | None = None,
    version_no: int = 1,
    published_by: UUID | None = None,
) -> VersionRow:
    parent, versions = TABLES[kind]
    row = (
        await conn.execute(
            insert(versions)
            .values(
                {
                    "id": version_id or new_id(),
                    "tenant_id": tenant_id,
                    _parent_of(kind).key: config_id,
                    "version_no": version_no,
                    "config": model.model_dump(mode="json"),
                    "config_hash": config_hash(model),
                    "published_by": published_by,
                }
            )
            .returning(versions.id, versions.version_no, versions.config_hash, versions.published_at)
        )
    ).one()
    await conn.execute(update(parent).where(parent.id == config_id).values(current_version_id=row.id))
    return VersionRow(*row)


async def create(
    db: AsyncEngine, tenant_id: UUID, kind: Kind, *, slug: str, name: str, config: dict[str, Any], actor: Actor
) -> ConfigRow:
    model = MODELS[kind].model_validate(config)
    parent, _ = TABLES[kind]
    config_id = new_id()
    model_json = model.model_dump(mode="json")
    try:
        async with tenant_tx(db, tenant_id) as conn:
            await conn.execute(
                insert(parent).values(
                    id=config_id,
                    tenant_id=tenant_id,
                    slug=slug,
                    name=name,
                    draft_config=model_json,
                    revision=1,
                )
            )
            await write_audit(conn, tenant_id, actor, "config.created", kind, str(config_id), after=model_json)
            return await _row(conn, kind, config_id)
    except IntegrityError as err:
        if (
            isinstance(err.orig, UniqueViolation)
            and err.orig.diag.constraint_name == f"{parent.__tablename__}_tenant_id_slug_key"
        ):
            raise SlugTaken(f"slug {slug} is taken") from err
        raise


async def put_draft(
    db: AsyncEngine,
    tenant_id: UUID,
    kind: Kind,
    config_id: UUID,
    *,
    if_match: int,
    config: dict[str, Any],
    actor: Actor,
) -> ConfigRow:
    model = MODELS[kind].model_validate(config)
    parent, _ = TABLES[kind]
    after = model.model_dump(mode="json")
    async with tenant_tx(db, tenant_id) as conn:
        before = await conn.scalar(
            select(parent.draft_config).where(parent.id == config_id, parent.revision == if_match)
        )
        updated = await conn.execute(
            update(parent)
            .where(parent.id == config_id, parent.revision == if_match, parent.archived_at.is_(None))
            .values(draft_config=after, revision=parent.revision + 1, updated_at=func.now())
        )
        row = await _row(conn, kind, config_id)
        if updated.rowcount == 0:
            raise RevisionMismatch(row.revision)
        await write_audit(
            conn, tenant_id, actor, "config.draft_saved", kind, str(config_id), before=before, after=after
        )
        return row


async def _db_checks(
    conn: AsyncConnection, tenant_id: UUID, config_id: UUID, agent: AgentConfig
) -> tuple[list[CheckError], PersonaConfig | None]:
    errors = []
    persona = None
    persona_config = await conn.scalar(
        select(PersonaVersion.config)
        .join(Persona, Persona.current_version_id == PersonaVersion.id)
        .where(Persona.id == agent.default_persona_id, Persona.archived_at.is_(None))
    )
    if persona_config is None:
        message = f"persona {agent.default_persona_id} has no published version"
        errors.append(CheckError(("default_persona_id",), message, "persona_unpublished"))
    else:
        persona = PersonaConfig.model_validate(persona_config)
    if (ref := agent.turn_profile) is not None:
        active = await conn.scalar(
            select(TurnProfileRow.name).where(
                TurnProfileRow.name == ref.name,
                TurnProfileRow.version == ref.version,
                TurnProfileRow.status == "active",
            )
        )
        if active is None:
            message = f"turn profile {ref.name} v{ref.version} is not an active turn profile"
            errors.append(CheckError(("turn_profile",), message, "turn_profile_missing"))
    errors += await _runnable(conn, tenant_id, config_id, agent)
    return errors, persona


async def _runnable(conn: AsyncConnection, tenant_id: UUID, config_id: UUID, agent: AgentConfig) -> list[CheckError]:
    default = await conn.scalar(select(Tenant.default_agent_id).where(Tenant.id == tenant_id))
    inbound_default = await conn.scalar(
        select(func.count())
        .select_from(PhoneNumber)
        .where(PhoneNumber.inbound_default_agent_id == config_id, PhoneNumber.released_at.is_(None))
    )
    needs = {"inbound", "outbound"} if default == config_id else {"inbound"} if inbound_default else set()
    missing = sorted(needs - set(agent.directions))
    message = "this agent is a default and must take {} calls; repoint the default first"
    return [CheckError(("directions",), message.format(d), "defaults_not_runnable") for d in missing]


async def _agents_using(conn: AsyncConnection, persona_id: UUID) -> list[tuple[str, str, AgentConfig]]:
    rows = await conn.execute(
        select(Agent.slug, Agent.name, AgentVersion.config)
        .join(AgentVersion, Agent.current_version_id == AgentVersion.id)
        .where(Agent.archived_at.is_(None))
        .order_by(Agent.slug)
    )
    agents = [(slug, name, AgentConfig.model_validate(config)) for slug, name, config in rows]
    return [(slug, name, agent) for slug, name, agent in agents if agent.default_persona_id == persona_id]


@dataclass(frozen=True)
class _Checks:
    legal_name: str
    settings: TenantSettings
    platform: PlatformTexts

    @classmethod
    async def load(cls, conn: AsyncConnection, tenant_id: UUID, platform: PlatformTexts) -> "_Checks":
        tenant = (await conn.execute(select(Tenant.legal_name, Tenant.settings).where(Tenant.id == tenant_id))).one()
        return cls(tenant.legal_name, TenantSettings.model_validate(tenant.settings), platform)

    def agent(self, agent: AgentConfig, persona: PersonaConfig, name: str) -> CheckReport:
        settings = self.settings
        return check_agent(
            agent,
            persona,
            agent_name=name,
            brand=settings.brand,
            legal_name=self.legal_name,
            constants=settings.constants,
            escalation_phrases=settings.escalation_phrases,
            platform=self.platform,
        )

    async def persona(self, conn: AsyncConnection, persona_id: UUID, persona: PersonaConfig) -> list[CheckError]:
        errors = check_persona(persona, self.platform, escalation_phrases=self.settings.escalation_phrases).errors
        for slug, name, agent in await _agents_using(conn, persona_id):
            report = self.agent(agent, persona, name)
            errors += [CheckError(("agents", slug, *error.loc), error.msg, error.type) for error in report.errors]
        return errors


async def publish(
    db: AsyncEngine,
    jobs: procrastinate.App,
    tenant_id: UUID,
    kind: Kind,
    config_id: UUID,
    *,
    if_match: int,
    actor: Actor,
    platform: PlatformTexts,
) -> PublishOutcome:
    _, versions = TABLES[kind]
    async with tenant_tx(db, tenant_id) as conn:
        row = await _row(conn, kind, config_id, lock=True)
        if row.revision != if_match:
            raise RevisionMismatch(row.revision)
        model = MODELS[kind].model_validate(row.draft_config)
        checks = await _Checks.load(conn, tenant_id, platform)
        warnings: list[str] = []
        if isinstance(model, PersonaConfig):
            errors = await checks.persona(conn, config_id, model)
        else:
            errors, persona = await _db_checks(conn, tenant_id, config_id, model)
            if persona is not None:
                report = checks.agent(model, persona, row.name)
                errors, warnings = report.errors + errors, report.warnings
        if errors:
            raise PublishRejected(errors)
        latest = await conn.scalar(select(func.max(versions.version_no)).where(_parent_of(kind) == config_id))
        version = await insert_published(
            conn,
            kind,
            tenant_id,
            config_id,
            model,
            version_no=(latest or 0) + 1,
            published_by=actor.id if actor.kind in ("user", "platform_admin") else None,
        )
        await write_audit(
            conn,
            tenant_id,
            actor,
            "config.published",
            kind,
            str(config_id),
            after={
                "version_id": str(version.id),
                "version_no": version.version_no,
                "config_hash": version.config_hash,
            },
        )
    await defer_prerender(jobs, tenant_id)
    return PublishOutcome(version=version, warnings=warnings)


async def rollback(
    db: AsyncEngine,
    tenant_id: UUID,
    kind: Kind,
    config_id: UUID,
    *,
    version_id: UUID,
    platform: PlatformTexts,
    actor: Actor,
) -> ConfigRow:
    parent, versions = TABLES[kind]
    async with tenant_tx(db, tenant_id) as conn:
        current = await _row(conn, kind, config_id, lock=True)
        config = await conn.scalar(
            select(versions.config).where(versions.id == version_id, _parent_of(kind) == config_id)
        )
        if config is None:
            raise NotFound(f"version {version_id} is not a version of {kind} {config_id}")
        if kind == "agent":
            errors = await _runnable(conn, tenant_id, config_id, AgentConfig.model_validate(config))
        else:
            checks = await _Checks.load(conn, tenant_id, platform)
            errors = await checks.persona(conn, config_id, PersonaConfig.model_validate(config))
        if errors:
            raise PublishRejected(errors)
        await conn.execute(update(parent).where(parent.id == config_id).values(current_version_id=version_id))
        await write_audit(
            conn,
            tenant_id,
            actor,
            "config.rolled_back",
            kind,
            str(config_id),
            before={
                "current_version_id": None if current.current_version_id is None else str(current.current_version_id)
            },
            after={"current_version_id": str(version_id)},
        )
        return await _row(conn, kind, config_id)


async def get(db: AsyncEngine, tenant_id: UUID, kind: Kind, config_id: UUID) -> ConfigRow:
    async with tenant_tx(db, tenant_id) as conn:
        return await _row(conn, kind, config_id)


async def list_configs(db: AsyncEngine, tenant_id: UUID, kind: Kind) -> list[ConfigRow]:
    parent, _ = TABLES[kind]
    async with tenant_tx(db, tenant_id) as conn:
        ids = (await conn.scalars(select(parent.id).where(parent.archived_at.is_(None)).order_by(parent.slug))).all()
        return [await _row(conn, kind, config_id) for config_id in ids]


def _version_query(versions: Any, *extra: Any) -> Any:
    return (
        select(
            versions.id,
            versions.version_no,
            versions.config_hash,
            versions.published_at,
            User.email,
            *extra,
        )
        .select_from(versions)
        .outerjoin(User, User.id == versions.published_by)
    )


async def list_versions(db: AsyncEngine, tenant_id: UUID, kind: Kind, config_id: UUID) -> list[VersionRow]:
    _, versions = TABLES[kind]
    async with tenant_tx(db, tenant_id) as conn:
        await _row(conn, kind, config_id)
        found = await conn.execute(
            _version_query(versions).where(_parent_of(kind) == config_id).order_by(versions.version_no)
        )
        return [VersionRow(*row) for row in found]


async def get_version(
    db: AsyncEngine, tenant_id: UUID, kind: Kind, config_id: UUID, version_id: UUID
) -> VersionDetailRow:
    _, versions = TABLES[kind]
    async with tenant_tx(db, tenant_id) as conn:
        await _row(conn, kind, config_id)
        found = (
            await conn.execute(
                _version_query(versions, versions.config).where(
                    _parent_of(kind) == config_id, versions.id == version_id
                )
            )
        ).one_or_none()
    if found is None:
        raise NotFound(f"version {version_id} is not a version of {kind} {config_id}")
    return VersionDetailRow(*found)


async def draft_revision(db: AsyncEngine, tenant_id: UUID, slug: str | None) -> int:
    where = Agent.slug == slug if slug is not None else Agent.id == select(Tenant.default_agent_id).scalar_subquery()
    async with tenant_tx(db, tenant_id) as conn:
        found = await conn.scalar(select(Agent.revision).where(where, Agent.archived_at.is_(None)))
    if found is None:
        raise NotFound(f"agent {slug} does not exist")
    return found
