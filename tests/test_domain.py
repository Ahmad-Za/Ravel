"""Unit tests for the RAVEL domain enums and dataclass models."""

from dataclasses import fields
from enum import Enum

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
    ReviewDisplayState,
    RunStatus,
    SyncStatus,
)
from src.domain.models import (
    Camera,
    ChangeRecord,
    EventDetection,
    EventRecord,
    EventRelation,
    ProcessingRun,
    ProcessingRunRecording,
    Project,
    RelationEvidence,
    ReviewDecision,
    SynchronizationGroup,
    VideoRecording,
)


def test_all_enums_are_str_enums_with_canonical_members() -> None:
    expected = {
        SyncStatus: ["SYNCHRONIZED", "ESTIMATED_OFFSET"],
        RunStatus: ["RUNNING", "COMPLETED", "COMPLETED_WITH_ERRORS", "FAILED"],
        RecordingProcessingStatus: ["PENDING", "RUNNING", "COMPLETED", "FAILED"],
        CreationMethod: ["AUTOMATED", "MANUAL_REFERENCE"],
        RelationType: ["SAME_INCIDENT", "CONTEXT_RELATED", "TEMP_BEFORE", "TEMP_OVERLAP"],
        RelationStatus: ["SUPPORTED", "UNRESOLVED", "UNSUPPORTED"],
        EvidenceType: [
            "VISUAL",
            "TEMPORAL",
            "SYNC_STATE",
            "SPATIAL_COVERAGE",
            "COMPETING_CANDIDATE",
        ],
        EvidenceRole: ["SUPPORTING", "CONTRADICTING", "NEUTRAL"],
        ReviewDecisionType: ["CONFIRMED", "REJECTED", "AMENDED"],
        ChangeSource: ["AUTOMATED", "HUMAN_REVIEW"],
        ChangeType: [
            "EVENT_CREATED",
            "EVENT_UPDATED",
            "RELATION_CREATED",
            "RELATION_STATUS_CHANGED",
            "RELATION_EVIDENCE_UPDATED",
            "RELATION_REASON_UPDATED",
            "REVIEW_RECORDED",
        ],
        ReviewDisplayState: ["NOT_REVIEWED", "REVIEWED_STABLE", "NEEDS_REREVIEW"],
    }

    for enum_cls, member_names in expected.items():
        assert issubclass(enum_cls, str)
        assert issubclass(enum_cls, Enum)
        assert [m.name for m in enum_cls] == member_names
        for name in member_names:
            member = enum_cls[name]
            assert member == name
            assert member.value == name


def test_core_project_camera_sync_and_recording_models() -> None:
    project = Project(
        project_id="proj-1",
        name="Campus Test",
        settings='{"fps": 25}',
        created_at="2026-12-07T00:00:00Z",
    )
    assert project.project_id == "proj-1"

    camera = Camera(
        camera_id="cam-1",
        project_id="proj-1",
        camera_name="North Gate",
        location="Entrance A",
        coverage_info="Overlaps with East Corridor",
    )
    assert camera.camera_name == "North Gate"

    sync_group = SynchronizationGroup(
        sync_group_id="sg-1",
        project_id="proj-1",
        group_name="NTP Group",
        time_reference_basis="UTC wall clock",
        sync_source="NTP server",
        sync_status=SyncStatus.SYNCHRONIZED,
    )
    assert sync_group.sync_status == SyncStatus.SYNCHRONIZED

    rec = VideoRecording(
        recording_id="rec-1",
        project_id="proj-1",
        file_path="/videos/cam1.mp4",
        original_filename="cam1.mp4",
        duration_seconds=120.5,
    )
    assert rec.camera_id is None
    assert rec.sync_group_id is None
    assert rec.time_offset_seconds is None
    assert rec.offset_uncertainty_seconds is None
    assert rec.recorded_at is None
    assert rec.time_precision is None
    assert rec.file_hash is None


def test_processing_and_detection_models() -> None:
    run = ProcessingRun(
        processing_run_id="run-1",
        project_id="proj-1",
        run_status=RunStatus.RUNNING,
        started_at="2026-12-07T00:00:00Z",
    )
    assert run.model_name is None
    assert run.model_version is None
    assert run.model_settings is None
    assert run.completed_at is None

    run_rec = ProcessingRunRecording(
        processing_run_recording_id="prr-1",
        processing_run_id="run-1",
        recording_id="rec-1",
        processing_status=RecordingProcessingStatus.PENDING,
        started_at="2026-12-07T00:00:00Z",
    )
    assert run_rec.completed_at is None
    assert run_rec.error_message is None

    det = EventDetection(
        detection_id="det-1",
        processing_run_recording_id="prr-1",
        detected_class="fight",
        start_time=10.0,
        end_time=15.0,
        confidence=0.92,
    )
    assert det.event_id is None


def test_event_record_time_uncertainty_none_vs_zero() -> None:
    unknown_uncertainty = EventRecord(
        event_id="evt-1",
        recording_id="rec-1",
        event_type="fight",
        start_time=10.0,
        end_time=15.0,
        creation_method=CreationMethod.AUTOMATED,
        created_at="2026-12-07T00:00:00Z",
    )
    exact_zero_uncertainty = EventRecord(
        event_id="evt-1",
        recording_id="rec-1",
        event_type="fight",
        start_time=10.0,
        end_time=15.0,
        creation_method=CreationMethod.AUTOMATED,
        created_at="2026-12-07T00:00:00Z",
        time_uncertainty=0.0,
    )

    assert unknown_uncertainty.time_uncertainty is None
    assert exact_zero_uncertainty.time_uncertainty == 0.0
    assert exact_zero_uncertainty.time_uncertainty is not None
    assert unknown_uncertainty != exact_zero_uncertainty
    assert unknown_uncertainty.description is None
    assert unknown_uncertainty.key_frame_number is None


def test_relation_evidence_review_and_change_models() -> None:
    rel = EventRelation(
        relation_id="rel-1",
        source_event_id="evt-1",
        target_event_id="evt-2",
        relation_type=RelationType.SAME_INCIDENT,
        relation_status=RelationStatus.UNRESOLVED,
        evaluation_reason="Missing sync offset uncertainty",
        created_at="2026-12-07T00:00:00Z",
        updated_at="2026-12-07T00:00:00Z",
    )
    assert rel.relation_status == RelationStatus.UNRESOLVED

    ev = RelationEvidence(
        evidence_id="ev-1",
        relation_id="rel-1",
        evidence_type=EvidenceType.SYNC_STATE,
        evidence_role=EvidenceRole.NEUTRAL,
    )
    assert ev.source_recording_id is None
    assert ev.ref_start_time is None
    assert ev.ref_end_time is None
    assert ev.ref_frame_number is None
    assert ev.competing_event_id is None
    assert ev.metric_name is None
    assert ev.metric_value is None
    assert ev.categorical_value is None

    rev = ReviewDecision(
        review_id="rev-1",
        decision=ReviewDecisionType.CONFIRMED,
        reviewed_at="2026-12-07T00:01:00Z",
        relation_id="rel-1",
    )
    assert rev.event_id is None
    assert rev.amended_value is None
    assert rev.reason is None

    chg = ChangeRecord(
        change_id="chg-1",
        change_type=ChangeType.REVIEW_RECORDED,
        source=ChangeSource.HUMAN_REVIEW,
        new_value="CONFIRMED",
        created_at="2026-12-07T00:01:00Z",
        relation_id="rel-1",
        review_id="rev-1",
    )
    assert chg.event_id is None
    assert chg.old_value is None
    assert chg.reason is None


def test_all_12_model_field_counts_match_spec() -> None:
    expected_counts = {
        Project: 4,
        Camera: 5,
        SynchronizationGroup: 6,
        VideoRecording: 12,
        ProcessingRun: 8,
        ProcessingRunRecording: 7,
        EventDetection: 7,
        EventRecord: 10,
        EventRelation: 8,
        RelationEvidence: 12,
        ReviewDecision: 7,
        ChangeRecord: 10,
    }
    for model_cls, count in expected_counts.items():
        assert len(fields(model_cls)) == count
