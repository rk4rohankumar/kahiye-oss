import pytest

from kahiye.callsetup import faults_allowed


@pytest.mark.parametrize(
    "env, internal, allowed",
    [
        ("dev", False, True),
        ("test", False, True),
        ("staging", False, False),
        ("prod", False, False),
        ("dev", True, True),
        ("test", True, True),
        ("staging", True, True),
        ("prod", True, True),
    ],
)
def test_faults_allowed_only_in_dev_test_or_internal(env, internal, allowed):
    assert faults_allowed(env, internal) is allowed
