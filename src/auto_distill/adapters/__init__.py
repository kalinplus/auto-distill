"""Source adapter package for auto-distill.

Provides the SourceAdapter protocol and concrete input readers that normalize external
exports into the canonical Event stream.
"""

from auto_distill.adapters.base import SourceAdapter
from auto_distill.adapters.jsonl import JSONLAdapter
from auto_distill.adapters.siwx import (
    PersonCandidate,
    SIWXAdapter,
    find_people,
    resolve_account_dir,
)
from auto_distill.adapters.siwx_store import GroupCandidate, find_groups
from auto_distill.adapters.siwx_topic import SIWXTopicAdapter

__all__ = [
    "SourceAdapter",
    "JSONLAdapter",
    "SIWXAdapter",
    "SIWXTopicAdapter",
    "PersonCandidate",
    "GroupCandidate",
    "find_people",
    "find_groups",
    "resolve_account_dir",
]
