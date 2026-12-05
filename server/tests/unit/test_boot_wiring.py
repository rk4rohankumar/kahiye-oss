from collections.abc import Iterable, Iterator
from typing import Any

import procrastinate
from fastapi import FastAPI
from fastapi.routing import APIRoute, APIWebSocketRoute

from kahiye.api.app import create_app as create_api_app
from kahiye.core.settings import Settings
from kahiye.engine.app import create_app as create_engine_app
from kahiye.jobs import app as jobs_app

V1_ROUTES = {
    ("POST", "/calls"),
    ("POST", "/test-calls"),
    ("POST", "/preview/call"),
    ("POST", "/auth/login"),
    ("POST", "/auth/logout"),
    ("GET", "/me"),
    ("GET", "/auth/sessions"),
    ("DELETE", "/auth/sessions/{session_id}"),
    ("POST", "/auth/password"),
    ("POST", "/auth/password-reset"),
    ("POST", "/auth/password-reset/confirm"),
    ("POST", "/auth/invitations/accept"),
    *(
        route
        for kind in ("personas", "agents")
        for route in (
            ("POST", f"/{kind}"),
            ("GET", f"/{kind}"),
            ("GET", f"/{kind}/{{config_id}}"),
            ("PUT", f"/{kind}/{{config_id}}/draft"),
            ("POST", f"/{kind}/{{config_id}}/publish"),
            ("GET", f"/{kind}/{{config_id}}/versions"),
            ("POST", f"/{kind}/{{config_id}}/rollback"),
        )
    ),
    ("DELETE", "/api-keys/{key_id}"),
    ("DELETE", "/members/{user_id}"),
    ("GET", "/agents/{config_id}/audio"),
    ("GET", "/audit"),
    ("GET", "/calls"),
    ("GET", "/calls/{call_id}"),
    ("GET", "/calls/{call_id}/sensitive"),
    ("POST", "/calls/{call_id}/recording-url"),
    ("GET", "/agents/{config_id}/versions/{version_id}"),
    ("GET", "/api-keys"),
    ("GET", "/carrier-accounts"),
    ("GET", "/members"),
    ("GET", "/numbers"),
    ("GET", "/personas/{config_id}/versions/{version_id}"),
    ("GET", "/platform/tenants"),
    ("GET", "/tenant/settings"),
    ("GET", "/voices"),
    ("PATCH", "/members/{user_id}"),
    ("PATCH", "/numbers/{number_id}"),
    ("PATCH", "/platform/tenants/{tenant_id}"),
    ("PATCH", "/tenant/settings"),
    ("POST", "/api-keys"),
    ("POST", "/members"),
    ("POST", "/numbers"),
    ("POST", "/platform/tenants"),
    ("POST", "/voices/sample"),
    ("GET", "/contact-attributes"),
    ("PUT", "/contact-attributes"),
    ("GET", "/contacts"),
    ("GET", "/contacts/{contact_id}"),
    ("PUT", "/contacts/{external_id}"),
    ("POST", "/contacts:bulkUpsert"),
    ("POST", "/contacts/import"),
    ("GET", "/integrations/lookup"),
    ("PUT", "/integrations/lookup"),
    ("DELETE", "/integrations/lookup"),
    ("POST", "/integrations/lookup/test"),
    ("POST", "/integrations/lookup/signing-secret"),
    ("GET", "/routing/rules"),
    ("PUT", "/routing/rules"),
    ("GET", "/routing/rules/history"),
    ("GET", "/routing/fields"),
}
EXPECTED_API_ROUTES = {("GET", "/live")} | {
    (m, f"{prefix}{path}") for m, path in V1_ROUTES for prefix in ("/v1", "/api/v1")
}
EXPECTED_ENGINE_ROUTES = {
    ("GET", "/live"),
    ("GET", "/ready"),
    ("POST", "/plivo/answer"),
    ("POST", "/plivo/answer/outbound/{token}"),
    ("POST", "/plivo/hangup"),
    ("POST", "/plivo/hangup/{token}"),
    ("POST", "/plivo/stream-status/{token}"),
    ("GET", "/plivo/transfer-xml/{token}"),
    ("POST", "/plivo/transfer-xml/{token}"),
    ("WS", "/ws/plivo/{replica}/{token}"),
    ("POST", "/webrtc/{replica}/offer"),
    ("PATCH", "/webrtc/{replica}/offer"),
}
EXPECTED_TASKS = {
    "audio.prerender",
    "deliver",
    "dial",
    "lookup_auth_alert",
    "postcall",
    "publish_fallback_xml",
    "reconciler",
    "webhooks_drain",
}
EXPECTED_PERIODIC = {("reconciler", ""), ("webhooks_drain", "")}
PROCRASTINATE_BUILTINS = {
    "builtin:procrastinate.builtin_tasks.remove_old_jobs",
    "procrastinate.builtin_tasks.remove_old_jobs",
}


def flatten(routes_: Iterable[Any], prefix: str = "") -> Iterator[tuple[str, Any]]:
    for route in routes_:
        if inner := getattr(route, "original_router", None):
            yield from flatten(inner.routes, prefix + route.include_context.prefix)
        else:
            yield prefix, route


def routes(app: FastAPI) -> set[tuple[str, str]]:
    found = list(flatten(app.routes))
    http = {
        (method, prefix + route.path)
        for prefix, route in found
        if isinstance(route, APIRoute)
        for method in route.methods or ()
    }
    return http | {("WS", prefix + route.path) for prefix, route in found if isinstance(route, APIWebSocketRoute)}


def kahiye_tasks(app: procrastinate.App) -> set[str]:
    return {name for name in app.tasks if not name.startswith(("builtin:", "procrastinate."))}


def test_boot_registers_every_route_job_and_periodic_task():
    settings = Settings(env="test", replica_id="local")
    assert routes(create_api_app(settings)) == EXPECTED_API_ROUTES
    assert routes(create_engine_app(settings)) == EXPECTED_ENGINE_ROUTES
    assert kahiye_tasks(jobs_app) == EXPECTED_TASKS
    assert set(jobs_app.tasks) - kahiye_tasks(jobs_app) == PROCRASTINATE_BUILTINS
    assert set(jobs_app.periodic_registry.periodic_tasks) == EXPECTED_PERIODIC
