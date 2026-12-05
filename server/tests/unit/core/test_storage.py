from datetime import date
from uuid import UUID

import pytest
from botocore.exceptions import EndpointConnectionError
from botocore.stub import Stubber

from kahiye.core.settings import Settings
from kahiye.core.storage import (
    SMOKE_ANSWER_KEY,
    Storage,
    StorageError,
    audio_cache_key,
    busy_wav_key,
    export_key,
    fallback_wav_key,
    fallback_xml_key,
    recording_key,
)

TENANT = UUID("01990000-0000-7000-8000-000000000001")
OTHER = UUID("01990000-0000-7000-8000-000000000002")
KEY_ARN = "arn:aws:kms:ap-south-1:111122223333:key/11111111-2222-3333-4444-555555555555"
SSE = {"ServerSideEncryption": "aws:kms", "SSEKMSKeyId": KEY_ARN, "BucketKeyEnabled": True}


def storage(**values: object) -> Storage:
    return Storage(
        Settings.model_validate(
            {
                "env": "test",
                "s3_endpoint_url": "http://127.0.0.1:9000",
                "AWS_ACCESS_KEY_ID": "minioadmin",
                "AWS_SECRET_ACCESS_KEY": "minioadmin",
            }
            | values
        )
    )


def expect_put(store: Storage, bucket: str, key: str, body: bytes, content_type: str, **extra: object) -> Stubber:
    stub = Stubber(store.client)
    params = {"Bucket": bucket, "Key": key, "Body": body, "ContentType": content_type} | extra
    stub.add_response("put_object", {}, params)
    return stub


def test_every_key_starts_with_the_tenant_id():
    keys = {
        recording_key(TENANT, OTHER, date(2026, 9, 7)): f"{TENANT}/2026/09/07/{OTHER}.wav",
        export_key(TENANT, OTHER): f"{TENANT}/exports/{OTHER}.csv",
        audio_cache_key(TENANT, OTHER, "ab12"): f"{TENANT}/personas/{OTHER}/ab12.ulaw",
        fallback_xml_key(TENANT): f"{TENANT}.xml",
        fallback_wav_key(TENANT, "hi-IN"): f"{TENANT}/fallback/hi-IN.wav",
        busy_wav_key(TENANT, "en-IN"): f"{TENANT}/busy/en-IN.wav",
    }
    assert list(keys) == list(keys.values())
    assert all(key.startswith(str(TENANT)) for key in keys)
    assert SMOKE_ANSWER_KEY == "ops/smoke-answer.xml"


def test_put_requests_sse_kms_with_bucket_key_when_a_key_id_is_configured():
    store = storage(s3_sse_kms_key_id=KEY_ARN)
    key = export_key(TENANT, OTHER)
    with expect_put(store, "kahiye-test-exports", key, b"a,b", "text/csv", **SSE) as stub:
        store.put("exports", key, b"a,b", content_type="text/csv")
    stub.assert_no_pending_responses()


def test_fallback_bucket_never_requests_sse_kms():
    store = storage(s3_sse_kms_key_id=KEY_ARN)
    key = fallback_xml_key(TENANT)
    with expect_put(store, "kahiye-test-fallback", key, b"<Response/>", "application/xml") as stub:
        store.put("fallback", key, b"<Response/>", content_type="application/xml")
    stub.assert_no_pending_responses()


def test_no_sse_kms_without_a_key_id():
    store = storage()
    key = audio_cache_key(TENANT, OTHER, "ab12")
    with expect_put(store, "kahiye-test-audio-cache", key, b"\xff", "audio/basic") as stub:
        store.put("audio_cache", key, b"\xff", content_type="audio/basic")
    stub.assert_no_pending_responses()


def test_recordings_need_a_valid_retention_tag():
    store = storage(s3_sse_kms_key_id=KEY_ARN)
    key = recording_key(TENANT, OTHER, date(2026, 9, 27))
    for retention in (None, "45d"):
        with pytest.raises(ValueError, match="retention"):
            store.put("recordings", key, b"RIFF", content_type="audio/wav", retention=retention)
    with pytest.raises(ValueError, match="retention"):
        store.put("exports", export_key(TENANT, OTHER), b"a,b", content_type="text/csv", retention="90d")
    tagged = {"Tagging": "kahiye-retention=90d"} | SSE
    with expect_put(store, "kahiye-test-recordings", key, b"RIFF", "audio/wav", **tagged) as stub:
        store.put("recordings", key, b"RIFF", content_type="audio/wav", retention="90d")
    stub.assert_no_pending_responses()


def test_bucket_names_come_from_settings():
    store = storage()
    assert [store.bucket_name(b) for b in ("recordings", "exports", "audio_cache", "fallback")] == [
        "kahiye-test-recordings",
        "kahiye-test-exports",
        "kahiye-test-audio-cache",
        "kahiye-test-fallback",
    ]
    assert storage(bucket_recordings="rec-override").bucket_name("recordings") == "rec-override"


def test_storage_wraps_client_errors():
    store = storage()
    key = audio_cache_key(TENANT, OTHER, "ab12")
    with Stubber(store.client) as stub:
        stub.add_client_error("put_object", "AccessDenied", "Access Denied")
        stub.add_client_error("get_object", "NoSuchKey", "The specified key does not exist.")
        with pytest.raises(StorageError, match=f"put kahiye-test-audio-cache/{key}: .*AccessDenied"):
            store.put("audio_cache", key, b"\xff", content_type="audio/basic")
        with pytest.raises(StorageError, match=f"get kahiye-test-audio-cache/{key}: .*NoSuchKey"):
            store.get("audio_cache", key)


def test_storage_wraps_connection_failures():
    class Unreachable:
        def put_object(self, **params: object) -> None:
            raise EndpointConnectionError(endpoint_url="http://127.0.0.1:9")

        get_object = put_object

    store = Storage(storage().settings, client=Unreachable())
    for call in (lambda: store.put("exports", "k", b"", content_type="text/csv"), lambda: store.get("exports", "k")):
        with pytest.raises(StorageError, match="Could not connect to the endpoint URL"):
            call()
