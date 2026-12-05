"""Pure routing decisions: conditions, the field catalogue, rule-set checks and route() (IL2)."""

from kahiye.routing.route import RequestRefused, RoutingImpossible, facts_for, route, route_candidates
from kahiye.routing.types import AgentFacts, ContactHistory, PersonaFacts, RouteInputs, RouteResult, RoutingCatalog

__all__ = [
    "AgentFacts",
    "ContactHistory",
    "PersonaFacts",
    "RequestRefused",
    "RouteInputs",
    "RouteResult",
    "RoutingCatalog",
    "RoutingImpossible",
    "facts_for",
    "route",
    "route_candidates",
]
