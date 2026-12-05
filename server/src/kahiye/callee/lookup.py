"""The lookup.v1 client: signed POST through SafeHttp with a budget, retries and a circuit breaker (§7.1)."""

import asyncio
import json
import secrets
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

import httpx
import structlog

from kahiye.callee.breaker import Breakers
from kahiye.contracts.callsetup import LookupOutcome, LookupTrace
from kahiye.contracts.lookup import LookupRequest, LookupResponse
from kahiye.core.kms import Kms
from kahiye.core.safe_http import SafeHttp, UnsafeUrl
from kahiye.core.secret_store import Sealed, unseal
from kahiye.core.signing import SIGNATURE_HEADER, sign

SECRET_TTL_S = 300.0
SECRET_CACHE_MAX = 256
BACKOFF_S = 0.3
AUTH_FAILURES = frozenset({401, 403})
HEALTHY: frozenset[LookupOutcome] = frozenset({"matched", "ambiguous", "unmatched"})
AuthFailureHook = Callable[[UUID, UUID], Coroutine[Any, Any, None]]
logger = structlog.get_logger()


@dataclass(frozen=True)
class LookupTarget:
    integration_id: UUID
    url: str
    signing_secrets: tuple[Sealed, ...]
    auth_type: Literal["none", "bearer", "header"]
    header_name: str | None
    auth_secret: Sealed | None


@dataclass
class LookupResult:
    outcome: LookupOutcome
    response: LookupResponse | None
    trace: LookupTrace


@dataclass
class _Attempt:
    outcome: LookupOutcome
    status: int | None = None
    response: LookupResponse | None = None
    retryable: bool = False


class _Misconfigured(Exception):
    pass


def new_request_id() -> str:
    return "req_" + secrets.token_hex(10)


def _no_constants(name: str) -> float:
    raise ValueError(f"{name} is not JSON")


def parse_response(body: bytes) -> LookupResponse:
    """Raises ValueError (including pydantic's ValidationError) or RecursionError on anything but a valid response."""
    return LookupResponse.model_validate(json.loads(body.decode("utf-8"), parse_constant=_no_constants))


def auth_headers(
    auth_type: Literal["none", "bearer", "header"], header_name: str | None, token: str | None
) -> dict[str, str]:
    if auth_type == "none" or token is None:
        return {}
    if auth_type == "bearer":
        return {"Authorization": f"Bearer {token}"}
    return {str(header_name): token}


def _classify(response: LookupResponse) -> tuple[LookupOutcome, LookupResponse | None]:
    if not response.found:
        return "unmatched", None
    candidates = response.candidates or []
    if len(candidates) >= 2:
        return "ambiguous", response
    if len(candidates) == 1:
        return "matched", response.model_copy(update={"contact": candidates[0], "candidates": None})
    return "matched", response


class LookupClient:
    def __init__(
        self,
        http: SafeHttp,
        kms: Kms,
        breakers: Breakers,
        *,
        clock: Callable[[], float] = time.monotonic,
        on_auth_failure: AuthFailureHook | None = None,
    ) -> None:
        self.http, self.kms, self.breakers = http, kms, breakers
        self.clock, self.on_auth_failure = clock, on_auth_failure
        self._secrets: dict[tuple[UUID, UUID], tuple[str, float]] = {}
        self._alerts: set[asyncio.Task[None]] = set()

    async def lookup(
        self,
        tenant_id: UUID,
        target: LookupTarget | None,
        request: LookupRequest,
        *,
        budget_ms: int,
        connect_ms: int | None,
        retries: int,
        deadline: float | None = None,
        hang: bool = False,
    ) -> LookupResult:
        """Never raises (except on cancellation): every failure is an outcome."""
        if target is None:
            return LookupResult("not_configured", None, LookupTrace(outcome="not_configured"))
        started, attempts = self.clock(), 0
        last = _Attempt("timeout")
        while True:
            remaining = budget_ms / 1000
            if deadline is not None:
                remaining = min(remaining, deadline - self.clock())
            if remaining <= 0:
                break
            if not self.breakers.allow(target.integration_id, self.clock()):
                if attempts == 0:
                    return LookupResult("circuit_open", None, LookupTrace(outcome="circuit_open"))
                break
            attempts += 1
            last = await self._attempt(tenant_id, target, request, remaining, connect_ms, hang)
            self.breakers.record(target.integration_id, last.outcome in HEALTHY, self.clock())
            if last.status in AUTH_FAILURES:
                self._alert(tenant_id, target.integration_id)
            if not last.retryable or attempts > retries:
                break
            if deadline is not None and deadline - self.clock() <= BACKOFF_S:
                break
            await asyncio.sleep(BACKOFF_S)
        trace = LookupTrace(
            outcome=last.outcome,
            http_status=last.status,
            latency_ms=round((self.clock() - started) * 1000),
            attempt=attempts,
        )
        return LookupResult(last.outcome, last.response, trace)

    async def _attempt(
        self,
        tenant_id: UUID,
        target: LookupTarget,
        request: LookupRequest,
        remaining_s: float,
        connect_ms: int | None,
        hang: bool,
    ) -> _Attempt:
        request_id = new_request_id()
        try:
            async with asyncio.timeout(remaining_s):
                headers = await self._headers(tenant_id, target)
                body = request.model_copy(update={"request_id": request_id}).model_dump_json().encode()
                headers |= {
                    "Content-Type": "application/json",
                    "X-Kahiye-Request-Id": request_id,
                    SIGNATURE_HEADER: sign(await self._signing(tenant_id, target), body, int(time.time())),
                }
                if hang:
                    await asyncio.Event().wait()
                response = await self.http.post(
                    target.url,
                    content=body,
                    headers=headers,
                    connect_timeout_s=connect_ms / 1000 if connect_ms is not None else None,
                    total_timeout_s=remaining_s,
                )
        except (TimeoutError, httpx.TimeoutException):
            return _Attempt("timeout", retryable=True)
        except httpx.TransportError as err:
            logger.info("lookup_connection_error", integration_id=str(target.integration_id), error=type(err).__name__)
            return _Attempt("error", retryable=True)
        except UnsafeUrl as err:
            logger.warning("lookup_unsafe_url", integration_id=str(target.integration_id), error=str(err))
            return _Attempt("error")
        except Exception as err:
            logger.warning("lookup_failed", integration_id=str(target.integration_id), error=type(err).__name__)
            return _Attempt("error")
        status = response.status_code
        if status == 404:
            return _Attempt("unmatched", status)
        if status != 200:
            return _Attempt("error", status, retryable=status >= 500)
        if response.truncated:
            return _Attempt("error", status)
        try:
            outcome, parsed = _classify(parse_response(response.body))
        except (ValueError, RecursionError):
            return _Attempt("error", status)
        return _Attempt(outcome, status, parsed)

    def _alert(self, tenant_id: UUID, integration_id: UUID) -> None:
        """Fires the hook in the background so it never spends the lookup's budget."""
        if self.on_auth_failure is None:
            return
        task = asyncio.create_task(self.on_auth_failure(tenant_id, integration_id))
        self._alerts.add(task)
        task.add_done_callback(lambda done: self._alert_done(done, integration_id))

    def _alert_done(self, task: asyncio.Task[None], integration_id: UUID) -> None:
        self._alerts.discard(task)
        if not task.cancelled() and (err := task.exception()) is not None:
            logger.warning("lookup_auth_alert_failed", integration_id=str(integration_id), error=type(err).__name__)

    async def drain(self) -> None:
        """Waits for pending auth-failure alerts; called at shutdown."""
        if self._alerts:
            await asyncio.gather(*self._alerts, return_exceptions=True)

    async def _headers(self, tenant_id: UUID, target: LookupTarget) -> dict[str, str]:
        if target.auth_type == "none":
            return {}
        if target.auth_secret is None or (target.auth_type == "header" and not target.header_name):
            raise _Misconfigured(f"{target.auth_type} auth without a secret or header name")
        return auth_headers(target.auth_type, target.header_name, await self._unseal(tenant_id, target.auth_secret))

    async def _signing(self, tenant_id: UUID, target: LookupTarget) -> list[str]:
        return [await self._unseal(tenant_id, sealed) for sealed in target.signing_secrets]

    async def _unseal(self, tenant_id: UUID, sealed: Sealed) -> str:
        key, now = (tenant_id, sealed[0]), self.clock()
        cached = self._secrets.get(key)
        if cached is not None and cached[1] > now:
            return cached[0]
        plaintext = await asyncio.to_thread(unseal, self.kms, tenant_id, sealed)
        now = self.clock()
        for stale in [k for k, (_, expires) in self._secrets.items() if expires <= now]:
            del self._secrets[stale]
        while len(self._secrets) >= SECRET_CACHE_MAX:
            del self._secrets[next(iter(self._secrets))]
        self._secrets[key] = (plaintext, now + SECRET_TTL_S)
        return plaintext


class ReplayingLookup(LookupClient):
    """Asks the tenant once and replays that answer: a dial prepares a dry run for the compliance gate and then
    the persisted call, which must see the same lookup response without asking twice."""

    def __init__(self, inner: LookupClient) -> None:
        hook = inner.on_auth_failure
        super().__init__(inner.http, inner.kms, inner.breakers, clock=inner.clock, on_auth_failure=hook)
        self._inner = inner
        self._answer: LookupResult | None = None

    async def lookup(
        self,
        tenant_id: UUID,
        target: LookupTarget | None,
        request: LookupRequest,
        *,
        budget_ms: int,
        connect_ms: int | None,
        retries: int,
        deadline: float | None = None,
        hang: bool = False,
    ) -> LookupResult:
        if self._answer is None:
            self._answer = await self._inner.lookup(
                tenant_id,
                target,
                request,
                budget_ms=budget_ms,
                connect_ms=connect_ms,
                retries=retries,
                deadline=deadline,
                hang=hang,
            )
        return self._answer
