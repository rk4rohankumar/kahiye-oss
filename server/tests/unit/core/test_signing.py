import json
from pathlib import Path

import pytest

from kahiye.core.signing import new_secret, sign, verify

VECTORS = json.loads((Path(__file__).parents[4] / "contracts" / "webhooks" / "signature-vectors.json").read_text())
BODY = b'{"id":"evt_0123456789abcdef0123"}'
T = 1791619200


@pytest.mark.parametrize("vector", VECTORS, ids=[v["name"] for v in VECTORS])
def test_signature_matches_the_golden_vectors(vector):
    body = vector["body"].encode()
    assert sign(vector["secrets"], body, vector["t"]) == vector["header"]
    assert all(verify(vector["header"], body, secret, now=vector["t"]) for secret in vector["secrets"])


def test_rotation_signs_with_both_secrets():
    header = sign(["whsec_test_current", "whsec_test_previous"], BODY, T)
    stamp, current, previous = header.split(",")
    assert (stamp, current) == (f"t={T}", sign(["whsec_test_current"], BODY, T).split(",")[1])
    assert previous == sign(["whsec_test_previous"], BODY, T).split(",")[1]
    assert verify(header, BODY, "whsec_test_previous", now=T)
    assert not verify(header, BODY, "whsec_test_other", now=T)


def test_verify_rejects_stale_and_tampered():
    header = sign(["whsec_test_current"], BODY, T)
    assert verify(header, BODY, "whsec_test_current", now=T + 300)
    assert not verify(header, BODY, "whsec_test_current", now=T + 301)
    assert not verify(header, BODY, "whsec_test_current", now=T - 301)
    assert not verify(header, BODY + b" ", "whsec_test_current", now=T)
    assert not verify(header.replace(f"t={T}", f"t={T + 1}"), BODY, "whsec_test_current", now=T)
    assert not verify("v1=abc", BODY, "whsec_test_current", now=T)
    assert not verify(f"t={T},t={T},{header.split(',')[1]}", BODY, "whsec_test_current", now=T)


def test_new_secrets_are_prefixed_and_distinct():
    first, second = new_secret(), new_secret()
    assert first.startswith("whsec_") and len(first) == 49 and first != second


@pytest.mark.parametrize("header", ["t=1700000000,v1=é", "t=²,v1=00", "t=١٢,v1=00"])
def test_verify_rejects_non_ascii_headers_without_raising(header):
    assert verify(header, b"{}", "whsec_test_a", now=1_700_000_000) is False
