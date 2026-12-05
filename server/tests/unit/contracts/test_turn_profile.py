import ast
import json
import re
from importlib.resources import files
from pathlib import Path

import pytest
from pydantic import ValidationError

from kahiye.contracts import CompiledCall, Contract, TurnProfile, config_hash, turn_profile

SNAPSHOT_27A06C4 = Path(__file__).parents[2] / "fixtures" / "compiled" / "pstn_c_call_27a06c4.json"
MIGRATION_0006 = Path(__file__).parents[3] / "migrations" / "versions" / "0006_pstn_v1.py"
ADR_0004 = Path(__file__).parents[4] / "docs" / "adr" / "0004-turn-profile-pstn-v1.md"
SEED_HASHES = {
    "pstn_a": "sha256:b9b5e0cdd20eeb08d7911d3336d9bd0855378169834fcae6262f9b68d35cc19f",
    "pstn_b": "sha256:c573536fa14dcb6a54a34b26339c5306aa9f9dc782ed4bf4f6a8f59402e82944",
    "pstn_c": "sha256:174d1458584e9c8af76a2a0d535088a718ad753863b7bb16c1ace1aa21d0b151",
}

PSTN_A = {
    "name": "pstn_a",
    "version": 1,
    "vad": {"analyzer": "silero", "confidence": 0.7, "start_secs": 0.3, "stop_secs": 0.2, "min_volume": 0.6},
    "stt": {"sarvam_endpointing": "manual"},
    "user_turn_strategies": {
        "start": [
            {"type": "min_words", "from": "barge_in", "use_interim": True},
            {"type": "vad_min_speech", "from": "barge_in"},
        ],
        "stop": [{"type": "smart_turn", "fallback_timeout_s": 1.0}],
    },
    "barge_in": {"enabled": True, "min_speech_s": 0.5, "min_words": 2, "non_interruptible": ["disclosure"]},
    "silence": {"probe_after_s": 8, "max_probes": 2, "idle_timeout_s": 60},
    "max_duration": {"wrap_up_before_end_s": 30},
    "outbound_opener": {"mode": "wait_for_user", "wait_s": 1.5},
}
PSTN_B = {
    "name": "pstn_b",
    "version": 1,
    "vad": {"analyzer": "silero", "confidence": 0.7, "start_secs": 0.4, "stop_secs": 0.2, "min_volume": 0.0},
    "stt": {"sarvam_endpointing": "manual"},
    "user_turn_strategies": {
        "start": [
            {"type": "min_words", "from": "barge_in", "use_interim": True},
            {"type": "vad_min_speech", "from": "barge_in"},
        ],
        "stop": [{"type": "speech_timeout", "seconds": 0.6}],
    },
    "barge_in": {"enabled": True, "min_speech_s": 0.5, "min_words": 2, "non_interruptible": ["disclosure"]},
    "silence": {"probe_after_s": 8, "max_probes": 2, "idle_timeout_s": 60},
    "max_duration": {"wrap_up_before_end_s": 30},
    "outbound_opener": {"mode": "wait_for_user", "wait_s": 1.5},
}
PSTN_C = {
    "name": "pstn_c",
    "version": 1,
    "vad": {"analyzer": "silero", "confidence": 0.7, "start_secs": 0.4, "stop_secs": 0.2, "min_volume": 0.0},
    "stt": {"sarvam_endpointing": "vad", "stream_type": "fast", "silence_duration_ms": 500},
    "user_turn_strategies": {
        "start": [
            {"type": "min_words", "from": "barge_in", "use_interim": True},
            {"type": "vad_min_speech", "from": "barge_in"},
        ],
        "stop": [{"type": "external", "timeout_s": 0.2}],
    },
    "barge_in": {"enabled": True, "min_speech_s": 0.5, "min_words": 2, "non_interruptible": ["disclosure"]},
    "silence": {"probe_after_s": 8, "max_probes": 2, "idle_timeout_s": 60},
    "max_duration": {"wrap_up_before_end_s": 30},
    "outbound_opener": {"mode": "wait_for_user", "wait_s": 1.5},
}


LEVER_FIELDS = {
    "SttTurn.sample_rate",
    "SttTurn.threshold",
    "SttTurn.min_speech_duration_ms",
    "SttTurn.prefix_padding_ms",
    "TtsTurn.min_buffer_size",
    "TtsTurn.text_aggregation",
    "TtsTurn.interrupt_first",
    "MinWordsStart.ignore",
    "BargeIn.clear_during_non_interruptible",
    "TurnProfile.tts",
    "TurnProfile.reply",
}
MIN_WORDS_IGNORING = {"type": "min_words", "from": "barge_in", "use_interim": True, "ignore": "backchannels"}
EAGER = {"type": "eager_external", "timeout_s": 0.2, "speculation_timeout_s": 1.0}


def with_strategies(**strategies: list[dict]) -> dict:
    return PSTN_C | {"user_turn_strategies": PSTN_C["user_turn_strategies"] | strategies}


def with_stt(**fields: object) -> dict:
    return PSTN_C | {"stt": PSTN_C["stt"] | fields}


@pytest.mark.parametrize("seed", [PSTN_A, PSTN_B, PSTN_C], ids=lambda s: s["name"])
def test_seed_profiles_validate_and_reserialise_identically(seed):
    assert TurnProfile.model_validate(seed).model_dump(mode="json", exclude_unset=True) == seed


@pytest.mark.parametrize("seed", [PSTN_A, PSTN_B, PSTN_C], ids=lambda s: s["name"])
def test_profile_files_equal_the_seeds(seed):
    assert json.loads((files("kahiye") / "profiles" / f"{seed['name']}.json").read_text()) == seed


@pytest.mark.parametrize("name", sorted(SEED_HASHES))
def test_seed_profile_hashes_are_pinned(name):
    seed = TurnProfile.model_validate_json((files("kahiye") / "profiles" / f"{name}.json").read_text())
    assert config_hash(seed) == SEED_HASHES[name]


def migration_literal(path: Path, name: str) -> object:
    [value] = [
        node.value
        for node in ast.parse(path.read_text()).body
        if isinstance(node, ast.Assign) and [getattr(target, "id", None) for target in node.targets] == [name]
    ]
    return ast.literal_eval(value)


def test_pstn_v1_file_equals_the_migration_literal():
    pstn_v1 = json.loads((files("kahiye") / "profiles" / "pstn_v1.json").read_text())
    assert pstn_v1 == migration_literal(MIGRATION_0006, "PSTN_V1")
    assert TurnProfile.model_validate(pstn_v1).model_dump(mode="json") == pstn_v1


def test_pstn_v1_hash_is_pinned():
    pstn_v1 = TurnProfile.model_validate_json((files("kahiye") / "profiles" / "pstn_v1.json").read_text())
    [pinned] = re.findall(r"^- \*\*Hash:\*\* `(sha256:[0-9a-f]{64})`$", ADR_0004.read_text(), re.MULTILINE)
    assert (pstn_v1.name, pstn_v1.version, config_hash(pstn_v1)) == ("pstn_v1", 1, pinned)


def test_stored_snapshot_from_27a06c4_still_validates():
    compiled = CompiledCall.model_validate_json(SNAPSHOT_27A06C4.read_text())
    assert compiled.turn_profile.hash == SEED_HASHES["pstn_c"]
    assert compiled.model_dump(mode="json") == json.loads(SNAPSHOT_27A06C4.read_text())


def test_from_key_is_preserved_in_dumps():
    profile = TurnProfile.model_validate(PSTN_C)
    start = profile.model_dump(mode="json")["user_turn_strategies"]["start"]
    assert [entry["from"] for entry in start] == ["barge_in", "barge_in"]
    assert "from_" not in profile.model_dump_json()
    assert TurnProfile.model_validate_json(profile.model_dump_json()) == profile


def test_plain_vad_start_entry_is_refused():
    with pytest.raises(ValidationError, match="does not match any of the expected tags"):
        TurnProfile.model_validate(with_strategies(start=[{"type": "vad"}]))


def test_every_stop_type_is_accepted_and_unknown_is_refused():
    stops = [
        {"type": "speech_timeout", "seconds": 0.6},
        {"type": "external", "timeout_s": 0.2},
        {"type": "smart_turn", "fallback_timeout_s": 1.0},
    ]
    profile = TurnProfile.model_validate(with_strategies(stop=stops))
    assert profile.model_dump(mode="json")["user_turn_strategies"]["stop"] == stops
    with pytest.raises(ValidationError, match="does not match any of the expected tags"):
        TurnProfile.model_validate(with_strategies(stop=[{"type": "silence", "seconds": 1.0}]))
    with pytest.raises(ValidationError, match="at least 1 item"):
        TurnProfile.model_validate(with_strategies(stop=[]))


def test_turn_profile_has_no_defaults():
    with pytest.raises(ValidationError) as err:
        TurnProfile.model_validate({})
    missing = {e["loc"][0] for e in err.value.errors() if e["type"] == "missing"}
    assert missing == set(TurnProfile.model_fields) - {"tts", "reply"}
    defaulted = {
        f"{model.__name__}.{name}"
        for model in vars(turn_profile).values()
        if isinstance(model, type) and issubclass(model, Contract) and model is not Contract
        for name, field in model.model_fields.items()
        if not field.is_required()
    }
    assert defaulted == {"SttTurn.stream_type", "SttTurn.silence_duration_ms"} | LEVER_FIELDS


def test_override_name_suffix_is_accepted_and_other_names_refused():
    assert TurnProfile.model_validate(PSTN_C | {"name": "pstn_c+override"}).name == "pstn_c+override"
    for name in ("Pstn_c", "pstn c", "pstn_c+other"):
        with pytest.raises(ValidationError, match="String should match pattern"):
            TurnProfile.model_validate(PSTN_C | {"name": name})


def test_unknown_key_rejected_at_top_level_and_nested():
    cases = [
        (PSTN_C | {"threshold": 1}, ("threshold",)),
        (PSTN_C | {"vad": PSTN_C["vad"] | {"threshold": 1}}, ("vad", "threshold")),
        (
            with_strategies(stop=[{"type": "external", "timeout_s": 0.2, "extra": 1}]),
            ("user_turn_strategies", "stop", 0, "external", "extra"),
        ),
    ]
    for payload, loc in cases:
        with pytest.raises(ValidationError) as err:
            TurnProfile.model_validate(payload)
        assert [(e["type"], e["loc"]) for e in err.value.errors()] == [("extra_forbidden", loc)]


@pytest.mark.parametrize("seed", [PSTN_A, PSTN_B, PSTN_C], ids=lambda s: s["name"])
def test_unset_lever_fields_keep_the_seed_hashes(seed):
    profile = TurnProfile.model_validate(seed)
    dumped = profile.model_dump(mode="json")
    assert set(dumped) == set(seed)
    assert set(dumped["stt"]) == {"sarvam_endpointing", "stream_type", "silence_duration_ms"}
    assert "clear_during_non_interruptible" not in dumped["barge_in"]
    assert all("ignore" not in entry for entry in dumped["user_turn_strategies"]["start"])
    assert config_hash(profile) == SEED_HASHES[seed["name"]]


@pytest.mark.parametrize(
    "payload",
    [
        with_stt(sample_rate=8000),
        with_stt(sample_rate=16000),
        with_stt(threshold=0.5),
        with_stt(min_speech_duration_ms=200),
        with_stt(prefix_padding_ms=100),
        PSTN_C | {"tts": {"min_buffer_size": 15}},
        PSTN_C | {"tts": {"text_aggregation": "token"}},
        PSTN_C | {"tts": {"interrupt_first": True}},
        PSTN_C | {"reply": {"short_first_sentence": True}},
        with_strategies(start=[MIN_WORDS_IGNORING, {"type": "vad_min_speech", "from": "barge_in"}]),
        with_strategies(stop=[EAGER]),
        PSTN_C | {"barge_in": PSTN_C["barge_in"] | {"clear_during_non_interruptible": False}},
    ],
    ids=[
        "sample_rate_8000",
        "sample_rate_16000",
        "threshold",
        "min_speech_duration_ms",
        "prefix_padding_ms",
        "min_buffer_size",
        "text_aggregation",
        "interrupt_first",
        "short_first_sentence",
        "ignore_backchannels",
        "eager_external",
        "clear_during_non_interruptible",
    ],
)
def test_lever_fields_round_trip_and_change_the_hash(payload):
    profile = TurnProfile.model_validate(payload)
    assert profile.model_dump(mode="json", exclude_unset=True) == payload
    assert TurnProfile.model_validate(profile.model_dump(mode="json", by_alias=True)) == profile
    assert TurnProfile.model_validate_json(profile.model_dump_json()) == profile
    assert config_hash(profile) != SEED_HASHES["pstn_c"]


def test_eager_external_requires_sarvam_vad_endpointing():
    assert TurnProfile.model_validate(with_strategies(stop=[EAGER])).user_turn_strategies.stop[0].type == (
        "eager_external"
    )
    with pytest.raises(ValidationError, match="eager_external needs Sarvam's server endpointing"):
        TurnProfile.model_validate(
            PSTN_B | {"user_turn_strategies": PSTN_B["user_turn_strategies"] | {"stop": [EAGER]}}
        )


@pytest.mark.parametrize(
    "payload, loc",
    [
        (with_stt(sample_rate=11025), ("stt", "sample_rate")),
        (with_stt(threshold=0), ("stt", "threshold")),
        (with_stt(threshold=1.5), ("stt", "threshold")),
        (with_stt(min_speech_duration_ms=0), ("stt", "min_speech_duration_ms")),
        (with_stt(prefix_padding_ms=-1), ("stt", "prefix_padding_ms")),
        (PSTN_C | {"tts": {"min_buffer_size": 0}}, ("tts", "min_buffer_size")),
        (PSTN_C | {"tts": {"text_aggregation": "word"}}, ("tts", "text_aggregation")),
        (
            with_strategies(stop=[EAGER | {"speculation_timeout_s": 0}]),
            ("user_turn_strategies", "stop", 0, "eager_external"),
        ),
        (
            with_strategies(start=[MIN_WORDS_IGNORING | {"ignore": "fillers"}]),
            ("user_turn_strategies", "start", 0, "min_words", "ignore"),
        ),
    ],
    ids=[
        "sample_rate",
        "threshold_zero",
        "threshold_above_one",
        "min_speech_duration_ms",
        "prefix_padding_ms",
        "min_buffer_size",
        "text_aggregation",
        "speculation_timeout_s",
        "ignore",
    ],
)
def test_lever_bounds_refuse_out_of_range(payload, loc):
    with pytest.raises(ValidationError) as err:
        TurnProfile.model_validate(payload)
    [error] = err.value.errors()
    assert (error["loc"][: len(loc)], error["type"] == "extra_forbidden") == (loc, False)


@pytest.mark.parametrize(
    "payload, error",
    [
        (PSTN_C | {"tts": {}}, ("value_error", ("tts",), "Value error, tts must set at least one field")),
        (PSTN_C | {"reply": {}}, ("missing", ("reply", "short_first_sentence"), "Field required")),
    ],
    ids=["tts", "reply"],
)
def test_empty_lever_objects_are_refused(payload, error):
    with pytest.raises(ValidationError) as err:
        TurnProfile.model_validate(payload)
    assert [(e["type"], e["loc"], e["msg"]) for e in err.value.errors()] == [error]
