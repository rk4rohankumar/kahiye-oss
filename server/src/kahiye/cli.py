import asyncio
import json
import logging.config
import re
import sys
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal, NoReturn
from uuid import UUID

import httpx
import procrastinate
import psycopg
import typer
import uvicorn
from alembic.util import CommandError
from procrastinate.exceptions import ConnectorException
from pydantic import BaseModel, ValidationError
from sqlalchemy import null, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from kahiye.api.app import create_app as create_api_app
from kahiye.api.openapi_export import write_all
from kahiye.audio import PrerenderError, PrerenderReport, SpeechError, prerender_tenant, speech_for
from kahiye.audio.fallback import FallbackRefused, publish_fallback_xml
from kahiye.auth.service import INVITE_TTL, InvalidEmail, InviteIssued, grant_platform_admin, normalise_email
from kahiye.callee.conformance import ConformanceReport, Poster, local_poster, run_conformance, safe_poster
from kahiye.callsetup import PrepareRefused, faults_allowed
from kahiye.contracts import CallCreate, Faults, TurnProfile
from kahiye.contracts.schemas_export import REPO_ROOT
from kahiye.core.audit import SYSTEM
from kahiye.core.bootstrap import BootstrapRefused, bootstrap_db
from kahiye.core.db import create_engine, required_dsn, tenant_tx
from kahiye.core.email import deliver, email_backend
from kahiye.core.ids import new_id
from kahiye.core.kms import KmsError, kms_from_settings
from kahiye.core.logging import LOG_CONFIG, configure_logging
from kahiye.core.migrate import MigrateRefused, migrate
from kahiye.core.models.config import Agent
from kahiye.core.models.runtime import CallSnapshot
from kahiye.core.models.telephony import PhoneNumber
from kahiye.core.models.tenancy import Tenant
from kahiye.core.platform_settings import (
    PlatformSettings,
    PlatformSettingsRefused,
    allowlist_add,
    allowlist_remove,
    load_platform_settings,
    set_platform_setting,
)
from kahiye.core.safe_http import SafeHttp
from kahiye.core.settings import LOCAL, Env, Role, Settings, SettingsError, load_settings
from kahiye.core.storage import Storage, StorageError
from kahiye.emails import duration_text, invite_link, render_email
from kahiye.jobs import app as jobs_app
from kahiye.jobs.worker import run_worker
from kahiye.outbound.intents import IntentError, Requester, create_call_intent
from kahiye.outbound.smoke import SmokeReport, wait_for_terminal
from kahiye.postcall.turn_report import Report, build_report, load_rows, read_review, render_markdown
from kahiye.telephony.plivo.applications import PlivoApiError
from kahiye.tenants.api_keys import SCOPES, NewApiKey, create_api_key, revoke_api_key
from kahiye.tenants.integrations import load_lookup_test, mark_conformance
from kahiye.tenants.seed_dev import SeedRefused, SeedResult, SeedUsageError, seed_dev
from kahiye.tenants.service import find_tenant_id

app = typer.Typer(no_args_is_help=True, pretty_exceptions_enable=False)
platform_settings_app = typer.Typer(no_args_is_help=True, help="Show or change the single platform_settings row.")
allowlist_app = typer.Typer(no_args_is_help=True, help="Media-endpoint allowlist: every host carries an ADR number.")
api_keys_app = typer.Typer(no_args_is_help=True, help="Create or revoke tenant API keys.")
audio_app = typer.Typer(no_args_is_help=True, help="Prerender the fixed texts into the audio cache.")
faults_app = typer.Typer(
    no_args_is_help=True, help="Inject faults on a number's inbound calls (dev, test or internal tenants)."
)
turn_profile_app = typer.Typer(no_args_is_help=True, help="Turn-profile overrides and exports.")
fallback_app = typer.Typer(no_args_is_help=True, help="Publish the static fallback XML and its WAVs.")
platform_admin_app = typer.Typer(no_args_is_help=True, help="Platform administrators.")
schemas_app = typer.Typer(no_args_is_help=True, help="Export the contract JSON schemas and the OpenAPI document.")
contract_test_app = typer.Typer(no_args_is_help=True, help="Run contracts/conformance against a tenant endpoint.")
platform_settings_app.add_typer(allowlist_app, name="allowlist")
app.add_typer(platform_settings_app, name="platform-settings")
app.add_typer(platform_admin_app, name="platform-admin")
app.add_typer(api_keys_app, name="api-keys")
app.add_typer(audio_app, name="audio")
app.add_typer(faults_app, name="faults")
app.add_typer(turn_profile_app, name="turn-profile")
app.add_typer(fallback_app, name="fallback")
app.add_typer(schemas_app, name="schemas")
app.add_typer(contract_test_app, name="contract-test")
PRERENDER_SKIPPED = (
    "warning: audio prerender skipped: set KAHIYE_SARVAM_API_KEY in server/.env,"
    " then run kahiye audio prerender --tenant demo"
)


EMAIL_SHAPE = re.compile(r"^[^@\s]+@[^@\s]+$")


class CliRefused(Exception):
    pass


@app.callback()
def cli() -> None:
    """kahiye: run a role (api, engine, worker) or an operator command."""


def fail(message: str) -> NoReturn:
    typer.echo(message, err=True)
    raise typer.Exit(1)


def describe(err: ValidationError, root: str = "settings") -> str:
    errors = [e for e in err.errors() if e["type"] != "default_factory_not_called"]
    return "\n".join(f"{'.'.join(map(str, e['loc'])) or root}: {e['msg']}" for e in errors)


def settings_or_fail() -> Settings:
    try:
        return load_settings()
    except ValidationError as err:
        fail(describe(err))


def settings_requiring(*fields: str) -> Settings:
    settings = settings_or_fail()
    try:
        settings.require(*fields)
    except SettingsError as err:
        fail(str(err))
    return settings


def run_db[T](settings: Settings, work: Callable[[AsyncEngine], Awaitable[T]]) -> T:
    async def main() -> T:
        engine = create_engine(required_dsn(settings, "database_url"))
        try:
            return await work(engine)
        finally:
            await engine.dispose()

    try:
        return asyncio.run(main())
    except DBAPIError as err:
        fail(str(err.orig))


def storage_fields(settings: Settings) -> tuple[str, ...]:
    return ("s3_endpoint_url", "aws_access_key_id", "aws_secret_access_key") if settings.env in LOCAL else ()


async def prerender(
    settings: Settings, engine: AsyncEngine, tenant_id: UUID, agent_id: UUID | None = None
) -> PrerenderReport:
    async with httpx.AsyncClient() as http:
        return await prerender_tenant(
            engine, Storage(settings), speech_for(settings, http), tenant_id, agent_id=agent_id
        )


@app.command()
def serve(role: Annotated[Role, typer.Option(help="The role this process runs.")]) -> None:
    """Run one role's process; boot refuses missing or misplaced settings."""
    settings = settings_or_fail()
    try:
        settings.require_role(role)
    except SettingsError as err:
        fail(str(err))
    configure_logging(settings.env)
    if role is Role.api:
        host = "127.0.0.1" if settings.env in ("dev", "test") else "0.0.0.0"
        uvicorn.run(create_api_app(settings), host=host, port=settings.api_port, log_config=LOG_CONFIG)
    elif role is Role.engine:
        from kahiye.engine.app import create_app as create_engine_app

        uvicorn.run(
            create_engine_app(settings),
            host=settings.engine_bind,
            port=settings.engine_port,
            log_config=LOG_CONFIG,
        )
    else:
        logging.config.dictConfig(LOG_CONFIG)
        try:
            asyncio.run(run_worker(settings))
        except ConnectorException as err:
            fail(str(err.__cause__ or err))


@app.command("bootstrap-db")
def bootstrap_db_command(
    ops_ro_password_stdin: Annotated[
        bool, typer.Option(help="Read the ops_ro password from one line of stdin.")
    ] = False,
) -> None:
    """Create or update the roles, the kahiye database and its schemas; never drops anything."""
    settings = settings_or_fail()
    password = None
    if ops_ro_password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
        if not password:
            fail("--ops-ro-password-stdin: empty password on stdin")
    try:
        report = bootstrap_db(settings, ops_ro_password=password)
    except (SettingsError, BootstrapRefused, psycopg.Error) as err:
        fail(str(err))
    typer.echo("\n".join(report))


@app.command("migrate")
def migrate_command(to: Annotated[str, typer.Option(help="Target revision.")] = "head") -> None:
    """Apply Alembic revisions as app_owner; staging and prod refuse a downgrade."""
    settings = settings_or_fail()
    try:
        migrate(settings, to)
    except (SettingsError, MigrateRefused, CommandError) as err:
        fail(str(err))
    except DBAPIError as err:
        fail(str(err.orig))
    typer.echo(f"migrated to {to}")


@platform_settings_app.command("show")
def platform_settings_show_command() -> None:
    """Print the platform settings as JSON."""
    settings = settings_requiring("database_url")

    async def show(engine: AsyncEngine) -> PlatformSettings:
        async with engine.connect() as conn:
            return await load_platform_settings(conn)

    typer.echo(run_db(settings, show).model_dump_json(indent=2))


@platform_settings_app.command("set")
def platform_settings_set_command(
    key: str, value: Annotated[str, typer.Argument(help="The new value as JSON, for example 8 or '\"2026-11-17\"'.")]
) -> None:
    """Change one platform setting; media_endpoint_allowlist has its own commands."""
    settings = settings_requiring("database_url")
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as err:
        fail(f"{key}: invalid JSON: {err}")
    try:
        updated = run_db(settings, lambda engine: set_platform_setting(engine, key, parsed, updated_by="cli"))
    except PlatformSettingsRefused as err:
        fail(str(err))
    except ValidationError as err:
        fail(describe(err))
    typer.echo(updated.model_dump_json(indent=2))


@allowlist_app.command("add")
def allowlist_add_command(
    host: str, adr: Annotated[str, typer.Option(help="The ADR number recording a passing real call, e.g. 0001.")]
) -> None:
    """Allow a media endpoint host; an existing host has its ADR replaced."""
    settings = settings_requiring("database_url")
    try:
        run_db(settings, lambda engine: allowlist_add(engine, host, adr, updated_by="cli"))
    except ValidationError as err:
        fail(describe(err))
    typer.echo(f"allowlisted {host.lower()} (ADR {adr})")


@allowlist_app.command("remove")
def allowlist_remove_command(host: str) -> None:
    """Remove a media endpoint host; removing a missing host is a no-op."""
    settings = settings_requiring("database_url")
    run_db(settings, lambda engine: allowlist_remove(engine, host, updated_by="cli"))
    typer.echo(f"removed {host.lower()}")


@platform_admin_app.command("grant")
def platform_admin_grant_command(email: Annotated[str, typer.Option(help="The administrator's email.")]) -> None:
    """Make a user a platform admin, inviting them first when needed; prints the invite link in dev and test."""
    settings = settings_requiring("database_url", "auth_database_url")
    address = normalise_email(email)
    if not EMAIL_SHAPE.match(address):
        typer.echo(f"--email: not an email address: {email}", err=True)
        raise typer.Exit(2)

    async def grant() -> InviteIssued:
        engine = create_engine(required_dsn(settings, "auth_database_url"))
        try:
            return await grant_platform_admin(engine, address, datetime.now(UTC))
        finally:
            await engine.dispose()

    try:
        issued = asyncio.run(grant())
    except InvalidEmail:
        typer.echo(f"--email: not an email address: {email}", err=True)
        raise typer.Exit(2) from None
    except DBAPIError as err:
        fail(str(err.orig))
    typer.echo(f"platform admin: {issued.user.email}")
    if issued.token is None:
        return
    link = invite_link(settings, issued.token)
    if settings.env in ("dev", "test"):
        typer.echo(f"invite link (shown once): {link}")
        return
    message = render_email(
        "invite",
        issued.user.email,
        link=link,
        tenant_name="the kahiye platform",
        valid_for=duration_text(INVITE_TTL),
    )
    if not asyncio.run(deliver(email_backend(settings), message)):
        fail("the invite email could not be sent; run the command again")
    typer.echo("invite emailed")


@api_keys_app.command("create")
def api_keys_create_command(
    tenant: Annotated[str, typer.Option(help="The tenant's slug.")],
    name: Annotated[str, typer.Option(help="A label for the key.")],
    scopes: Annotated[str, typer.Option(help=f"Comma-separated, from: {','.join(SCOPES)}.")],
) -> None:
    """Create a tenant API key and print its token, which is shown only this once."""
    settings = settings_requiring("database_url")

    async def create(engine: AsyncEngine) -> NewApiKey | None:
        tenant_id = await find_tenant_id(engine, tenant)
        if tenant_id is None:
            return None
        requested = [scope.strip() for scope in scopes.split(",") if scope.strip()]
        return await create_api_key(engine, tenant_id, name=name, scopes=requested, env=settings.env, actor=SYSTEM)

    try:
        key = run_db(settings, create)
    except ValueError as err:
        fail(str(err))
    if key is None:
        fail(f"no tenant with slug {tenant}")
    typer.echo(key.token)


@api_keys_app.command("revoke")
def api_keys_revoke_command(
    prefix: Annotated[str, typer.Option(help="The 12 hex characters after kh_live_ or kh_test_ in the token.")],
) -> None:
    """Revoke a tenant API key; revoking it again is a no-op."""
    settings = settings_requiring("database_url")
    if not run_db(settings, lambda engine: revoke_api_key(engine, prefix, SYSTEM)):
        fail(f"no API key with prefix {prefix}")
    typer.echo(f"revoked {prefix}")


@app.command("seed-dev")
def seed_dev_command(
    number: Annotated[str, typer.Option(help="The dev DID in E.164; make db passes DEV_NUMBER from the root .env.")],
    fallback_e164: Annotated[
        str, typer.Option(help="The phone that takes fallback calls; needed on the first run.")
    ] = "",
    a2p_dlt_ref: Annotated[str, typer.Option(help="The DLT reference that records the number's A2P declaration.")] = "",
    new_key: Annotated[bool, typer.Option(help="Create another API key even when one is active.")] = False,
    webhook_url: Annotated[
        str, typer.Option(help="The https URL that receives call.escalated; creates or re-points the integration.")
    ] = "",
    new_webhook_secret: Annotated[
        bool, typer.Option(help="Rotate the webhook signing secret; the previous one stays valid as the second.")
    ] = False,
) -> None:
    """Create or update the demo tenant and the dev number, and point its Plivo Application at the voice host."""
    settings = settings_requiring("database_url", "plivo_auth_id", "plivo_auth_token", "voice_base_url", "dev_kms_key")

    async def seed(engine: AsyncEngine) -> SeedResult:
        has_storage = not any(getattr(settings, field) is None for field in storage_fields(settings))
        has_speech = settings.provider_mode == "fake" or settings.sarvam_api_key is not None
        async with httpx.AsyncClient(timeout=15.0) as http:
            return await seed_dev(
                settings,
                engine,
                kms_from_settings(settings),
                http,
                number=number,
                fallback_e164=fallback_e164 or None,
                a2p_dlt_ref=a2p_dlt_ref or None,
                new_key=new_key,
                storage=Storage(settings) if has_storage else None,
                speech=speech_for(settings, http) if has_speech else None,
                webhook_url=webhook_url or None,
                new_webhook_secret=new_webhook_secret,
            )

    try:
        result = run_db(settings, seed)
    except SeedUsageError as err:
        typer.echo(str(err), err=True)
        raise typer.Exit(2) from err
    except (SeedRefused, PlivoApiError, KmsError, httpx.HTTPError) as err:
        fail(str(err))
    typer.echo(f"tenant {result.tenant_id} ({'created' if result.created else 'updated'})")
    typer.echo(f"number {number}")
    typer.echo(f"plivo app {result.plivo_app_id}")
    for warning in result.warnings:
        typer.echo(f"warning: {warning}", err=True)
    if result.api_key:
        typer.echo(f"api key (shown once): {result.api_key.token}")
    if result.webhook_secret:
        typer.echo(f"webhook signing secret (shown once): {result.webhook_secret}")
    if settings.sarvam_api_key is None:
        typer.echo(PRERENDER_SKIPPED, err=True)
        return
    try:
        report = run_db(settings, lambda engine: prerender(settings, engine, result.tenant_id))
    except (PrerenderError, PrepareRefused) as err:
        fail(str(err))
    typer.echo(f"audio prerender: rendered {report.rendered}, skipped {report.skipped}")


@audio_app.command("prerender")
def audio_prerender_command(
    tenant: Annotated[str, typer.Option(help="The tenant's slug.")],
    agent: Annotated[str, typer.Option(help="Only this published agent's slug.")] = "",
) -> None:
    """Render every published agent's fixed texts for every allowed locale; ready entries are skipped."""
    settings = settings_or_fail()
    sarvam = ("sarvam_api_key",) if settings.provider_mode == "live" else ()
    try:
        settings.require("database_url", *sarvam, *storage_fields(settings))
    except SettingsError as err:
        fail(str(err))

    async def run(engine: AsyncEngine) -> PrerenderReport:
        tenant_id = await tenant_or_fail(engine, tenant)
        agent_id = None
        if agent:
            async with tenant_tx(engine, tenant_id) as conn:
                agent_id = await conn.scalar(select(Agent.id).where(Agent.slug == agent, Agent.archived_at.is_(None)))
            if agent_id is None:
                raise CliRefused(f"no agent with slug {agent}")
        return await prerender(settings, engine, tenant_id, agent_id)

    try:
        report = run_db(settings, run)
    except (PrerenderError, PrepareRefused, CliRefused) as err:
        fail(str(err))
    typer.echo(f"rendered {report.rendered}, skipped {report.skipped}")


@fallback_app.command("publish")
def fallback_publish_command(tenant: Annotated[str, typer.Option(help="The tenant's slug.")]) -> None:
    """Render the busy and fallback-apology WAVs and upload the static fallback XML."""
    settings = settings_or_fail()
    sarvam = ("sarvam_api_key",) if settings.provider_mode == "live" else ()
    try:
        settings.require("database_url", *sarvam, *storage_fields(settings))
    except SettingsError as err:
        fail(str(err))

    async def run(engine: AsyncEngine) -> str:
        tenant_id = await tenant_or_fail(engine, tenant)
        async with httpx.AsyncClient() as http:
            return await publish_fallback_xml(
                engine, Storage(settings), speech_for(settings, http), settings, tenant_id
            )

    try:
        digest = run_db(settings, run)
    except (FallbackRefused, SpeechError, StorageError, PrepareRefused) as err:
        fail(str(err))
    typer.echo(f"fallback XML published: {digest}")


@app.command("smoke-call")
def smoke_call_command(
    tenant: Annotated[str, typer.Option(help="The tenant's slug.")],
    to: Annotated[str, typer.Option(help="The phone to ring, in E.164.")],
    from_e164: Annotated[
        str | None, typer.Option("--from", help="The caller ID in E.164; default: the tenant's single live number.")
    ] = None,
    agent: Annotated[str | None, typer.Option(help="An agent slug; default: the tenant's default agent.")] = None,
    variables: Annotated[str, typer.Option(help="Callee variables as a flat JSON object.")] = "{}",
) -> None:
    """Place a call through the service POST /v1/calls uses, wait for its end and print the outcome."""
    settings = settings_requiring("database_url")
    try:
        body = CallCreate.model_validate({"to": to, "agent": agent, "variables": json.loads(variables)})
    except (json.JSONDecodeError, ValidationError) as err:
        typer.echo(describe(err) if isinstance(err, ValidationError) else f"--variables: invalid JSON: {err}", err=True)
        raise typer.Exit(2) from err

    async def place(engine: AsyncEngine) -> SmokeReport:
        if (tenant_id := await find_tenant_id(engine, tenant)) is None:
            fail(f"no tenant with slug {tenant}")
        if from_e164 is not None:
            async with tenant_tx(engine, tenant_id) as conn:
                live = PhoneNumber.e164 == from_e164, PhoneNumber.released_at.is_(None)
                if (number_id := await conn.scalar(select(PhoneNumber.id).where(*live))) is None:
                    fail(f"number not found: {from_e164}")
            body.from_number_id = number_id
        connector = procrastinate.PsycopgConnector(
            conninfo=required_dsn(settings, "database_url"), min_size=1, max_size=1
        )
        async with jobs_app.with_connector(connector).open_async() as jobs:
            result = await create_call_intent(
                engine,
                jobs,
                tenant_id=tenant_id,
                body=body,
                idempotency_key=f"smoke-{new_id()}",
                requester=Requester("system", None),
                now=datetime.now(UTC),
                env=settings.env,
            )
        return await wait_for_terminal(engine, tenant_id, result.accepted.id)

    try:
        report = run_db(settings, place)
    except IntentError as err:
        fail(f"{err.code}: {err.message}")
    except ConnectorException as err:
        fail(str(err.__cause__ or err))
    typer.echo(report.line())
    if report.status != "ended":
        raise typer.Exit(1)


async def set_test_column(
    engine: AsyncEngine,
    env: Env,
    e164: str,
    column: Literal["test_faults", "test_turn_profile"],
    value: dict[str, Any] | None,
) -> None:
    async with engine.connect() as conn:
        owner = (
            await conn.execute(
                text("SELECT tenant_id, phone_number_id FROM platform.resolve_inbound_number(:e164)"), {"e164": e164}
            )
        ).first()
    if owner is None:
        raise CliRefused(f"number not found: {e164}")
    async with tenant_tx(engine, owner.tenant_id) as conn:
        internal = await conn.scalar(select(Tenant.internal).where(Tenant.id == owner.tenant_id))
        if not faults_allowed(env, bool(internal)):
            raise CliRefused(f"faults are not allowed for this number's tenant (KAHIYE_ENV={env}, tenant not internal)")
        await conn.execute(
            update(PhoneNumber)
            .where(PhoneNumber.id == owner.phone_number_id)
            .values({column: null() if value is None else value})
        )


def set_test_column_command(
    column: Literal["test_faults", "test_turn_profile"],
    model: type[BaseModel],
    number: str,
    payload: str | None,
    clear: bool,
) -> None:
    if (payload is None) != clear:
        typer.echo("give either a JSON payload or --clear", err=True)
        raise typer.Exit(2)
    settings = settings_requiring("database_url")
    value = None
    if payload is not None:
        try:
            value = model.model_validate_json(payload).model_dump(mode="json")
        except ValidationError as err:
            fail(describe(err, root=column))
    try:
        run_db(settings, lambda engine: set_test_column(engine, settings.env, number, column, value))
    except CliRefused as err:
        fail(str(err))
    typer.echo(f"{column} {'cleared' if value is None else 'set'} for {number}")


@faults_app.command("set")
def faults_set_command(
    number: Annotated[str, typer.Option(help="The number in E.164 whose inbound calls get the faults.")],
    payload: Annotated[
        str | None, typer.Argument(help="The faults as JSON, for example '{\"stt_fail_after_s\": 20}'.")
    ] = None,
    clear: Annotated[bool, typer.Option(help="Remove the number's faults.")] = False,
) -> None:
    """Set or clear a number's test_faults; refused outside dev and test unless the tenant is internal."""
    set_test_column_command("test_faults", Faults, number, payload, clear)


@turn_profile_app.command("set")
def turn_profile_set_command(
    number: Annotated[str, typer.Option(help="The number in E.164 whose inbound calls get the override.")],
    payload: Annotated[str | None, typer.Argument(help="A complete turn profile as JSON.")] = None,
    clear: Annotated[bool, typer.Option(help="Remove the number's override.")] = False,
) -> None:
    """Set or clear a number's test_turn_profile; refused outside dev and test unless the tenant is internal."""
    set_test_column_command("test_turn_profile", TurnProfile, number, payload, clear)


async def tenant_or_fail(engine: AsyncEngine, slug: str) -> UUID:
    if (tenant_id := await find_tenant_id(engine, slug)) is None:
        fail(f"no tenant with slug {slug}")
    return tenant_id


@turn_profile_app.command("export")
def turn_profile_export_command(
    tenant: Annotated[str, typer.Option(help="The tenant's slug.")],
    call: Annotated[UUID, typer.Option(help="The call whose snapshot holds the profile.")],
    name: Annotated[str, typer.Option(help="The new profile name, for example pstn_v1.")],
    version: Annotated[int, typer.Option(help="The new profile version.")] = 1,
) -> None:
    """Print a call's snapshot turn profile renamed, ready for a migration."""
    settings = settings_requiring("database_url")

    async def config(engine: AsyncEngine) -> dict[str, Any] | None:
        tenant_id = await tenant_or_fail(engine, tenant)
        async with tenant_tx(engine, tenant_id) as conn:
            query = select(CallSnapshot.compiled["turn_profile"]["config"]).where(CallSnapshot.call_id == call)
            return await conn.scalar(query)

    if (found := run_db(settings, config)) is None:
        fail(f"no call with a snapshot: {call}")
    try:
        profile = TurnProfile.model_validate(found | {"name": name, "version": version})
    except ValidationError as err:
        fail(describe(err, root="turn_profile"))
    typer.echo(json.dumps(profile.model_dump(mode="json"), indent=2, ensure_ascii=False))


@app.command("turn-report")
def turn_report_command(
    tenant: Annotated[str, typer.Option(help="The tenant's slug.")],
    since: Annotated[datetime, typer.Option(formats=["%Y-%m-%d"], help="The first day, YYYY-MM-DD (UTC).")],
    review: Annotated[Path | None, typer.Option(help="The owner's review.csv.")] = None,
    refs: Annotated[Path | None, typer.Option(help="A directory of <call_id>.txt WER references.")] = None,
    out: Annotated[Path | None, typer.Option(help="Write the markdown here instead of stdout.")] = None,
) -> None:
    """Compare real calls grouped by turn-profile hash, from call rows and events."""
    settings = settings_requiring("database_url")
    reviews = read_review(review) if review is not None else {}

    async def report(engine: AsyncEngine) -> Report:
        rows = await load_rows(engine, await tenant_or_fail(engine, tenant), since.replace(tzinfo=UTC))
        return build_report(rows, reviews, refs)

    built = run_db(settings, report)
    markdown = render_markdown(built)
    if out is None:
        typer.echo(markdown, nl=False)
        return
    out.write_text(markdown, encoding="utf-8")
    groups = len(built.groups)
    typer.echo(f"wrote {out}: {groups} group{'s' * (groups != 1)}, {sum(built.excluded.values())} excluded")


@schemas_app.command("export")
def schemas_export_command(
    root: Annotated[Path, typer.Option(help="The repository root to write contracts/ under.")] = REPO_ROOT,
) -> None:
    """Write contracts/schemas/*.json and contracts/openapi.json deterministically; needs no database."""
    for path in write_all(root):
        typer.echo(f"wrote {path}")


CONTRACT_TEST_TIMEOUT_S = 5.0


def contract_test_http() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=CONTRACT_TEST_TIMEOUT_S)


def usage_error(message: str) -> NoReturn:
    typer.echo(message, err=True)
    raise typer.Exit(2)


@contract_test_app.command("lookup")
def contract_test_lookup_command(
    url: Annotated[str, typer.Option(help="The tenant's lookup endpoint.")],
    secret_stdin: Annotated[bool, typer.Option(help="Read the signing secret from one line of stdin.")] = False,
    integration: Annotated[
        UUID | None,
        typer.Option(help="Test this stored lookup integration (its secret and auth); a pass enables it."),
    ] = None,
    tenant: Annotated[str | None, typer.Option(help="The tenant's slug; required with --integration.")] = None,
    local: Annotated[
        bool, typer.Option(help="Allow http://127.0.0.1:<port> without safe_http (KAHIYE_ENV dev or test only).")
    ] = False,
) -> None:
    """Run the lookup.v1 conformance cases; prints one line per case and exits 1 on any failure."""
    if integration is not None:
        if tenant is None:
            usage_error("--integration needs --tenant <slug>")
        if secret_stdin or local:
            usage_error("--integration uses the stored signing secret over safe_http: drop --secret-stdin and --local")
        contract_test_integration(url, tenant, integration)
        return
    if not secret_stdin:
        usage_error("--secret-stdin is required: pipe the integration's signing secret on stdin")
    secret = sys.stdin.readline().strip()
    if not secret:
        usage_error("--secret-stdin: empty secret on stdin")
    if local:
        try:
            parsed = httpx.URL(url)
        except httpx.InvalidURL:
            usage_error(f"--url: not a URL: {url}")
        if parsed.scheme != "http" or parsed.host != "127.0.0.1":
            usage_error("--local accepts only http://127.0.0.1:<port> URLs")
        if settings_or_fail().env not in ("dev", "test"):
            fail("--local is allowed only when KAHIYE_ENV is dev or test")

    async def run() -> ConformanceReport:
        async with contract_test_http() as http:
            post: Poster = (
                local_poster(http) if local else safe_poster(SafeHttp(http, total_timeout_s=CONTRACT_TEST_TIMEOUT_S))
            )
            return await run_conformance(url, secret, post, now=lambda: int(time.time()))

    if not print_conformance(asyncio.run(run())):
        raise typer.Exit(1)


def print_conformance(report: ConformanceReport) -> bool:
    if report.error is not None:
        typer.echo(f"FAIL {report.error}")
    for case in report.cases:
        typer.echo(f"{'PASS' if case.passed else 'FAIL'} {case.name}: {case.detail}")
    return report.passed


def contract_test_integration(url: str, tenant: str, integration_id: UUID) -> None:
    settings = settings_requiring("database_url")
    try:
        kms = kms_from_settings(settings)
    except KmsError as err:
        fail(str(err))

    async def run(engine: AsyncEngine) -> ConformanceReport:
        tenant_id = await tenant_or_fail(engine, tenant)
        tested = await load_lookup_test(engine, kms, tenant_id, integration_id)
        if tested is None:
            fail(f"tenant {tenant} has no lookup integration {integration_id}")
        if tested.url != url:
            fail(f"--url does not match the integration's URL {tested.url}")
        async with contract_test_http() as http:
            safe_http = SafeHttp(http, vpc_cidr=settings.vpc_cidr, total_timeout_s=CONTRACT_TEST_TIMEOUT_S)
            post = safe_poster(safe_http, auth=tested.headers)
            report = await run_conformance(url, tested.signing_secret, post, now=lambda: int(time.time()))
        await mark_conformance(engine, tenant_id, integration_id, report, tested=tested)
        return report

    report = run_db(settings, run)
    if not print_conformance(report):
        typer.echo(f"integration {integration_id} disabled until it passes", err=True)
        raise typer.Exit(1)
    typer.echo(f"integration {integration_id} passed and is enabled")


def main() -> None:
    app()
