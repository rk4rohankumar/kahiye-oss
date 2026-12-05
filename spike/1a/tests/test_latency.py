from spike1a.latency import percentile, report


def test_percentile_nearest_rank():
    assert percentile([], 50) is None
    assert percentile([3.0], 95) == 3.0
    assert percentile([1, 2, 3, 4], 50) == 2
    assert percentile(list(range(1, 101)), 95) == 95


def test_report_ttfa_turns_and_services():
    events = [
        {"t": 100.0, "kind": "answer", "call_uuid": "c1"},
        {"t": 100.1, "kind": "answer", "call_uuid": "c1"},
        {"t": 100.9, "kind": "ws_out", "event": "playAudio", "first": True, "call_uuid": "c1"},
        {"t": 101.0, "kind": "turn_latency", "seconds": 1.5, "call_uuid": "c1"},
        {"t": 102.0, "kind": "turn_latency", "seconds": 2.5, "call_uuid": "c1"},
        {"t": 102.0, "kind": "first_bot_speech", "seconds": 0.7, "call_uuid": "c1"},
        {"t": 103.0, "kind": "service_latency", "processor": "SarvamTTSService#0", "metric": "ttfb", "seconds": 0.3, "call_uuid": "c1"},
        {"t": 104.0, "kind": "answer", "call_uuid": "c2"},
    ]
    r = report(events)
    assert r["calls"] == [
        {"call_uuid": "c1", "ttfa_ms": 900},
        {"call_uuid": "c2", "ttfa_ms": None},
    ]
    assert r["ttfa_ms"] == {"n": 1, "p50": 900, "p95": 900}
    assert r["turn_ms"] == {"n": 2, "p50": 1500.0, "p95": 2500.0}
    assert r["first_bot_speech_ms"]["p50"] == 700.0
    assert r["service_ms"] == {"SarvamTTSService:ttfb": {"n": 1, "p50": 300.0, "p95": 300.0}}


def test_service_latency_is_grouped_by_provider_class_not_instance():
    # Pipecat names instances Class#N with a process-wide counter, so each new call gets a new #N.
    events = [
        {"t": 1.0, "kind": "service_latency", "processor": "SarvamTTSService#0", "metric": "ttfb", "seconds": 0.2, "call_uuid": "c1"},
        {"t": 2.0, "kind": "service_latency", "processor": "SarvamTTSService#1", "metric": "ttfb", "seconds": 0.4, "call_uuid": "c2"},
    ]
    r = report(events)
    assert r["service_ms"] == {"SarvamTTSService:ttfb": {"n": 2, "p50": 200.0, "p95": 400.0}}


def test_pipeline_start_zero_placeholders_are_not_samples():
    # PipelineWorker sends a 0.0 TTFB with no model for every service when the pipeline starts.
    events = [
        {"t": 1.0, "kind": "service_latency", "processor": "SarvamTTSService#0", "model": None, "metric": "ttfb", "seconds": 0.0, "call_uuid": "c1"},
        {"t": 2.0, "kind": "service_latency", "processor": "SarvamTTSService#0", "model": "bulbul:v3", "metric": "ttfb", "seconds": 0.2, "call_uuid": "c1"},
    ]
    r = report(events)
    assert r["service_ms"] == {"SarvamTTSService:ttfb": {"n": 1, "p50": 200.0, "p95": 200.0}}


def test_report_selects_only_given_calls():
    events = [
        {"t": 100.0, "kind": "answer", "call_uuid": "c1"},
        {"t": 100.9, "kind": "ws_out", "event": "playAudio", "call_uuid": "c1"},
        {"t": 101.0, "kind": "turn_latency", "seconds": 1.0, "call_uuid": "c1"},
        {"t": 200.0, "kind": "answer", "call_uuid": "c2"},
        {"t": 200.9, "kind": "ws_out", "event": "playAudio", "call_uuid": "c2"},
        {"t": 201.0, "kind": "turn_latency", "seconds": 2.0, "call_uuid": "c2"},
    ]
    r = report(events, calls={"c1"})
    assert [c["call_uuid"] for c in r["calls"]] == ["c1"]
    assert r["turn_ms"]["n"] == 1


def test_report_excludes_given_calls():
    events = [
        {"t": 100.0, "kind": "answer", "call_uuid": "c1"},
        {"t": 100.9, "kind": "ws_out", "event": "playAudio", "call_uuid": "c1"},
        {"t": 200.0, "kind": "answer", "call_uuid": "c2"},
        {"t": 200.9, "kind": "ws_out", "event": "playAudio", "call_uuid": "c2"},
    ]
    r = report(events, exclude={"c2"})
    assert [c["call_uuid"] for c in r["calls"]] == ["c1"]


def test_report_answered_call_with_no_playaudio_has_none_ttfa_and_is_ignored_in_summary():
    events = [{"t": 100.0, "kind": "answer", "call_uuid": "c1"}]
    r = report(events)
    assert r["calls"] == [{"call_uuid": "c1", "ttfa_ms": None}]
    assert r["ttfa_ms"] == {"n": 0, "p50": None, "p95": None}
