"""structlog JSON logging with secret redaction."""

from __future__ import annotations

import logging
import re
import sys
from typing import Any

import structlog

_SECRET_PATTERNS = [
    re.compile(r"bot\d+:[A-Za-z0-9_-]{20,}"),  # Telegram bot token inside URLs
    re.compile(r"(api[-_]?key=)[^&\s]+", re.I),  # ?api-key=...
]
_SECRET_KEYS = ("bot_token", "secret", "password", "private", "api_key", "seed")


def redact(text: str) -> str:
    """Replace secrets in a string with a placeholder."""
    text = _SECRET_PATTERNS[0].sub("bot***REDACTED***", text)
    return _SECRET_PATTERNS[1].sub(lambda m: m.group(1) + "***REDACTED***", text)


def _redact_processor(_l: Any, _m: str, event_dict: Any) -> Any:
    for k, v in list(event_dict.items()):
        if any(s in k.lower() for s in _SECRET_KEYS):
            event_dict[k] = "***REDACTED***"
        elif isinstance(v, str):
            event_dict[k] = redact(v)
    return event_dict


def setup_logging(level: str = "INFO") -> None:
    """Configure structlog to emit JSON lines to stderr."""
    logging.basicConfig(stream=sys.stderr, level=level, format="%(message)s")
    for noisy in ("httpx", "httpcore", "websockets"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _redact_processor,
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(ensure_ascii=False),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(level)),
        logger_factory=structlog.PrintLoggerFactory(sys.stderr),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str) -> Any:
    """Return a bound structlog logger."""
    return structlog.get_logger(name)
