from datetime import date
from typing import Any, Literal
from uuid import UUID

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from kahiye.core.settings import Settings

Bucket = Literal["recordings", "exports", "audio_cache", "fallback"]
RETENTION_TAGS = ("30d", "60d", "90d", "180d", "365d", "730d")
SMOKE_ANSWER_KEY = "ops/smoke-answer.xml"


class StorageError(Exception):
    pass


def recording_key(tenant_id: UUID, call_id: UUID, day: date) -> str:
    return f"{tenant_id}/{day:%Y}/{day:%m}/{day:%d}/{call_id}.wav"


def in_tenant_prefix(key: str, tenant_id: UUID) -> bool:
    return key.startswith(f"{tenant_id}/")


def export_key(tenant_id: UUID, job_id: UUID) -> str:
    return f"{tenant_id}/exports/{job_id}.csv"


def audio_cache_key(tenant_id: UUID, persona_version_id: UUID, cache_key: str) -> str:
    return f"{tenant_id}/personas/{persona_version_id}/{cache_key}.ulaw"


def fallback_xml_key(tenant_id: UUID) -> str:
    return f"{tenant_id}.xml"


def fallback_wav_key(tenant_id: UUID, locale: str) -> str:
    return f"{tenant_id}/fallback/{locale}.wav"


def busy_wav_key(tenant_id: UUID, locale: str) -> str:
    return f"{tenant_id}/busy/{locale}.wav"


def s3_client(settings: Settings) -> Any:
    key_id, secret = settings.aws_access_key_id, settings.aws_secret_access_key
    return boto3.client(
        "s3",
        region_name=settings.aws_region,
        endpoint_url=settings.s3_endpoint_url,
        aws_access_key_id=key_id.get_secret_value() if key_id else None,
        aws_secret_access_key=secret.get_secret_value() if secret else None,
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"} if settings.s3_endpoint_url else {}),
    )


class Storage:
    def __init__(self, settings: Settings, client: Any | None = None):
        self.settings = settings
        self.client = client or s3_client(settings)

    def bucket_name(self, bucket: Bucket) -> str:
        return getattr(self.settings, f"bucket_{bucket}")

    def put(self, bucket: Bucket, key: str, body: bytes, *, content_type: str, retention: str | None = None) -> None:
        params: dict[str, Any] = {
            "Bucket": self.bucket_name(bucket),
            "Key": key,
            "Body": body,
            "ContentType": content_type,
        }
        if bucket == "recordings":
            if retention not in RETENTION_TAGS:
                raise ValueError(f"recordings need a retention tag in {RETENTION_TAGS}, got {retention!r}")
            params["Tagging"] = f"kahiye-retention={retention}"
        elif retention is not None:
            raise ValueError("only recordings carry a retention tag")
        if self.settings.s3_sse_kms_key_id and bucket != "fallback":
            params |= {
                "ServerSideEncryption": "aws:kms",
                "SSEKMSKeyId": self.settings.s3_sse_kms_key_id,
                "BucketKeyEnabled": True,
            }
        try:
            self.client.put_object(**params)
        except (BotoCoreError, ClientError) as err:
            raise StorageError(f"put {params['Bucket']}/{key}: {err}") from err

    def get(self, bucket: Bucket, key: str) -> bytes:
        name = self.bucket_name(bucket)
        try:
            return self.client.get_object(Bucket=name, Key=key)["Body"].read()
        except (BotoCoreError, ClientError) as err:
            raise StorageError(f"get {name}/{key}: {err}") from err

    def presign_get(self, bucket: Bucket, key: str, *, expires_s: int = 300) -> str:
        return self.client.generate_presigned_url(
            "get_object", Params={"Bucket": self.bucket_name(bucket), "Key": key}, ExpiresIn=expires_s
        )

    def delete(self, bucket: Bucket, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket_name(bucket), Key=key)
