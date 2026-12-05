from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from kahiye.contracts.callsetup import CalleeContext, LookupTrace, RoutingDecision
from kahiye.contracts.contacts import ContactAttributeDef
from kahiye.contracts.lookup import LookupRouting
from kahiye.contracts.routing import RoutingRule


@dataclass(frozen=True)
class AgentFacts:
    agent_id: UUID
    slug: str
    version_id: UUID | None
    directions: frozenset[str]
    default_persona_id: UUID
    languages: tuple[str, ...]
    default_language: str


@dataclass(frozen=True)
class PersonaFacts:
    persona_id: UUID
    slug: str
    version_id: UUID | None
    locales: frozenset[str]


@dataclass(frozen=True)
class ContactHistory:
    calls_count: int
    last_called_at: datetime | None
    last_outcome: str | None


@dataclass(frozen=True)
class RoutingCatalog:
    ruleset_version: int
    rules: tuple[RoutingRule, ...]
    agents: Mapping[UUID, AgentFacts]
    personas: Mapping[UUID, PersonaFacts]
    tenant_default_agent_id: UUID
    attrs: Mapping[str, ContactAttributeDef]
    tenant_timezone: str


@dataclass(frozen=True)
class RouteInputs:
    direction: Literal["inbound", "outbound", "web"]
    number_e164: str | None
    number_default_agent_id: UUID | None
    campaign: str | None
    now: datetime
    callee: CalleeContext
    history: ContactHistory | None
    lookup: LookupTrace | None
    override: LookupRouting | None
    explicit_agent_id: UUID | None
    explicit_persona_id: UUID | None
    explicit_agent_draft: bool = False


@dataclass(frozen=True)
class RouteResult:
    decision: RoutingDecision
    agent_id: UUID
    persona_id: UUID
    language: str
    rule_variables: Mapping[str, Any]
