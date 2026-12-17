"""Centralized logging configuration for auto-distill.

Positioned at CLI and library entry points so every pipeline module emits structured
stage logs controlled via the LOG_LEVEL environment variable without duplicating handlers.
"""

from __future__ import annotations

import logging
import os
import sys

_HANDLER_ATTR = "_auto_distill_handler"


class _DynamicStderrHandler(logging.StreamHandler):
    """StreamHandler resolving sys.stderr dynamically so test capture never closes it."""

    def emit(self, record: logging.LogRecord) -> None:
        """Bind to the active sys.stderr before emitting a log record."""
        self.stream = sys.stderr
        super().emit(record)


def configure_logging(level: str | None = None) -> None:
    """Configure root logging for auto-distill using LOG_LEVEL or an explicit level.

    Args:
        level: Optional logging level name (e.g., "DEBUG", "INFO", "WARNING"). Defaults to
            the LOG_LEVEL environment variable or "INFO" if unset.

    Side effects:
        Sets the root logger level and attaches a single stderr StreamHandler if not present.
    """
    resolved_name = (level or os.environ.get("LOG_LEVEL") or "INFO").upper()
    resolved_level = getattr(logging, resolved_name, logging.INFO)

    root = logging.getLogger()
    root.setLevel(resolved_level)

    # Avoid adding duplicate handlers when configure_logging is called multiple times in tests.
    for existing in root.handlers:
        if getattr(existing, _HANDLER_ATTR, False):
            existing.setLevel(resolved_level)
            return

    handler = _DynamicStderrHandler()
    handler.setLevel(resolved_level)
    setattr(handler, _HANDLER_ATTR, True)
    formatter = logging.Formatter(
        fmt="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    handler.setFormatter(formatter)
    root.addHandler(handler)
