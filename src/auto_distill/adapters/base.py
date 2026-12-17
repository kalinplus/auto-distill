"""Source adapter protocol definition for auto-distill.

Decouples downstream slicing, querying, and distillation from any specific chat export
format or database schema (e.g., JSONL fixtures now, SIWX SQLite in Phase 2).
"""

from __future__ import annotations

from typing import Protocol

from auto_distill.models import Event


class SourceAdapter(Protocol):
    """Protocol implemented by all chat, direct message, and moments input adapters."""

    def load_events(self) -> list[Event]:
        """Load and return normalized events from the underlying source."""
        ...
