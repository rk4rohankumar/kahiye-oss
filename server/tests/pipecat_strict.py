import pytest

PIPECAT_STRICT = [
    pytest.mark.filterwarnings("error::DeprecationWarning"),
    pytest.mark.filterwarnings("ignore:`AudioContextTTSService` is deprecated:DeprecationWarning"),
    pytest.mark.filterwarnings(r"ignore:Single-argument \(legacy\) action handlers are deprecated:DeprecationWarning"),
]
