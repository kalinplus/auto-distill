"""UTF-8 JSONL input adapter for auto-distill.

Positioned at the ingestion boundary for synthetic fixtures and generic normalized
exports, validating each row into Event records and enforcing unique event IDs.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from pydantic import ValidationError

from auto_distill.models import Event

logger = logging.getLogger(__name__)


class JSONLAdapter:
    """Read normalized Event records from a UTF-8 JSON Lines file."""

    def __init__(self, path: Path) -> None:
        """Store the JSONL file path to ingest."""
        self.path = path

    def load_events(self) -> list[Event]:
        """Load and validate all non-empty lines from the JSONL file.

        Returns:
            List of validated Event objects in file order.

        Raises:
            FileNotFoundError: If the configured JSONL path does not exist.
            ValueError: If any line has invalid JSON, fails Event validation, or has a
                duplicate event_id.
        """
        t0 = time.perf_counter()
        if not self.path.exists():
            raise FileNotFoundError(f"Input JSONL file not found: {self.path}")

        events: list[Event] = []
        seen_ids: set[str] = set()

        with self.path.open("r", encoding="utf-8") as handle:
            for line_no, raw_line in enumerate(handle, start=1):
                stripped = raw_line.strip()
                if not stripped:
                    continue
                try:
                    payload = json.loads(stripped)
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        f"Malformed JSON at {self.path}:{line_no}: {exc.msg}"
                    ) from exc

                try:
                    event = Event.model_validate(payload)
                except ValidationError as exc:
                    raise ValueError(
                        f"Invalid Event schema at {self.path}:{line_no}: {exc}"
                    ) from exc

                if event.event_id in seen_ids:
                    raise ValueError(
                        f"Duplicate event_id '{event.event_id}' at {self.path}:{line_no}"
                    )
                seen_ids.add(event.event_id)
                events.append(event)

        elapsed_ms = (time.perf_counter() - t0) * 1000
        logger.info(
            "[EXTRACT] JSONLAdapter loaded %d events from %s in %.1f ms",
            len(events),
            self.path,
            elapsed_ms,
        )
        return events
