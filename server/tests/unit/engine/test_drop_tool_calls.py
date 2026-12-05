import json

from call_driver import Driven, clip, drive, until
from compile_fixtures import compile_inputs
from pipecat_strict import PIPECAT_STRICT

from kahiye.compiler import compile_call
from kahiye.contracts import Faults
from kahiye.engine.fakes import FakeScript, FakeTurn
from kahiye.engine.faults import NOT_BUILT

pytestmark = PIPECAT_STRICT


async def two_turns(driven: Driven) -> None:
    await driven.media.send_silence(0.3)
    await driven.media.send_audio(clip("haan_bataiye"))
    await until(driven, lambda: len(driven.script.requests) >= 1)
    await driven.media.send_silence(2.5)
    await driven.media.send_audio(clip("theek_hai"))
    await until(driven, lambda: len(driven.script.requests) >= 2)
    await driven.media.send_silence(1.0)
    await driven.media.disconnect()


async def test_null_faults_install_no_drop_wrapper():
    script = FakeScript(transcripts=["haan bataiye", "theek hai"], replies=[FakeTurn("ji."), FakeTurn("achha.")])
    driven = await drive(compile_call(compile_inputs()), script, two_turns)
    assert all("run_function_calls" not in vars(member) for member in driven.handle.watchdog.switcher.services)
    assert NOT_BUILT == ("engine_exit_after_s", "engine_exit_before_media")


async def test_dropped_call_never_enters_the_context():
    compiled = compile_call(compile_inputs(faults_allowed=True, faults=Faults(drop_tool_calls=["opt_out"])))
    script = FakeScript(
        transcripts=["mujhe call mat karo", "theek hai"],
        replies=[FakeTurn("theek hai.", tool=("opt_out", {})), FakeTurn("ji.")],
    )
    driven = await drive(compiled, script, two_turns)
    [dropped] = [event.payload for event in driven.record.events if event.type == "fault_injected"]
    assert (dropped["field"], dropped["name"], isinstance(dropped["at_ms"], int)) == (
        "drop_tool_calls",
        "opt_out",
        True,
    )
    second = json.dumps(script.requests[1].messages)
    assert "opt_out" not in second and "tool_use" not in second
    assert {message["role"] for message in script.requests[1].messages} <= {"user", "assistant"}
    assert not [event for event in driven.record.events if event.type == "tool_call"]
