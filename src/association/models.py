"""In-memory data structures for the contextual association engine.

This module operates purely in memory and never imports sqlite3 or src.data.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from src.domain.models import (
    Camera,
    EventRecord,
    EventRelation,
    RelationEvidence,
    SynchronizationGroup,
    VideoRecording,
)


@dataclass
class AssociationContext:
    """In-memory snapshot of a single project's events and recording metadata."""

    project_id: str
    events: list[EventRecord] = field(default_factory=list)
    recordings: dict[str, VideoRecording] = field(default_factory=dict)
    cameras: dict[str, Camera] = field(default_factory=dict)
    sync_groups: dict[str, SynchronizationGroup] = field(default_factory=dict)


@dataclass
class EvaluatedRelation:
    """Pure in-memory evaluation output pairing an EventRelation with its evidence."""

    relation: EventRelation
    evidence: list[RelationEvidence] = field(default_factory=list)


@dataclass(frozen=True)
class BaselineLink:
    """Lightweight binary temporal link produced by BaselineMatcher (no status/evidence)."""

    source_event_id: str
    target_event_id: str
    time_delta_seconds: float
