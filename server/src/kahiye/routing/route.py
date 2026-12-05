import math
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, tzinfo
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from kahiye.contracts.callsetup import CandidateRoute, Chosen, OverrideTrace, RoutingDecision, RuleTrace
from kahiye.contracts.hashing import canonical_hash
from kahiye.routing.catalogue import ATTRIBUTE_PREFIX, WEEKDAYS
from kahiye.routing.conditions import evaluate
from kahiye.routing.types import AgentFacts, RouteInputs, RouteResult, RoutingCatalog

Source = Literal["request", "lookup_override", "rule", "number_default", "tenant_default"]


class RoutingImpossible(Exception):
    """The tenant default agent cannot take this call (§7.7 says this never happens)."""


class RequestRefused(Exception):
    """An explicit (non-draft) request names an agent or persona that cannot run."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class _Pick:
    rank: int
    source: Source
    agent: AgentFacts
    persona_id: UUID
    rule_id: str | None = None
    variables: dict[str, Any] = field(default_factory=dict)


def _zone(name: str | None) -> tzinfo | None:
    if name is None:
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return None


_DROP = object()


def _fact_value(value: Any) -> Any:
    """JSON-safe copy of a lookup/contact value; non-finite floats and non-JSON values become _DROP."""
    match value:
        case None | bool() | int() | str():
            return value
        case float():
            return value if math.isfinite(value) else _DROP
        case datetime():
            return value.date().isoformat()
        case date():
            return value.isoformat()
        case list() | tuple():
            return [v for v in map(_fact_value, value) if v is not _DROP]
        case dict():
            items = ((k, _fact_value(v)) for k, v in value.items() if isinstance(k, str))
            return {k: v for k, v in items if v is not _DROP}
        case _:
            return _DROP


def _utc(moment: datetime) -> datetime:
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def facts_for(inputs: RouteInputs, catalog: RoutingCatalog) -> dict[str, Any]:
    callee = inputs.callee
    zone = _zone(callee.timezone) or _zone(catalog.tenant_timezone) or UTC
    now = _utc(inputs.now)
    local = now.astimezone(zone)
    facts: dict[str, Any] = {
        "callee.found": callee.source != "none" or callee.ambiguous,
        "callee.source": callee.source,
        "callee.language": callee.language,
        **{ATTRIBUTE_PREFIX + k: v for k, v in _fact_value(callee.attributes).items()},
        "lookup.outcome": inputs.lookup.outcome if inputs.lookup is not None else callee.lookup_outcome,
        "lookup.ambiguous": callee.ambiguous,
        "call.direction": inputs.direction,
        "call.number": inputs.number_e164,
        "call.campaign": inputs.campaign,
        "call.local_hour": local.hour,
        "call.local_time": local.strftime("%H:%M"),
        "call.weekday": WEEKDAYS[local.weekday()],
    }
    if (history := inputs.history) is not None:
        facts["contact.calls_count"] = history.calls_count
        facts["contact.last_outcome"] = history.last_outcome
        if history.last_called_at is not None:
            facts["contact.days_since_last_call"] = max(0, (now - _utc(history.last_called_at)).days)
    return {k: v for k, v in facts.items() if v is not None}


def _preview(facts: dict[str, Any], catalog: RoutingCatalog) -> dict[str, Any]:
    def shown(key: str) -> bool:
        if not key.startswith(ATTRIBUTE_PREFIX):
            return True
        attr = catalog.attrs.get(key.removeprefix(ATTRIBUTE_PREFIX))
        return attr is not None and not attr.pii

    return {k: v for k, v in facts.items() if shown(k)}


def _runnable(agent: AgentFacts | None, direction: str) -> bool:
    return agent is not None and agent.version_id is not None and (direction == "web" or direction in agent.directions)


def _published_persona(catalog: RoutingCatalog, persona_id: UUID | None) -> bool:
    persona = catalog.personas.get(persona_id) if persona_id is not None else None
    return persona is not None and persona.version_id is not None


def _request(inputs: RouteInputs, catalog: RoutingCatalog, warnings: list[str]) -> _Pick | None:
    if inputs.explicit_agent_id is None:
        if inputs.explicit_persona_id is not None:
            warnings.append("persona_without_agent")
        return None
    agent = catalog.agents.get(inputs.explicit_agent_id)
    persona_id = inputs.explicit_persona_id
    if not inputs.explicit_agent_draft:
        if agent is None:
            raise RequestRefused("request_agent_unknown", "The requested agent does not exist.")
        if agent.version_id is None:
            raise RequestRefused("request_agent_not_published", f"Agent {agent.slug} has no published version.")
        if persona_id is not None and not _published_persona(catalog, persona_id):
            raise RequestRefused("request_persona_not_published", "The requested persona has no published version.")
        return _Pick(1, "request", agent, persona_id or agent.default_persona_id)
    # Draft (browser test call): drafts may run; an unknown id falls through with a warning.
    if agent is None:
        warnings.append("request_agent_unknown")
        return None
    if persona_id is not None and persona_id not in catalog.personas:
        warnings.append("request_persona_unknown")
        persona_id = None
    return _Pick(1, "request", agent, persona_id or agent.default_persona_id)


def _override(
    inputs: RouteInputs, catalog: RoutingCatalog, warnings: list[str], outranked: bool
) -> tuple[_Pick | None, OverrideTrace | None]:
    override = inputs.override
    if override is None or (override.agent is None and override.persona is None):
        return None, None
    requested = {k: v for k, v in (("agent", override.agent), ("persona", override.persona)) if v is not None}

    def rejected(reason: str) -> tuple[None, OverrideTrace]:
        if not outranked:
            warnings.append("override_rejected")
        return None, OverrideTrace(requested=requested, applied=False, rejected_reason=reason)

    if outranked:
        return rejected("outranked")
    if override.agent is None:
        return rejected("persona_without_agent")
    agent = next((a for a in catalog.agents.values() if a.slug == override.agent), None)
    if agent is None:
        return rejected("unknown_agent")
    if agent.version_id is None:
        return rejected("agent_not_published")
    if not _runnable(agent, inputs.direction):
        return rejected("direction_not_allowed")
    persona_id = agent.default_persona_id
    if override.persona is not None:
        persona = next((p for p in catalog.personas.values() if p.slug == override.persona), None)
        if persona is not None and persona.version_id is not None:
            persona_id = persona.persona_id
        else:
            warnings.append("override_persona_rejected")
    return _Pick(2, "lookup_override", agent, persona_id), OverrideTrace(requested=requested, applied=True)


def _ranks_3_to_5(
    inputs: RouteInputs, catalog: RoutingCatalog, facts: dict[str, Any], warnings: list[str]
) -> tuple[_Pick, list[RuleTrace]]:
    traces: list[RuleTrace] = []
    for position, rule in enumerate(catalog.rules):
        if not rule.enabled:
            continue
        rule_id = str(rule.id) if rule.id is not None else f"#{position}"
        agent = catalog.agents.get(rule.agent_id)
        if agent is None or agent.version_id is None:
            warnings.append(f"rule_agent_unpublished:{rule_id}")
            continue
        if not _runnable(agent, inputs.direction):
            warnings.append(f"rule_agent_direction_mismatch:{rule_id}")
            continue
        result = evaluate(rule.conditions, facts)
        traces.append(RuleTrace(rule_id=rule_id, matched=result.matched, first_failed_leaf=result.first_failed_leaf))
        if result.matched:
            persona_id = agent.default_persona_id
            if rule.persona_id is not None:
                if _published_persona(catalog, rule.persona_id):
                    persona_id = rule.persona_id
                else:
                    warnings.append(f"rule_persona_unpublished:{rule_id}")
            return _Pick(3, "rule", agent, persona_id, rule_id, dict(rule.variables)), traces
    if inputs.direction == "inbound" and inputs.number_default_agent_id is not None:
        agent = catalog.agents.get(inputs.number_default_agent_id)
        if agent is not None and _runnable(agent, "inbound"):
            return _Pick(4, "number_default", agent, agent.default_persona_id), traces
        warnings.append("number_default_not_runnable")
    agent = catalog.agents.get(catalog.tenant_default_agent_id)
    if agent is None or not _runnable(agent, inputs.direction):
        raise RoutingImpossible(f"tenant default agent cannot take a {inputs.direction} call")
    return _Pick(5, "tenant_default", agent, agent.default_persona_id), traces


def route(inputs: RouteInputs, catalog: RoutingCatalog) -> RouteResult:
    facts = facts_for(inputs, catalog)
    warnings: list[str] = []
    traces: list[RuleTrace] = []
    pick = _request(inputs, catalog, warnings)
    override_pick, override_trace = _override(inputs, catalog, warnings, outranked=pick is not None)
    pick = pick or override_pick
    if pick is None:
        pick, traces = _ranks_3_to_5(inputs, catalog, facts, warnings)

    agent = pick.agent
    language = inputs.callee.language if inputs.callee.language in agent.languages else agent.default_language
    persona_id = pick.persona_id
    persona = catalog.personas.get(persona_id)
    if persona_id != agent.default_persona_id and (persona is None or language not in persona.locales):
        warnings.append("persona_language_fallback")
        persona_id = agent.default_persona_id
        persona = catalog.personas.get(persona_id)

    decision = RoutingDecision(
        ruleset_version=catalog.ruleset_version,
        inputs_digest=canonical_hash(facts),
        inputs_preview=_preview(facts, catalog),
        lookup=inputs.lookup,
        override=override_trace,
        rules=traces,
        chosen=Chosen(
            source=pick.source,
            rank=pick.rank,
            agent_version_id=agent.version_id,
            persona_version_id=persona.version_id if persona is not None else None,
            language=language,
        ),
        warnings=warnings,
    )
    result = RouteResult(
        decision=decision,
        agent_id=agent.agent_id,
        persona_id=persona_id,
        language=language,
        rule_variables=pick.variables,
    )
    candidates = route_candidates(inputs, catalog, result)
    if not candidates:
        return result
    return replace(result, decision=decision.model_copy(update={"candidates": candidates}))


def route_candidates(inputs: RouteInputs, catalog: RoutingCatalog, chosen: RouteResult) -> list[CandidateRoute]:
    callee = inputs.callee
    if not callee.ambiguous:
        return []
    picked = chosen.decision.chosen
    if picked.rank <= 2:
        return [
            CandidateRoute(contact_id=c.contact_id, agent_version_id=picked.agent_version_id, rule_id=None)
            for c in callee.candidates
        ]
    routes: list[CandidateRoute] = []
    for candidate in callee.candidates:
        as_candidate = replace(inputs, callee=callee.model_copy(update=candidate.model_dump()))
        pick, _ = _ranks_3_to_5(as_candidate, catalog, facts_for(as_candidate, catalog), [])
        routes.append(
            CandidateRoute(
                contact_id=candidate.contact_id, agent_version_id=pick.agent.version_id, rule_id=pick.rule_id
            )
        )
    return routes
