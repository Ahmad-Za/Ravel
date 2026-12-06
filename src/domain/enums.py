"""Canonical domain enums for RAVEL (Section 4 of SPEC.md)."""

from enum import Enum


class SyncStatus(str, Enum):
    """Synchronization status for a synchronization group."""

    SYNCHRONIZED = "SYNCHRONIZED"
    ESTIMATED_OFFSET = "ESTIMATED_OFFSET"


class RunStatus(str, Enum):
    """Execution status of a batch processing run."""

    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    COMPLETED_WITH_ERRORS = "COMPLETED_WITH_ERRORS"
    FAILED = "FAILED"


class RecordingProcessingStatus(str, Enum):
    """Processing status of an individual recording within a run."""

    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class CreationMethod(str, Enum):
    """How an EventRecord was created."""

    AUTOMATED = "AUTOMATED"
    MANUAL_REFERENCE = "MANUAL_REFERENCE"


class RelationType(str, Enum):
    """Semantic or temporal relation type between two EventRecords."""

    SAME_INCIDENT = "SAME_INCIDENT"
    CONTEXT_RELATED = "CONTEXT_RELATED"
    TEMP_BEFORE = "TEMP_BEFORE"
    TEMP_OVERLAP = "TEMP_OVERLAP"


class RelationStatus(str, Enum):
    """Three-state evaluation status for an EventRelation."""

    SUPPORTED = "SUPPORTED"
    UNRESOLVED = "UNRESOLVED"
    UNSUPPORTED = "UNSUPPORTED"


class EvidenceType(str, Enum):
    """Category of evidence attached to an EventRelation."""

    VISUAL = "VISUAL"
    TEMPORAL = "TEMPORAL"
    SYNC_STATE = "SYNC_STATE"
    SPATIAL_COVERAGE = "SPATIAL_COVERAGE"
    COMPETING_CANDIDATE = "COMPETING_CANDIDATE"


class EvidenceRole(str, Enum):
    """Role of an evidence item in evaluating an EventRelation."""

    SUPPORTING = "SUPPORTING"
    CONTRADICTING = "CONTRADICTING"
    NEUTRAL = "NEUTRAL"


class ReviewDecisionType(str, Enum):
    """Human review decision outcome."""

    CONFIRMED = "CONFIRMED"
    REJECTED = "REJECTED"
    AMENDED = "AMENDED"


class ChangeSource(str, Enum):
    """Origin of an audit change record."""

    AUTOMATED = "AUTOMATED"
    HUMAN_REVIEW = "HUMAN_REVIEW"


class ChangeType(str, Enum):
    """Kind of state mutation recorded in the append-only audit log."""

    EVENT_CREATED = "EVENT_CREATED"
    EVENT_UPDATED = "EVENT_UPDATED"
    RELATION_CREATED = "RELATION_CREATED"
    RELATION_STATUS_CHANGED = "RELATION_STATUS_CHANGED"
    RELATION_EVIDENCE_UPDATED = "RELATION_EVIDENCE_UPDATED"
    RELATION_REASON_UPDATED = "RELATION_REASON_UPDATED"
    REVIEW_RECORDED = "REVIEW_RECORDED"


class ReviewDisplayState(str, Enum):
    """Derived UI review state for an event or relation."""

    NOT_REVIEWED = "NOT_REVIEWED"
    REVIEWED_STABLE = "REVIEWED_STABLE"
    NEEDS_REREVIEW = "NEEDS_REREVIEW"
