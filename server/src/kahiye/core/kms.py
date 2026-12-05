import base64
import json
import os
from collections.abc import Mapping
from typing import Any, Protocol
from uuid import UUID

import boto3
from botocore.exceptions import ClientError
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from kahiye.core.settings import LOCAL, Settings


class KmsError(Exception):
    pass


class Kms(Protocol):
    def encrypt(self, plaintext: bytes, context: Mapping[str, str]) -> tuple[bytes, str]: ...

    def decrypt(self, ciphertext: bytes, context: Mapping[str, str]) -> bytes: ...


def _associated_data(context: Mapping[str, str]) -> bytes:
    return json.dumps(dict(context), sort_keys=True, separators=(",", ":")).encode()


class LocalKms:
    def __init__(self, key: bytes):
        self.aead = AESGCM(key)

    def encrypt(self, plaintext: bytes, context: Mapping[str, str]) -> tuple[bytes, str]:
        nonce = os.urandom(12)
        return nonce + self.aead.encrypt(nonce, plaintext, _associated_data(context)), "local"

    def decrypt(self, ciphertext: bytes, context: Mapping[str, str]) -> bytes:
        try:
            return self.aead.decrypt(ciphertext[:12], ciphertext[12:], _associated_data(context))
        except InvalidTag as err:
            raise KmsError("ciphertext does not match the key or the encryption context") from err


class AwsKms:
    def __init__(self, key_id: str, client: Any):
        self.key_id = key_id
        self.client = client

    def encrypt(self, plaintext: bytes, context: Mapping[str, str]) -> tuple[bytes, str]:
        response = self.client.encrypt(KeyId=self.key_id, Plaintext=plaintext, EncryptionContext=dict(context))
        return response["CiphertextBlob"], response["KeyId"]

    def decrypt(self, ciphertext: bytes, context: Mapping[str, str]) -> bytes:
        try:
            response = self.client.decrypt(
                CiphertextBlob=ciphertext, EncryptionContext=dict(context), KeyId=self.key_id
            )
        except ClientError as err:
            raise KmsError(str(err)) from err
        return response["Plaintext"]


def secret_context(tenant_id: UUID, secret_id: UUID) -> dict[str, str]:
    return {"tenant_id": str(tenant_id), "secret_id": str(secret_id)}


def kms_from_settings(settings: Settings) -> Kms:
    if settings.env in LOCAL and settings.dev_kms_key:
        return LocalKms(base64.b64decode(settings.dev_kms_key.get_secret_value()))
    if settings.kms_key_id:
        return AwsKms(settings.kms_key_id, boto3.client("kms", region_name=settings.aws_region))
    raise KmsError("no KMS configured")
