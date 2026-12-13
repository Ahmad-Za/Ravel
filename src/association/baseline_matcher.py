"""Baseline binary temporal matcher for Chapter 4 comparison (SPEC Section 8).

This module operates purely in memory and never imports sqlite3 or src.data.
It intentionally omits uncertainty propagation, UNRESOLVED states, competing-candidate
checks, RelationEvidence, and ChangeRecord generation.
"""

from __future__ import annotations

from typing import Mapping, Sequence

from src.association.config import BaselineConfig
from src.association.models import AssociationContext, BaselineLink
from src.domain.models import EventRecord, SynchronizationGroup, VideoRecording


class BaselineMatcher:
    """Binary temporal rule matcher using documented sync offsets only."""

    def __init__(self, config: BaselineConfig | None = None) -> None:
        self._config = config or BaselineConfig()

    @property
    def config(self) -> BaselineConfig:
        return self._config

    def match_context(self, context: AssociationContext) -> list[BaselineLink]:
        """Run baseline binary matching on an AssociationContext."""
        return self.match(
            events=context.events,
            recordings=context.recordings,
            sync_groups=context.sync_groups,
        )

    def match(
        self,
        events: Sequence[EventRecord],
        recordings: Mapping[str, VideoRecording],
        sync_groups: Mapping[str, SynchronizationGroup],
    ) -> list[BaselineLink]:
        """Link same-type event pairs within temporal_window_seconds."""
        sorted_events = sorted(events, key=lambda e: e.event_id)
        links: list[BaselineLink] = []
        n = len(sorted_events)

        for i in range(n):
            e_a = sorted_events[i]
            for j in range(i + 1, n):
                e_b = sorted_events[j]
                if e_a.event_type != e_b.event_type:
                    continue
                if self._config.cross_recording_only and e_a.recording_id == e_b.recording_id:
                    continue

                aligned = self._align_intervals(e_a, e_b, recordings, sync_groups)
                if aligned is None:
                    continue

                start_a, end_a, start_b, end_b = aligned
                delta_overlap = min(end_a, end_b) - max(start_a, start_b)
                gap = max(0.0, -delta_overlap)

                if gap <= self._config.temporal_window_seconds:
                    links.append(
                        BaselineLink(
                            source_event_id=e_a.event_id,
                            target_event_id=e_b.event_id,
                            time_delta_seconds=gap,
                        )
                    )

        return links

    @staticmethod
    def _align_intervals(
        e_a: EventRecord,
        e_b: EventRecord,
        recordings: Mapping[str, VideoRecording],
        sync_groups: Mapping[str, SynchronizationGroup],
    ) -> tuple[float, float, float, float] | None:
        if e_a.recording_id == e_b.recording_id:
            return e_a.start_time, e_a.end_time, e_b.start_time, e_b.end_time

        rec_a = recordings.get(e_a.recording_id)
        rec_b = recordings.get(e_b.recording_id)
        if (
            rec_a is None
            or rec_b is None
            or rec_a.sync_group_id is None
            or rec_a.sync_group_id != rec_b.sync_group_id
            or rec_a.sync_group_id not in sync_groups
            or rec_a.time_offset_seconds is None
            or rec_b.time_offset_seconds is None
        ):
            return None

        return (
            e_a.start_time + rec_a.time_offset_seconds,
            e_a.end_time + rec_a.time_offset_seconds,
            e_b.start_time + rec_b.time_offset_seconds,
            e_b.end_time + rec_b.time_offset_seconds,
        )
