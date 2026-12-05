import json
from dataclasses import replace
from pathlib import Path

from compile_fixtures import compile_inputs

from kahiye.compiler import PlatformTexts, compile_call

FIXTURES = Path(__file__).parents[2] / "fixtures"
STAGED = json.loads((FIXTURES / "compiled" / "pstn_c_call_27a06c4.json").read_text())
PLATFORM_B296FE0 = PlatformTexts.model_validate_json((FIXTURES / "locales" / "platform_b296fe0.json").read_text())
GREETING_B296FE0 = "नमस्ते! मैं आपकी क्या मदद कर सकती हूँ?"


def test_full_compile_reproduces_the_staged_values():
    inputs = compile_inputs(platform=PLATFORM_B296FE0)
    persona = inputs.persona.model_copy(update={"greeting_style": {"hi-IN": GREETING_B296FE0}})
    compiled = compile_call(replace(inputs, persona=persona)).model_dump(mode="json")
    for key in ("call", "versions", "language", "turn_profile", "compliance"):
        assert compiled[key] == STAGED[key], key
    assert compiled["flow"]["role_message"] == STAGED["flow"]["role_message"]
    assert compiled["flow"]["initial_node"] == STAGED["flow"]["initial_node"] == "main"
    main, staged_main = compiled["flow"]["nodes"]["main"], STAGED["flow"]["nodes"]["main"]
    assert main["task_messages"] == staged_main["task_messages"]
    assert (main["pre_identity"], main["context_strategy"]) == (True, "append")
    for key in ("stt", "tts", "tts_fallback"):
        assert compiled["providers"][key] == STAGED["providers"][key], key
    assert compiled["providers"]["llm"]["primary"] == STAGED["providers"]["llm"]["primary"]
    assert compiled["providers"]["llm"]["ttft_watchdog_s"] == STAGED["providers"]["llm"]["ttft_watchdog_s"]
    for key in ("recording", "limits", "faults", "backchannels"):
        assert compiled["policies"].get(key) == STAGED["policies"].get(key), key
    staged_texts, texts = STAGED["fixed_texts"]["hi-IN"], compiled["fixed_texts"]["hi-IN"]
    assert {key: texts[key] for key in staged_texts} == staged_texts
    assert set(texts) > set(staged_texts) and set(compiled["fixed_texts"]) == {"hi-IN"}
