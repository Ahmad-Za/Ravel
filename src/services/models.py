"""Typed service result DTOs for orchestration and UI workspaces."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from src.domain.enums import ReviewDisplayState
from src.domain.models import (
    Camera,
    EventRecord,
    EventRelation,
    ProcessingRun,
    ProcessingRunRecording,
    RelationEvidence,
    ReviewDecision,
    VideoRecording,
)


@dataclass(frozen=True)
class PlaybackReference:
    """Read-only playback reference supporting the Isolated Media Exception for QMediaPlayer."""

    recording_id: str
    file_path: str
    start_time: float
    end_time: float
    key_frame_number: Optional[int]


@dataclass(frozen=True)
class NewRecordingSpec:
    """Input specification for ingesting and analyzing a new video file in Path A."""

    file_path: str | Path
    camera_id: Optional[str] = None
    sync_group_id: Optional[str] = None
    time_offset_seconds: Optional[float] = None
    offset_uncertainty_seconds: Optional[float] = None
    recorded_at: Optional[str] = None
    time_precision: Optional[str] = None


@dataclass
class BatchProcessingSummary:
    """Result summary produced by BatchProcessingService.run_batch."""

    processing_run: ProcessingRun
    run_recordings: list[ProcessingRunRecording]
    new_events_count: int
    failed_recordings: dict[str, str]
    relations_created: int
    relations_updated: int


@dataclass
class IncrementalUpdateSummary:
    """Result summary produced by IncrementalUpdateService (Path A or Path B)."""

    path: str
    processing_run: Optional[ProcessingRun]
    detector_invocations: int
    new_events_count: int
    failed_recordings: dict[str, str]
    relations_created: int
    relations_updated: int
    affected_event_ids: list[str]


@dataclass
class RelationDetail:
    """UI-ready relation DTO bundling evidence and derived review state."""

    relation: EventRelation
    evidence: list[RelationEvidence]
    review_state: ReviewDisplayState
    latest_review: Optional[ReviewDecision]


@dataclass
class EventDetail:
    """UI-ready event DTO bundling recording, camera, review state, and playback reference."""

    event: EventRecord
    recording: VideoRecording
    camera: Optional[Camera]
    review_state: ReviewDisplayState
    latest_review: Optional[ReviewDecision]
    playback: PlaybackReference
