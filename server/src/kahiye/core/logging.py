import logging
import re
from typing import Any

import phonenumbers
import structlog
from loguru import logger as loguru_logger
from structlog.typing import EventDict, WrappedLogger

from kahiye.core.settings import Env

PHONE = re.compile(r"\+\d(?: ?\d){7,14}(?!\d)|(?<![\d-])91\d{10}(?!\d)")
PHONE_KEYS = frozenset(
    {"From", "To", "CallerName", "from_e164", "to_e164", "caller_id_e164", "dial_e164", "fallback_e164"}
)
BRACKETED = re.compile(r"\[.*\]", re.DOTALL)
QUERY_TOKEN = re.compile(r"([?&]token=)[^&\s]*")
PATH_TOKEN = re.compile(
    r"(/plivo/(?:answer/outbound|hangup|stream-status|transfer-xml|media)/|/ws/plivo/[^/\s?]+/)[^/?\s\"]+"
)


def mask_number(value: str) -> str:
    digits = re.sub(r"\D", "", value)
    try:
        country = phonenumbers.parse("+" + digits).country_code
    except phonenumbers.NumberParseException:
        return "XXXXXX" + digits[-4:]
    return f"+{country}XXXXXX{digits[-4:]}"


def _mask(value: Any, key: object = None) -> Any:
    if isinstance(value, str):
        return mask_number(value) if key in PHONE_KEYS else PHONE.sub(lambda m: mask_number(m[0]), value)
    if isinstance(value, dict):
        return {k: _mask(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_mask(v, key) for v in value]
    if isinstance(value, tuple):
        return tuple(_mask(v, key) for v in value)
    return value


def mask_phone_numbers(logger: WrappedLogger, method_name: str, event_dict: EventDict) -> EventDict:
    return _mask(event_dict)


SHARED = [
    structlog.processors.add_log_level,
    structlog.processors.TimeStamper(fmt="iso"),
    structlog.processors.format_exc_info,
    mask_phone_numbers,
]


def json_formatter() -> structlog.stdlib.ProcessorFormatter:
    return structlog.stdlib.ProcessorFormatter(processor=structlog.processors.JSONRenderer(), foreign_pre_chain=SHARED)


def redact_tokens(text: str) -> str:
    return PATH_TOKEN.sub(r"\1[redacted]", QUERY_TOKEN.sub(r"\1[redacted]", text))


class RedactQueryTokens(logging.Filter):
    """Access and websocket lines print the request path: a `token=` query or Plivo path token is a credential."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(redact_tokens(a) if isinstance(a, str) else a for a in record.args)
        return True


LOG_CONFIG: dict[str, Any] = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"json": {"()": json_formatter}},
    "filters": {"query_tokens": {"()": RedactQueryTokens}},
    "handlers": {
        "stdout": {
            "class": "logging.StreamHandler",
            "formatter": "json",
            "stream": "ext://sys.stdout",
            "filters": ["query_tokens"],
        }
    },
    "loggers": {
        name: {"handlers": ["stdout"], "level": "INFO", "propagate": False}
        | ({"filters": ["query_tokens"]} if name == "uvicorn.access" else {})
        for name in ("uvicorn", "uvicorn.access", "procrastinate", "alembic")
    },
}


def _forward_pipecat(message: Any) -> None:
    record = message.record
    log = structlog.get_logger("pipecat")
    getattr(log, record["level"].name.lower(), log.info)(
        BRACKETED.sub("[...]", record["message"]), logger="pipecat", exc_info=record["exception"]
    )


def configure_logging(env: Env) -> None:
    structlog.configure(
        processors=[structlog.contextvars.merge_contextvars, *SHARED, structlog.processors.JSONRenderer()],
        wrapper_class=structlog.make_filtering_bound_logger(logging.DEBUG if env in ("dev", "test") else logging.INFO),
        logger_factory=structlog.PrintLoggerFactory(),
    )
    loguru_logger.remove()
    loguru_logger.add(_forward_pipecat, level="INFO")
