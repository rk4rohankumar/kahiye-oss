from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import asdict
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header
from pydantic import ValidationError

from kahiye.api.deps import ApiDeps, api_deps
from kahiye.api.errors import ApiError
from kahiye.api.permissions import Principal
from kahiye.api.principal import needs
from kahiye.compiler import load_platform_texts
from kahiye.contracts import ConfigCreate, ConfigResource, DraftPut, PublishResult, RollbackBody, VersionSummary
from kahiye.core.audit import Actor
from kahiye.tenants import configs
from kahiye.tenants.configs import Kind

PLURALS: dict[Kind, str] = {"persona": "personas", "agent": "agents"}


Deps = Annotated[ApiDeps, Depends(api_deps)]
Reader = Annotated[Principal, Depends(needs("config:read"))]
Writer = Annotated[Principal, Depends(needs("config:write"))]
IfMatch = Annotated[str | None, Header(alias="If-Match")]


def revision(if_match: str | None, what: str = "draft revision") -> int:
    if if_match is None:
        raise ApiError(428, "if_match_required", "this request needs If-Match: <revision>")
    try:
        return int(if_match.strip().strip('"'))
    except ValueError:
        raise ApiError(422, "validation_failed", f"If-Match must be a {what} number") from None


@asynccontextmanager
async def mapped() -> AsyncIterator[None]:
    try:
        yield
    except configs.NotFound as err:
        raise ApiError(404, "not_found", str(err)) from err
    except configs.RevisionMismatch as err:
        raise ApiError(412, "revision_mismatch", str(err)) from err
    except configs.SlugTaken as err:
        raise ApiError(409, "slug_taken", str(err)) from err
    except configs.PublishRejected as err:
        errors = [{"loc": list(e.loc), "msg": e.msg, "type": e.type} for e in err.errors]
        raise ApiError(422, "publish_rejected", "the draft cannot be published", errors) from err
    except ValidationError as err:
        errors = [{"loc": ["body", "config", *e["loc"]], "msg": e["msg"], "type": e["type"]} for e in err.errors()]
        raise ApiError(422, "validation_failed", "the request is invalid", errors) from err


def actor(caller: Principal) -> Actor:
    return caller.actor


def resource(row: configs.ConfigRow) -> ConfigResource:
    return ConfigResource(**asdict(row))


def routes(kind: Kind) -> dict[str, Callable[..., Awaitable[Any]]]:
    async def create(body: ConfigCreate, deps: Deps, caller: Writer) -> ConfigResource:
        async with mapped():
            return resource(
                await configs.create(
                    deps.db,
                    caller.tenant_id,
                    kind,
                    slug=body.slug,
                    name=body.name,
                    config=body.config,
                    actor=actor(caller),
                )
            )

    async def list_all(deps: Deps, caller: Reader) -> list[ConfigResource]:
        return [resource(row) for row in await configs.list_configs(deps.db, caller.tenant_id, kind)]

    async def get_one(config_id: UUID, deps: Deps, caller: Reader) -> ConfigResource:
        async with mapped():
            return resource(await configs.get(deps.db, caller.tenant_id, kind, config_id))

    async def put_draft(
        config_id: UUID, body: DraftPut, deps: Deps, caller: Writer, if_match: IfMatch = None
    ) -> ConfigResource:
        expected = revision(if_match)
        async with mapped():
            row = await configs.put_draft(
                deps.db, caller.tenant_id, kind, config_id, if_match=expected, config=body.config, actor=actor(caller)
            )
            return resource(row)

    async def publish(config_id: UUID, deps: Deps, caller: Writer, if_match: IfMatch = None) -> PublishResult:
        expected = revision(if_match)
        async with mapped():
            outcome = await configs.publish(
                deps.db,
                deps.jobs,
                caller.tenant_id,
                kind,
                config_id,
                if_match=expected,
                actor=actor(caller),
                platform=load_platform_texts(),
            )
        version = outcome.version
        return PublishResult(
            version_id=version.id,
            version_no=version.version_no,
            config_hash=version.config_hash,
            warnings=outcome.warnings,
        )

    async def versions(config_id: UUID, deps: Deps, caller: Reader) -> list[VersionSummary]:
        async with mapped():
            found = await configs.list_versions(deps.db, caller.tenant_id, kind, config_id)
        return [VersionSummary(**asdict(version)) for version in found]

    async def rollback(config_id: UUID, body: RollbackBody, deps: Deps, caller: Writer) -> ConfigResource:
        async with mapped():
            return resource(
                await configs.rollback(
                    deps.db,
                    caller.tenant_id,
                    kind,
                    config_id,
                    version_id=body.version_id,
                    platform=load_platform_texts(),
                    actor=actor(caller),
                )
            )

    return {
        "create": create,
        "list": list_all,
        "get": get_one,
        "draft": put_draft,
        "publish": publish,
        "versions": versions,
        "rollback": rollback,
    }


def mount(router: APIRouter) -> None:
    for kind, plural in PLURALS.items():
        handlers, base = routes(kind), f"/{plural}"
        router.add_api_route(base, handlers["create"], methods=["POST"], status_code=201)
        router.add_api_route(base, handlers["list"], methods=["GET"])
        router.add_api_route(f"{base}/{{config_id}}", handlers["get"], methods=["GET"])
        router.add_api_route(f"{base}/{{config_id}}/draft", handlers["draft"], methods=["PUT"])
        router.add_api_route(f"{base}/{{config_id}}/publish", handlers["publish"], methods=["POST"], status_code=201)
        router.add_api_route(f"{base}/{{config_id}}/versions", handlers["versions"], methods=["GET"])
        router.add_api_route(f"{base}/{{config_id}}/rollback", handlers["rollback"], methods=["POST"])
