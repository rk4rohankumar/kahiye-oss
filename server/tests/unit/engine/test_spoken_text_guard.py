from typing import get_args

from pipecat.frames.frames import Frame, InterruptionFrame, LLMFullResponseEndFrame, LLMTextFrame
from pipecat.tests.utils import SleepFrame, run_test
from pipecat_strict import PIPECAT_STRICT

from kahiye.contracts import BuiltinToolName
from kahiye.engine.processors import SpokenTextGuard
from kahiye.engine.record import CallRecord

pytestmark = PIPECAT_STRICT
TOOLS = sorted(get_args(BuiltinToolName))


async def guarded(*chunks: str | Frame) -> tuple[str, list[str]]:
    record = CallRecord(started=0)
    guard = SpokenTextGuard(record=record, tool_names=TOOLS, model=lambda: "claude-haiku-4-5")
    frames = [LLMTextFrame(chunk) if isinstance(chunk, str) else chunk for chunk in chunks]
    down, _ = await run_test(guard, frames_to_send=[*frames, LLMFullResponseEndFrame()])
    spoken = "".join(frame.text for frame in down if isinstance(frame, LLMTextFrame))
    events = [event for event in record.events if event.type == "tool_text_suppressed"]
    assert all(event.payload["model"] == "claude-haiku-4-5" for event in events)
    return spoken, [event.payload["text"] for event in events]


async def test_function_calls_tag_is_dropped():
    markup = (
        '<function_calls><invoke name="end_call"><parameter name="reason">done</parameter></invoke></function_calls>'
    )
    assert await guarded("theek hai. ", markup) == ("theek hai. ", [markup])


async def test_tag_split_across_chunks_is_dropped():
    chunks = ["ji ", "<func", "tion_calls><in", 'voke name="opt_out"/></function', "_calls>"]
    assert await guarded(*chunks) == ("ji ", ['<function_calls><invoke name="opt_out"/></function_calls>'])


async def test_tool_name_with_paren_is_dropped():
    assert await guarded("ji. ", "end_", "call()", " dhanyavaad.") == ("ji.  dhanyavaad.", ["end_call()"])
    assert await guarded('opt_out(reason="asked") ', "theek hai.") == (" theek hai.", ['opt_out(reason="asked")'])


async def test_json_with_a_name_key_is_dropped():
    call = '{"name": "escalate", "input": {"reason": "angry"}}'
    assert await guarded("ek minute. ", call[:20], call[20:]) == ("ek minute. ", [call])
    assert await guarded('{"tool": "send_link"}') == ("", ['{"tool": "send_link"}'])


async def test_ordinary_text_with_angle_or_brace_passes():
    assert await guarded("2 < 3 hai. ", "{ok} ", "end_call nahi karenge.") == (
        "2 < 3 hai. {ok} end_call nahi karenge.",
        [],
    )
    assert await guarded("send", "ing ho gaya.") == ("sending ho gaya.", [])


async def test_text_after_a_dropped_tag_is_spoken():
    assert await guarded("<invoke/>", "ji, ", "bataiye.") == ("ji, bataiye.", ["<invoke/>"])


async def test_unclosed_markup_at_the_end_is_dropped():
    assert await guarded("ji. ", "<function_calls><invoke") == ("ji. ", ["<function_calls><invoke"])
    assert await guarded("ji. ", "<function_calls>") == ("ji. ", ["<function_calls>"])
    assert await guarded("ji ", "<", "/", "invoke> ", "theek.") == ("ji  theek.", ["</invoke>"])


async def test_interruption_clears_the_buffer():
    chunks = ["<function_calls>", SleepFrame(0.1), InterruptionFrame(), SleepFrame(0.1), "ji."]
    assert await guarded(*chunks) == ("ji.", [])
