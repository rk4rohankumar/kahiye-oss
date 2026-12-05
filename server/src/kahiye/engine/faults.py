import asyncio
from collections.abc import Callable, Coroutine
from types import SimpleNamespace
from typing import Any, Final

import structlog

from kahiye.contracts import CompiledCall, Faults
from kahiye.engine.fakes import FakeLLM
from kahiye.engine.record import CallRecord

NOT_BUILT: Final = ("engine_exit_after_s", "engine_exit_before_media")
logger = structlog.get_logger()


class DelayedFirstToken:
    def __init__(self, client: Any, delay_s: float):
        self.client, self.delay_s = client, delay_s
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def __getattr__(self, name: str) -> Any:
        return getattr(self.client, name)

    async def create(self, **kwargs: Any) -> Any:
        await asyncio.sleep(self.delay_s)
        return await self.client.beta.messages.create(**kwargs)


def wrap_primary(faults: Faults | None, llm: Any) -> None:
    if faults is None or faults.llm_ttft_delay_s is None:
        return
    if isinstance(llm, FakeLLM):
        llm.first_token_delay_s = faults.llm_ttft_delay_s
    else:
        llm._client = DelayedFirstToken(llm._client, faults.llm_ttft_delay_s)


def stt_failure(
    faults: Faults | None, stt_switcher: Any, record: CallRecord
) -> Callable[[], Coroutine[Any, Any, None]] | None:
    if faults is None or faults.stt_fail_after_s is None:
        return None
    after_s = faults.stt_fail_after_s

    async def fail() -> None:
        await asyncio.sleep(after_s)
        record.add_event("fault_injected", {"field": "stt_fail_after_s", "at_ms": record.elapsed_ms()})
        await stt_switcher.strategy.active_service.push_error("fault: stt_fail_after_s", force_treat_as_permanent=True)

    return fail


def drop_tool_calls(llm_members: list[Any], names: list[str], record: CallRecord) -> None:
    for member in llm_members:
        run = member.run_function_calls

        async def filtered(calls: list[Any], run: Callable[[list[Any]], Coroutine[Any, Any, None]] = run) -> None:
            kept = []
            for call in calls:
                if call.function_name in names:
                    payload = {"field": "drop_tool_calls", "name": call.function_name, "at_ms": record.elapsed_ms()}
                    record.add_event("fault_injected", payload)
                else:
                    kept.append(call)
            if kept:
                await run(kept)

        member.run_function_calls = filtered


def warn_not_built(faults: Faults | None) -> None:
    if faults is not None and (fields := [name for name in NOT_BUILT if getattr(faults, name)]):
        logger.warning("fault_not_implemented", fields=fields)


def install(
    compiled: CompiledCall, llm_members: list[Any], stt_switcher: Any, record: CallRecord
) -> Callable[[], Coroutine[Any, Any, None]] | None:
    faults = compiled.policies.faults
    if faults is None:
        return None
    wrap_primary(faults, llm_members[0])
    if faults.drop_tool_calls:
        drop_tool_calls(llm_members, list(faults.drop_tool_calls), record)
    warn_not_built(faults)
    return stt_failure(faults, stt_switcher, record)
