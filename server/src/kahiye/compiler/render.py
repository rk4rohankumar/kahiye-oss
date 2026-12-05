from collections.abc import Mapping
from typing import Any

from liquid import Environment, StrictUndefined
from liquid.exceptions import LiquidError


class BoundedEnvironment(Environment):
    loop_iteration_limit = 1000
    output_stream_limit = 20_000
    local_namespace_limit = 2_000


STRICT = BoundedEnvironment(undefined=StrictUndefined)
LENIENT = BoundedEnvironment()


class RenderError(ValueError):
    pass


def render(template: str, namespace: Mapping[str, Any], *, strict: bool) -> str:
    try:
        return (STRICT if strict else LENIENT).from_string(template).render(**namespace)
    except LiquidError as err:
        raise RenderError(err.message or str(err)) from err


def template_paths(template: str) -> list[str]:
    try:
        segments = STRICT.from_string(template).global_variable_segments()
    except LiquidError as err:
        raise RenderError(err.message or str(err)) from err
    return sorted({".".join(map(str, path)) for path in segments})


def _lookup(namespace: Mapping[str, Any], path: str) -> bool:
    value: Any = namespace
    for segment in path.split("."):
        if not isinstance(value, Mapping) or segment not in value:
            return False
        value = value[segment]
    return True


def _with_default(namespace: dict[str, Any], path: str, default: Any) -> None:
    *parents, last = path.split(".")
    target = namespace
    for segment in parents:
        child = target.get(segment, {})
        if not isinstance(child, Mapping):
            return
        target[segment] = target = dict(child)
    target[last] = default


def render_lenient(
    template: str, namespace: Mapping[str, Any], *, name: str, defaults: Mapping[str, Any]
) -> tuple[str, list[str]]:
    filled, warnings = dict(namespace), []
    for path in template_paths(template):
        if not _lookup(namespace, path):
            warnings.append(f"template {name}: {path} is undefined; used the default")
            _with_default(filled, path, defaults.get(path, ""))
    return render(template, filled, strict=False), warnings
