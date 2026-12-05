import base64
from uuid import UUID

import boto3
import pytest
from botocore.stub import Stubber

from kahiye.core.kms import AwsKms, KmsError, LocalKms, kms_from_settings, secret_context
from kahiye.core.settings import Settings

KEY = bytes(range(32))
TENANT = UUID("01990000-0000-7000-8000-000000000001")
OTHER_TENANT = UUID("01990000-0000-7000-8000-000000000002")
SECRET = UUID("01990000-0000-7000-8000-00000000000a")
OTHER_SECRET = UUID("01990000-0000-7000-8000-00000000000b")
KEY_ARN = "arn:aws:kms:ap-south-1:111122223333:key/11111111-2222-3333-4444-555555555555"


def test_local_kms_round_trip_and_key_id():
    kms = LocalKms(KEY)
    context = secret_context(TENANT, SECRET)
    ciphertext, key_id = kms.encrypt(b"plivo-test-token", context)
    again, _ = kms.encrypt(b"plivo-test-token", context)
    assert key_id == "local"
    assert len(ciphertext) == 12 + len(b"plivo-test-token") + 16
    assert ciphertext != again
    assert kms.decrypt(ciphertext, context) == b"plivo-test-token"
    assert context == {"tenant_id": str(TENANT), "secret_id": str(SECRET)}


def test_local_kms_rejects_other_tenant_or_secret_context():
    kms = LocalKms(KEY)
    ciphertext, _ = kms.encrypt(b"plivo-test-token", secret_context(TENANT, SECRET))
    for context in (secret_context(OTHER_TENANT, SECRET), secret_context(TENANT, OTHER_SECRET)):
        with pytest.raises(KmsError):
            kms.decrypt(ciphertext, context)


def test_local_kms_rejects_tampered_ciphertext():
    kms = LocalKms(KEY)
    context = secret_context(TENANT, SECRET)
    ciphertext, _ = kms.encrypt(b"plivo-test-token", context)
    tampered = ciphertext[:-1] + bytes([ciphertext[-1] ^ 1])
    with pytest.raises(KmsError):
        kms.decrypt(tampered, context)
    with pytest.raises(KmsError):
        LocalKms(bytes(32)).decrypt(ciphertext, context)


def test_aws_kms_sends_key_id_and_encryption_context():
    client = boto3.client("kms", region_name="ap-south-1", aws_access_key_id="test", aws_secret_access_key="test")
    context = secret_context(TENANT, SECRET)
    stub = Stubber(client)
    stub.add_response(
        "encrypt",
        {"CiphertextBlob": b"blob", "KeyId": KEY_ARN},
        {"KeyId": KEY_ARN, "Plaintext": b"plivo-test-token", "EncryptionContext": context},
    )
    stub.add_response(
        "decrypt",
        {"Plaintext": b"plivo-test-token"},
        {"CiphertextBlob": b"blob", "EncryptionContext": context, "KeyId": KEY_ARN},
    )
    stub.add_client_error("decrypt", "InvalidCiphertextException")
    with stub:
        kms = AwsKms(KEY_ARN, client)
        assert kms.encrypt(b"plivo-test-token", context) == (b"blob", KEY_ARN)
        assert kms.decrypt(b"blob", context) == b"plivo-test-token"
        with pytest.raises(KmsError):
            kms.decrypt(b"blob", secret_context(OTHER_TENANT, SECRET))
    stub.assert_no_pending_responses()


def test_kms_from_settings_picks_local_in_dev_and_test_and_aws_elsewhere():
    dev_key = base64.b64encode(KEY).decode()
    for env in ("dev", "test"):
        kms = kms_from_settings(Settings.model_validate({"env": env, "dev_kms_key": dev_key, "kms_key_id": KEY_ARN}))
        assert isinstance(kms, LocalKms)
    deployed = kms_from_settings(Settings.model_validate({"env": "staging", "kms_key_id": KEY_ARN}))
    assert isinstance(deployed, AwsKms) and deployed.key_id == KEY_ARN
    assert isinstance(kms_from_settings(Settings.model_validate({"env": "test", "kms_key_id": KEY_ARN})), AwsKms)
    with pytest.raises(KmsError, match="no KMS configured"):
        kms_from_settings(Settings.model_validate({"env": "prod"}))
