"""Domain dataclass models for all 12 tables in Section 5 of SPEC.md."""

from dataclasses import dataclass
from typing import Optional

from src.domain.enums import (
    ChangeSource,
    ChangeType,
    CreationMethod,
    EvidenceRole,
    EvidenceType,
    RecordingProcessingStatus,
    RelationStatus,
    RelationType,
    ReviewDecisionType,
    RunStatus,
    SyncStatus,
)


@dataclass
class Project:
    """Top-level isolated project workspace."""

    project_id: str
    name: str
    settings: str
    created_at: str


@dataclass
class Camera:
    """Physical or logical camera within a project."""

    camera_id: str
    project_id: str
    camera_name: str
    location: str
    coverage_info: str


@dataclass
class SynchronizationGroup:
    """Group of recordings sharing a documented time-reference basis."""

    sync_group_id: str
    project_id: str
    group_name: str
    time_reference_basis: str
    sync_source: str
    sync_status: SyncStatus


@dataclass
class VideoRecording:
    """Pre-recorded video file metadata (source files are strictly read-only)."""

    recording_id: str
    project_id: str
    file_path: str
    original_filename: str
    duration_seconds: float
    camera_id: Optional[str] = None
    sync_group_id: Optional[str] = None
    time_offset_seconds: Optional[float] = None
    offset_uncertainty_seconds: Optional[float] = None
    recorded_at: Optional[str] = None
    time_precision: Optional[str] = None
    file_hash: Optional[str] = None


@dataclass
class ProcessingRun:
    """Batch video analysis execution run."""

    processing_run_id: str
    project_id: str
    run_status: RunStatus
    started_at: str
    model_name: Optional[str] = None
    model_version: Optional[str] = None
    model_settings: Optional[str] = None
    completed_at: Optional[str] = None


@dataclass
class ProcessingRunRecording:
    """Per-recording execution status within a ProcessingRun."""

    processing_run_recording_id: str
    processing_run_id: str
    recording_id: str
    processing_status: RecordingProcessingStatus
    started_at: str
    completed_at: Optional[str] = None
    error_message: Optional[str] = None


@dataclass
class EventDetection:
    """Raw model detection segment produced during video analysis."""

    detection_id: str
    processing_run_recording_id: str
    detected_class: str
    start_time: float
    end_time: float
    confidence: float
    event_id: Optional[str] = None


@dataclass
class EventRecord:
    """Structured event entry stored in Contextual Memory.

    Note on time_uncertainty:
    - 0.0 = known exact bound
    - > 0.0 = known uncertainty margin
    - None = unknown (never coerce None to 0.0)
    """

    event_id: str
    recording_id: str
    event_type: str
    start_time: float
    end_time: float
    creation_method: CreationMethod
    created_at: str
    description: Optional[str] = None
    time_uncertainty: Optional[float] = None
    key_frame_number: Optional[int] = None


@dataclass
class EventRelation:
    """Pairwise relation between two EventRecords."""

    relation_id: str
    source_event_id: str
    target_event_id: str
    relation_type: RelationType
    relation_status: RelationStatus
    evaluation_reason: str
    created_at: str
    updated_at: str


@dataclass
class RelationEvidence:
    """Structured evidence item supporting, contradicting, or qualifying a relation."""

    evidence_id: str
    relation_id: str
    evidence_type: EvidenceType
    evidence_role: EvidenceRole
    source_recording_id: Optional[str] = None
    ref_start_time: Optional[float] = None
    ref_end_time: Optional[float] = None
    ref_frame_number: Optional[int] = None
    competing_event_id: Optional[str] = None
    metric_name: Optional[str] = None
    metric_value: Optional[float] = None
    categorical_value: Optional[str] = None


@dataclass
class ReviewDecision:
    """Append-only human review decision targeting either an event or a relation."""

    review_id: str
    decision: ReviewDecisionType
    reviewed_at: str
    event_id: Optional[str] = None
    relation_id: Optional[str] = None
    amended_value: Optional[str] = None
    reason: Optional[str] = None


@dataclass
class ChangeRecord:
    """Append-only audit trail entry."""

    change_id: str
    change_type: ChangeType
    source: ChangeSource
    new_value: str
    created_at: str
    event_id: Optional[str] = None
    relation_id: Optional[str] = None
    review_id: Optional[str] = None
    old_value: Optional[str] = None
    reason: Optional[str] = None
