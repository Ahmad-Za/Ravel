"""Read-only retrieval, independent of the association candidate windows."""
from dataclasses import dataclass
from math import isfinite

from src.association.service import align_pair
from src.data import ContextualMemoryRepository
from src.domain.enums import RelationStatus, RelationType
from src.domain.models import EventRecord, EventRelation
from src.services._shared import build_association_context
from src.services.models import PlaybackReference


@dataclass(frozen=True)
class Timeline:
    previous: EventRecord | None
    following: EventRecord | None
    overlapping: tuple[EventRecord, ...]
    unresolved: tuple[EventRecord, ...]


class ContextRetrievalService:
    def __init__(self, repository: ContextualMemoryRepository):
        self._repo = repository

    def timeline(self, event_id: str) -> Timeline:
        """Nearest supported neighbors by nominal gap. Ties use event ID."""
        anchor = self._repo.get_event_record(event_id)
        recording = self._repo.get_recording(anchor.recording_id)
        context = build_association_context(self._repo, recording.project_id)
        before, after, overlaps, unknown = [], [], [], []
        for event in context.events:
            if event.event_id == event_id:
                continue
            pair = align_pair(anchor, event, context)
            margin = pair.u_total
            if not pair.sync_valid or margin is None:
                unknown.append(event)
                continue
            previous_gap = pair.start_a - pair.end_b
            next_gap = pair.start_b - pair.end_a
            if previous_gap > margin:
                before.append((previous_gap, event.event_id, event))
            elif next_gap > margin:
                after.append((next_gap, event.event_id, event))
            elif pair.delta_overlap > margin:
                overlaps.append((pair.start_b - pair.start_a, event.event_id, event))
            else:
                unknown.append(event)
        return Timeline(
            min(before)[2] if before else None,
            min(after)[2] if after else None,
            tuple(row[2] for row in sorted(overlaps)),
            tuple(unknown),
        )

    def same_incident_candidates(self, event_id: str) -> list[EventRelation]:
        """Direct automated hypotheses only. Use relation IDs to inspect evidence."""
        event = self._repo.get_event_record(event_id)
        project = self._repo.get_recording(event.recording_id).project_id
        return [
            r for r in self._repo.list_relations(project, event_id, RelationStatus.SUPPORTED)
            if r.relation_type == RelationType.SAME_INCIDENT
        ]

    def playback_window(self, event_id: str, padding: float = 30.0) -> PlaybackReference:
        """Seek in local file time, never in the synchronized reference clock."""
        if not isfinite(padding) or padding < 0:
            raise ValueError("Padding must be finite and non-negative")
        event = self._repo.get_event_record(event_id)
        rec = self._repo.get_recording(event.recording_id)
        if not 0 <= event.start_time <= event.end_time <= rec.duration_seconds:
            raise ValueError("Event outside the source recording")
        return PlaybackReference(
            rec.recording_id, rec.file_path, max(0.0, event.start_time - padding),
            min(rec.duration_seconds, event.end_time + padding), event.key_frame_number,
        )
