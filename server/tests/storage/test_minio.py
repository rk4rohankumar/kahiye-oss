from datetime import date

import httpx
import pytest

from kahiye.core.ids import new_id
from kahiye.core.settings import Settings
from kahiye.core.storage import Storage, StorageError, recording_key


def test_round_trip_against_minio(minio):
    settings = Settings.model_validate(
        {
            "env": "test",
            "s3_endpoint_url": f"http://{minio['endpoint']}",
            "AWS_ACCESS_KEY_ID": minio["access_key"],
            "AWS_SECRET_ACCESS_KEY": minio["secret_key"],
        }
    )
    storage = Storage(settings)
    bucket = settings.bucket_recordings
    storage.client.create_bucket(Bucket=bucket, CreateBucketConfiguration={"LocationConstraint": settings.aws_region})
    key = recording_key(new_id(), new_id(), date(2026, 9, 27))
    storage.put("recordings", key, b"RIFF", content_type="audio/wav", retention="90d")
    assert storage.get("recordings", key) == b"RIFF"
    assert storage.client.get_object_tagging(Bucket=bucket, Key=key)["TagSet"] == [
        {"Key": "kahiye-retention", "Value": "90d"}
    ]
    storage.delete("recordings", key)
    with pytest.raises(StorageError, match="NoSuchKey"):
        storage.get("recordings", key)


def test_presign_get_is_valid_for_300_seconds(minio):
    settings = Settings.model_validate(
        {
            "env": "test",
            "s3_endpoint_url": f"http://{minio['endpoint']}",
            "AWS_ACCESS_KEY_ID": minio["access_key"],
            "AWS_SECRET_ACCESS_KEY": minio["secret_key"],
        }
    )
    storage = Storage(settings)
    if settings.bucket_recordings not in {b["Name"] for b in storage.client.list_buckets()["Buckets"]}:
        storage.client.create_bucket(
            Bucket=settings.bucket_recordings, CreateBucketConfiguration={"LocationConstraint": settings.aws_region}
        )
    key = recording_key(new_id(), new_id(), date(2026, 10, 22))
    storage.put("recordings", key, b"RIFF", content_type="audio/wav", retention="90d")
    url = storage.presign_get("recordings", key)
    assert "X-Amz-Expires=300" in url
    assert httpx.get(url).content == b"RIFF"
    assert "X-Amz-Expires=60" in storage.presign_get("recordings", key, expires_s=60)
