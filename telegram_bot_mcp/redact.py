"""Strip bot tokens out of text that might be logged or returned to a client."""
from __future__ import annotations

import logging
import re

# BotFather tokens look like 123456789:AAH... The second part is long enough that
# this does not eat ordinary words. No word boundary: URLs glue the token to "bot".
_TOKEN_RE = re.compile(r"\d{6,}:[A-Za-z0-9_-]{20,}")


def redact(text: str, secrets: list[str] | tuple[str, ...] = ()) -> str:
    out = text
    for secret in secrets:
        if secret and len(secret) >= 8:
            out = out.replace(secret, "[redacted]")
    return _TOKEN_RE.sub("[redacted]", out)


class RedactFilter(logging.Filter):
    """Remove the bot token from every log record, including exception text."""

    def __init__(self, secrets: list[str]):
        super().__init__()
        self._secrets = secrets

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(str(record.msg), self._secrets)
        if isinstance(record.args, dict):
            record.args = {
                key: redact(value, self._secrets) if isinstance(value, str) else value
                for key, value in record.args.items()
            }
        elif isinstance(record.args, tuple):
            record.args = tuple(
                redact(item, self._secrets) if isinstance(item, str) else item for item in record.args
            )
        if record.exc_info:
            error = record.exc_info[1]
            record.exc_text = redact(f"{type(error).__name__}: {error}" if error else "", self._secrets)
            record.exc_info = None
        return True


def install_redact_filter(secrets: list[str]) -> None:
    redactor = RedactFilter(secrets)
    root = logging.getLogger()
    root.addFilter(redactor)
    for handler in root.handlers:
        handler.addFilter(redactor)
    for name in ("httpx", "httpcore"):
        logger = logging.getLogger(name)
        logger.setLevel(logging.WARNING)
        logger.addFilter(redactor)
