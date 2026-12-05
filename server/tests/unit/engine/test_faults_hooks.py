import time
from types import SimpleNamespace
from typing import Any

import anthropic
from call_driver import START
from compile_fixtures import compile_inputs
from pipecat.pipeline.llm_switcher import LLMSwitcher
from pipecat_strict import PIPECAT_STRICT
from structlog.testing import capture_logs

from kahiye.compiler import compile_call
from kahiye.contracts import Faults
from kahiye.core.settings import Settings
from kahiye.engine.fakes import FakeLLM, FakeProviders, FakeScript
from kahiye.engine.faults import DelayedFirstToken, stt_failure, warn_not_built
from kahiye.engine.media import FakeMedia
from kahiye.engine.pipeline import CallHandle, CallHooks, LiveProviders, Providers, build_call
from kahiye.engine.record import CallRecord

pytestmark = PIPECAT_STRICT
SETTINGS = Settings.model_validate(
    {"env": "test", "sarvam_api_key": "sarvam-test-key", "anthropic_api_key": "anthropic-test-key"}
)


async def noop() -> None:
    pass


async def ignore(message: str) -> None:
    pass


async def built(faults: Faults | None, providers: Providers) -> CallHandle:
    compiled = compile_call(compile_inputs(faults_allowed=True, faults=faults))
    assert compiled.policies.faults == faults
    hooks = CallHooks(noop, lambda reason: None, lambda: None, lambda: None, ignore, noop)
    return build_call(compiled, await FakeMedia.create(START), providers, CallRecord(started=0), hooks)


def llm_members(handle: CallHandle) -> list[Any]:
    [switcher] = [p for p in handle.pipeline.processors if isinstance(p, LLMSwitcher)]
    return switcher.services


async def test_null_faults_build_no_wrapper():
    handle = await built(None, LiveProviders(SETTINGS))
    assert [type(member._client) for member in llm_members(handle)] == [anthropic.AsyncAnthropic] * 2
    assert handle.stt_fault is None
    fake = await built(None, FakeProviders(FakeScript()))
    assert [member.first_token_delay_s for member in llm_members(fake)] == [0.0, 0.0]


async def test_llm_ttft_delay_wraps_only_the_primary():
    primary, fallback = llm_members(await built(Faults(llm_ttft_delay_s=5), LiveProviders(SETTINGS)))
    assert isinstance(primary._client, DelayedFirstToken) and primary._client.delay_s == 5
    assert type(primary._client.client) is anthropic.AsyncAnthropic
    assert primary._client.timeout == 6.0 and primary._client.max_retries == 0
    assert type(fallback._client) is anthropic.AsyncAnthropic
    fakes = llm_members(await built(Faults(llm_ttft_delay_s=5), FakeProviders(FakeScript())))
    assert all(isinstance(member, FakeLLM) for member in fakes)
    assert [member.first_token_delay_s for member in fakes] == [5, 0.0]


async def test_delayed_first_token_sleeps_then_calls_the_real_create():
    calls: list[tuple[float, dict[str, Any]]] = []

    async def create(**kwargs: Any) -> str:
        calls.append((time.monotonic(), kwargs))
        return "stream"

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))
    started = time.monotonic()
    assert await DelayedFirstToken(client, 0.2).beta.messages.create(model="claude-haiku-4-5", stream=True) == "stream"
    [(at, kwargs)] = calls
    assert at - started >= 0.2 and kwargs == {"model": "claude-haiku-4-5", "stream": True}


async def test_stt_fail_timer_targets_the_active_member():
    class Member:
        def __init__(self) -> None:
            self.errors: list[tuple[str, bool]] = []

        async def push_error(self, message: str, force_treat_as_permanent: bool = False) -> None:
            self.errors.append((message, force_treat_as_permanent))

    first, second = Member(), Member()
    switcher = SimpleNamespace(services=[first, second], strategy=SimpleNamespace(active_service=second))
    record = CallRecord(started=time.monotonic())
    fail = stt_failure(Faults(stt_fail_after_s=0.2), switcher, record)
    assert fail is not None
    await fail()
    assert (first.errors, second.errors) == ([], [("fault: stt_fail_after_s", True)])
    [event] = record.events
    assert (event.type, event.payload["field"]) == ("fault_injected", "stt_fail_after_s")
    assert event.payload["at_ms"] >= 200
    assert stt_failure(Faults(llm_ttft_delay_s=1), switcher, record) is None


async def test_the_stt_fault_is_built_only_when_set():
    handle = await built(Faults(stt_fail_after_s=3), FakeProviders(FakeScript()))
    assert handle.stt_fault is not None
    assert (await built(Faults(llm_ttft_delay_s=3), FakeProviders(FakeScript()))).stt_fault is None


async def test_unbuilt_fault_fields_log_and_do_nothing():
    with capture_logs() as logs:
        warn_not_built(Faults(drop_tool_calls=["end_call"], engine_exit_after_s=5, stt_fail_after_s=1))
    assert logs == [{"event": "fault_not_implemented", "fields": ["engine_exit_after_s"], "log_level": "warning"}]
    with capture_logs() as logs:
        warn_not_built(Faults(lookup_hang=True))
    assert logs == []
    with capture_logs() as logs:
        warn_not_built(Faults(stt_fail_after_s=1))
    assert logs == []
    with capture_logs() as logs:
        handle = await built(Faults(engine_exit_after_s=5, engine_exit_before_media=True), FakeProviders(FakeScript()))
    assert handle.stt_fault is None
    assert [member.first_token_delay_s for member in llm_members(handle)] == [0.0, 0.0]
    assert [log for log in logs if log["event"] == "fault_not_implemented"] == [
        {
            "event": "fault_not_implemented",
            "fields": ["engine_exit_after_s", "engine_exit_before_media"],
            "log_level": "warning",
        }
    ]
