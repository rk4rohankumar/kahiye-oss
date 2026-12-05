import asyncio
from dataclasses import dataclass
from typing import Any, Protocol

import boto3
import structlog

from kahiye.core.settings import Settings

logger = structlog.get_logger()


@dataclass(frozen=True)
class Email:
    to: str
    subject: str
    text: str


class EmailBackend(Protocol):
    def send(self, email: Email) -> None: ...


class ConsoleEmailBackend:
    def __init__(self, sender: str):
        self.sender = sender

    def send(self, email: Email) -> None:
        print(f"From: {self.sender}\nTo: {email.to}\nSubject: {email.subject}\n\n{email.text}")


class SesEmailBackend:
    def __init__(self, sender: str, client: Any):
        self.sender = sender
        self.client = client

    def send(self, email: Email) -> None:
        self.client.send_email(
            FromEmailAddress=self.sender,
            Destination={"ToAddresses": [email.to]},
            Content={"Simple": {"Subject": {"Data": email.subject}, "Body": {"Text": {"Data": email.text}}}},
        )


def email_backend(settings: Settings) -> EmailBackend:
    if settings.email_backend == "console":
        return ConsoleEmailBackend(settings.email_from)
    return SesEmailBackend(settings.email_from, boto3.client("sesv2", region_name=settings.aws_region))


async def deliver(backend: EmailBackend, email: Email) -> bool:
    try:
        await asyncio.to_thread(backend.send, email)
    except Exception as err:
        logger.warning("email_send_failed", subject=email.subject, error=type(err).__name__)
        return False
    return True
