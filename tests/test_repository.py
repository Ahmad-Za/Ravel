"""Comprehensive tests for Phase 1: ContextualMemoryRepository and schema.sql."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from src.data import (
    AppendOnlyViolationError,
    ContextualMemoryRepository,
    IntegrityViolationError,
    NotFoundError,
    ProjectIsolationError,
)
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


@pytest.fixture
def repo() -> ContextualMemoryRepository:
    r = ContextualMemoryRepository(":memory:")
    r.initialize_schema()
    yield r
    r.close()


def _seed_project_graph(
    repo: ContextualMemoryRepository,
    suffix: str = "1",
) -> dict[str, str]:
    """Create a minimal valid project -> camera/sync -> 2 recordings -> 2 events graph."""
    proj_id = f"proj_{suffix}"
    cam_a = f"cam_a_{suffix}"
    cam_b = f"cam_b_{suffix}"
    sg_id = f"sg_{suffix}"
    rec_a = f"rec_a_{suffix}"
    rec_b = f"rec_b_{suffix}"
    run_id = f"run_{suffix}"
    prr_a = f"prr_a_{suffix}"
    prr_b = f"prr_b_{suffix}"
    ev_a = f"ev_a_{suffix}"
    ev_b = f"ev_b_{suffix}"

    repo.create_project(
        Project(
            project_id=proj_id,
            name=f"Project {suffix}",
            settings='{"window": 10.0}',
            created_at="2026-12-07T01:00:00Z",
        )
    )
    repo.create_camera(
        Camera(
            camera_id=cam_a,
            project_id=proj_id,
            camera_name="Gate North",
            location="North Entrance",
            coverage_info='{"zone": "A"}',
        )
    )
    repo.create_camera(
        Camera(
            camera_id=cam_b,
            project_id=proj_id,
            camera_name="Gate South",
            location="South Courtyard",
            coverage_info='{"zone": "B"}',
        )
    )
    repo.create_sync_group(
        SynchronizationGroup(
            sync_group_id=sg_id,
            project_id=proj_id,
            group_name="NTP-Main",
            time_reference_basis="UTC",
            sync_source="NTP",
            sync_status=SyncStatus.SYNCHRONIZED,
        )
    )
    repo.create_recording(
        VideoRecording(
            recording_id=rec_a,
            project_id=proj_id,
            camera_id=cam_a,
            sync_group_id=sg_id,
            time_offset_seconds=0.0,
            offset_uncertainty_seconds=0.0,
            file_path=f"/videos/{rec_a}.mp4",
            original_filename=f"{rec_a}.mp4",
            duration_seconds=120.0,
            recorded_at="2026-12-07T01:05:00Z",
            time_precision="SECOND",
            file_hash=f"hash_{rec_a}",
        )
    )
    repo.create_recording(
        VideoRecording(
            recording_id=rec_b,
            project_id=proj_id,
            camera_id=cam_b,
            sync_group_id=sg_id,
            time_offset_seconds=1.5,
            offset_uncertainty_seconds=0.25,
            file_path=f"/videos/{rec_b}.mp4",
            original_filename=f"{rec_b}.mp4",
            duration_seconds=120.0,
            recorded_at="2026-12-07T01:05:00Z",
            time_precision="SECOND",
            file_hash=f"hash_{rec_b}",
        )
    )
    repo.create_processing_run(
        ProcessingRun(
            processing_run_id=run_id,
            project_id=proj_id,
            model_name="MockEventDetector",
            model_version="0.1",
            model_settings='{"threshold": 0.5}',
            run_status=RunStatus.RUNNING,
            started_at="2026-12-07T01:10:00Z",
        )
    )
    repo.create_run_recording(
        ProcessingRunRecording(
            processing_run_recording_id=prr_a,
            processing_run_id=run_id,
            recording_id=rec_a,
            processing_status=RecordingProcessingStatus.COMPLETED,
            started_at="2026-12-07T01:10:01Z",
            completed_at="2026-12-07T01:10:05Z",
        )
    )
    repo.create_run_recording(
        ProcessingRunRecording(
            processing_run_recording_id=prr_b,
            processing_run_id=run_id,
            recording_id=rec_b,
            processing_status=RecordingProcessingStatus.COMPLETED,
            started_at="2026-12-07T01:10:06Z",
            completed_at="2026-12-07T01:10:10Z",
        )
    )
    repo.create_event_record(
        EventRecord(
            event_id=ev_a,
            recording_id=rec_a,
            event_type="FIGHT",
            description="Altercation near gate",
            start_time=10.0,
            end_time=20.0,
            time_uncertainty=0.5,
            key_frame_number=300,
            creation_method=CreationMethod.AUTOMATED,
            created_at="2026-12-07T01:10:05Z",
        )
    )
    repo.create_event_record(
        EventRecord(
            event_id=ev_b,
            recording_id=rec_b,
            event_type="FIGHT",
            description="Courtyard scuffle",
            start_time=11.0,
            end_time=21.0,
            time_uncertainty=0.0,
            key_frame_number=330,
            creation_method=CreationMethod.MANUAL_REFERENCE,
            created_at="2026-12-07T01:10:10Z",
        )
    )
    return {
        "project_id": proj_id,
        "cam_a": cam_a,
        "cam_b": cam_b,
        "sync_group_id": sg_id,
        "rec_a": rec_a,
        "rec_b": rec_b,
        "run_id": run_id,
        "prr_a": prr_a,
        "prr_b": prr_b,
        "ev_a": ev_a,
        "ev_b": ev_b,
    }


# ----------------------------------------------------------------------
# 1. Schema Initialization & Pragmas
# ----------------------------------------------------------------------


def test_schema_initialization_memory_and_file(tmp_path: Path) -> None:
    with ContextualMemoryRepository(":memory:") as mem_repo:
        mem_repo.initialize_schema()
        fk = mem_repo.connection.execute("PRAGMA foreign_keys;").fetchone()[0]
        assert fk == 1
        tables = [
            row[1]
            for row in mem_repo.connection.execute("PRAGMA table_list;").fetchall()
            if row[0] == "main" and not row[1].startswith("sqlite_")
        ]
        assert len(tables) == 12

    db_file = tmp_path / "ravel_test.db"
    with ContextualMemoryRepository(db_file) as file_repo:
        file_repo.initialize_schema()
        fk = file_repo.connection.execute("PRAGMA foreign_keys;").fetchone()[0]
        jm = file_repo.connection.execute("PRAGMA journal_mode;").fetchone()[0]
        assert fk == 1
        assert jm.lower() == "wal"


# ----------------------------------------------------------------------
# 2. Full Round-Trip CRUD Mapping Across All 12 Tables & 11 Enums
# ----------------------------------------------------------------------


def test_full_crud_round_trip(repo: ContextualMemoryRepository) -> None:
    ids = _seed_project_graph(repo)

    # Project update & list
    updated_proj = repo.update_project_settings(ids["project_id"], '{"window": 15.0}')
    assert updated_proj.settings == '{"window": 15.0}'
    assert len(repo.list_projects()) == 1

    # Camera update & list
    cam = repo.get_camera(ids["cam_a"])
    cam.location = "Updated North Entrance"
    repo.update_camera(cam)
    assert repo.get_camera(ids["cam_a"]).location == "Updated North Entrance"
    assert len(repo.list_cameras(ids["project_id"])) == 2

    # SyncGroup update & list
    sg = repo.get_sync_group(ids["sync_group_id"])
    sg.sync_status = SyncStatus.ESTIMATED_OFFSET
    repo.update_sync_group(sg)
    assert repo.get_sync_group(ids["sync_group_id"]).sync_status == SyncStatus.ESTIMATED_OFFSET
    assert len(repo.list_sync_groups(ids["project_id"])) == 1

    # Recording hash lookup & Path B metadata update
    by_hash = repo.get_recording_by_hash(ids["project_id"], f"hash_{ids['rec_a']}")
    assert by_hash is not None
    assert by_hash.recording_id == ids["rec_a"]
    assert repo.get_recording_by_hash(ids["project_id"], "missing") is None

    updated_rec = repo.update_recording_metadata(
        ids["rec_a"],
        time_offset_seconds=2.25,
        offset_uncertainty_seconds=None,
    )
    assert updated_rec.time_offset_seconds == 2.25
    assert updated_rec.offset_uncertainty_seconds is None
    assert len(repo.list_recordings(ids["project_id"], camera_id=ids["cam_a"])) == 1
    assert len(repo.list_recordings(ids["project_id"], sync_group_id=ids["sync_group_id"])) == 2

    # ProcessingRun & RunRecording updates
    run = repo.update_processing_run_status(
        ids["run_id"], RunStatus.COMPLETED_WITH_ERRORS, completed_at="2026-12-07T01:12:00Z"
    )
    assert run.run_status == RunStatus.COMPLETED_WITH_ERRORS
    assert run.completed_at == "2026-12-07T01:12:00Z"
    assert len(repo.list_processing_runs(ids["project_id"])) == 1

    prr = repo.update_run_recording_status(
        ids["prr_b"],
        RecordingProcessingStatus.FAILED,
        completed_at="2026-12-07T01:11:00Z",
        error_message="Decode warning",
    )
    assert prr.processing_status == RecordingProcessingStatus.FAILED
    assert prr.error_message == "Decode warning"
    assert len(repo.list_run_recordings(ids["run_id"])) == 2

    # EventDetections
    det1 = EventDetection(
        detection_id="det_1",
        processing_run_recording_id=ids["prr_a"],
        detected_class="FIGHT",
        start_time=10.0,
        end_time=15.0,
        confidence=0.92,
    )
    det2 = EventDetection(
        detection_id="det_2",
        processing_run_recording_id=ids["prr_a"],
        detected_class="FIGHT",
        start_time=15.0,
        end_time=20.0,
        confidence=0.88,
    )
    repo.create_event_detection(det1)
    repo.bulk_create_event_detections([det2])
    repo.link_detection_to_event("det_1", ids["ev_a"])
    repo.link_detection_to_event("det_2", ids["ev_a"])
    assert len(repo.list_detections_by_run_recording(ids["prr_a"])) == 2
    assert len(repo.list_detections_by_event(ids["ev_a"])) == 2

    # EventRecord update & list
    ev_a = repo.get_event_record(ids["ev_a"])
    ev_a.description = "Updated description"
    repo.update_event_record(
        ev_a,
        source=ChangeSource.AUTOMATED,
        reason="Refined boundary",
        updated_at="2026-12-07T01:15:00Z",
    )
    assert repo.get_event_record(ids["ev_a"]).description == "Updated description"
    assert len(repo.list_event_records(project_id=ids["project_id"])) == 2
    assert len(repo.list_event_records(recording_id=ids["rec_a"])) == 1

    # Relation + Evidence + Connected Events
    rel = EventRelation(
        relation_id="rel_1",
        source_event_id=ids["ev_a"],
        target_event_id=ids["ev_b"],
        relation_type=RelationType.SAME_INCIDENT,
        relation_status=RelationStatus.SUPPORTED,
        evaluation_reason="Overlapping intervals under NTP sync",
        created_at="2026-12-07T01:20:00Z",
        updated_at="2026-12-07T01:20:00Z",
    )
    evid = RelationEvidence(
        evidence_id="evid_1",
        relation_id="rel_1",
        evidence_type=EvidenceType.TEMPORAL,
        evidence_role=EvidenceRole.SUPPORTING,
        source_recording_id=ids["rec_a"],
        ref_start_time=10.0,
        ref_end_time=20.0,
        ref_frame_number=300,
        metric_name="iou",
        metric_value=0.82,
        categorical_value="HIGH",
    )
    repo.create_relation_with_evidence(rel, [evid])
    assert repo.get_relation("rel_1").relation_status == RelationStatus.SUPPORTED
    assert len(repo.get_relation_evidence("rel_1")) == 1
    assert len(repo.list_relations(ids["project_id"], status=RelationStatus.SUPPORTED)) == 1
    connected = repo.get_connected_events(ids["ev_a"])
    assert [e.event_id for e in connected] == [ids["ev_b"]]

    # Review & Audit Trail
    rev = ReviewDecision(
        review_id="rev_1",
        relation_id="rel_1",
        decision=ReviewDecisionType.CONFIRMED,
        reason="Confirmed visually",
        reviewed_at="2026-12-07T01:25:00Z",
    )
    repo.record_review(rev)
    assert len(repo.list_reviews(project_id=ids["project_id"])) == 1
    assert len(repo.list_change_records(relation_id="rel_1")) == 2


# ----------------------------------------------------------------------
# 3. Null vs 0.0 Preservation
# ----------------------------------------------------------------------


def test_null_vs_zero_uncertainty_and_offset_preserved(
    repo: ContextualMemoryRepository,
) -> None:
    ids = _seed_project_graph(repo)

    rec_zero = VideoRecording(
        recording_id="rec_zero",
        project_id=ids["project_id"],
        time_offset_seconds=0.0,
        offset_uncertainty_seconds=0.0,
        file_path="/videos/zero.mp4",
        original_filename="zero.mp4",
        duration_seconds=60.0,
    )
    rec_null = VideoRecording(
        recording_id="rec_null",
        project_id=ids["project_id"],
        time_offset_seconds=None,
        offset_uncertainty_seconds=None,
        file_path="/videos/null.mp4",
        original_filename="null.mp4",
        duration_seconds=60.0,
    )
    repo.create_recording(rec_zero)
    repo.create_recording(rec_null)

    loaded_zero = repo.get_recording("rec_zero")
    loaded_null = repo.get_recording("rec_null")
    assert loaded_zero.time_offset_seconds == 0.0
    assert loaded_zero.time_offset_seconds is not None
    assert loaded_zero.offset_uncertainty_seconds == 0.0
    assert loaded_zero.offset_uncertainty_seconds is not None
    assert loaded_null.time_offset_seconds is None
    assert loaded_null.offset_uncertainty_seconds is None

    ev_zero = EventRecord(
        event_id="ev_zero",
        recording_id="rec_zero",
        event_type="FIGHT",
        start_time=1.0,
        end_time=2.0,
        time_uncertainty=0.0,
        creation_method=CreationMethod.AUTOMATED,
        created_at="2026-12-07T02:00:00Z",
    )
    ev_null = EventRecord(
        event_id="ev_null",
        recording_id="rec_null",
        event_type="FIGHT",
        start_time=1.0,
        end_time=2.0,
        time_uncertainty=None,
        creation_method=CreationMethod.AUTOMATED,
        created_at="2026-12-07T02:00:00Z",
    )
    repo.create_event_record(ev_zero)
    repo.create_event_record(ev_null)

    assert repo.get_event_record("ev_zero").time_uncertainty == 0.0
    assert repo.get_event_record("ev_zero").time_uncertainty is not None
    assert repo.get_event_record("ev_null").time_uncertainty is None


# ----------------------------------------------------------------------
# 4. Delete Policies (RESTRICT & SET NULL)
# ----------------------------------------------------------------------


def test_delete_policies(repo: ContextualMemoryRepository) -> None:
    ids = _seed_project_graph(repo)

    # Referenced camera & sync_group cannot be deleted
    with pytest.raises(IntegrityViolationError):
        repo.delete_camera(ids["cam_a"])
    with pytest.raises(IntegrityViolationError):
        repo.delete_sync_group(ids["sync_group_id"])

    # Unreference camera & sync_group, then delete succeeds
    repo.update_recording_metadata(ids["rec_a"], camera_id=None, sync_group_id=None)
    repo.update_recording_metadata(ids["rec_b"], sync_group_id=None)
    repo.delete_camera(ids["cam_a"])
    repo.delete_sync_group(ids["sync_group_id"])
    with pytest.raises(NotFoundError):
        repo.get_camera(ids["cam_a"])

    # Deleting an audited event_record fails due to change_record ON DELETE RESTRICT
    with pytest.raises(IntegrityViolationError):
        repo.delete_event_record(ids["ev_a"])

    # Deleting an un-audited event_record sets event_detection.event_id to NULL
    repo.connection.execute(
        """
        INSERT INTO event_record (
            event_id, recording_id, event_type, start_time, end_time,
            creation_method, created_at
        )
        VALUES (?, ?, 'FIGHT', 1.0, 2.0, 'AUTOMATED', '2026-12-07T02:00:00Z')
        """,
        ("ev_unaudited", ids["rec_a"]),
    )
    repo.create_event_detection(
        EventDetection(
            detection_id="det_set_null",
            processing_run_recording_id=ids["prr_a"],
            event_id="ev_unaudited",
            detected_class="FIGHT",
            start_time=1.0,
            end_time=2.0,
            confidence=0.75,
        )
    )
    repo.delete_event_record("ev_unaudited")
    row = repo.connection.execute(
        "SELECT event_id FROM event_detection WHERE detection_id = 'det_set_null'"
    ).fetchone()
    assert row is not None
    assert row["event_id"] is None


# ----------------------------------------------------------------------
# 5. Append-Only Enforcement
# ----------------------------------------------------------------------


def test_append_only_triggers_forbid_update_and_delete(
    repo: ContextualMemoryRepository,
) -> None:
    ids = _seed_project_graph(repo)
    repo.record_review(
        ReviewDecision(
            review_id="rev_ao",
            event_id=ids["ev_a"],
            decision=ReviewDecisionType.CONFIRMED,
            reviewed_at="2026-12-07T02:00:00Z",
        )
    )

    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        repo.connection.execute(
            "UPDATE review_decision SET reason = 'tampered' WHERE review_id = 'rev_ao'"
        )
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        repo.connection.execute(
            "DELETE FROM review_decision WHERE review_id = 'rev_ao'"
        )
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        repo.connection.execute(
            "UPDATE change_record SET reason = 'tampered' WHERE event_id = ?",
            (ids["ev_a"],),
        )
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        repo.connection.execute(
            "DELETE FROM change_record WHERE event_id = ?",
            (ids["ev_a"],),
        )

    # Also verify _execute translates to AppendOnlyViolationError
    with pytest.raises(AppendOnlyViolationError):
        repo._execute(
            "UPDATE review_decision SET reason = 'tampered' WHERE review_id = 'rev_ao'"
        )


# ----------------------------------------------------------------------
# 6. Target Exclusivity on review_decision and change_record
# ----------------------------------------------------------------------


def test_target_exclusivity(repo: ContextualMemoryRepository) -> None:
    ids = _seed_project_graph(repo)
    repo.create_relation_with_evidence(
        EventRelation(
            relation_id="rel_ex",
            source_event_id=ids["ev_a"],
            target_event_id=ids["ev_b"],
            relation_type=RelationType.TEMP_OVERLAP,
            relation_status=RelationStatus.UNRESOLVED,
            evaluation_reason="Needs review",
            created_at="2026-12-07T02:00:00Z",
            updated_at="2026-12-07T02:00:00Z",
        ),
        [],
    )

    # Both None
    with pytest.raises(IntegrityViolationError):
        repo.record_review(
            ReviewDecision(
                review_id="rev_none",
                event_id=None,
                relation_id=None,
                decision=ReviewDecisionType.CONFIRMED,
                reviewed_at="2026-12-07T02:01:00Z",
            )
        )

    # Both set
    with pytest.raises(IntegrityViolationError):
        repo.record_review(
            ReviewDecision(
                review_id="rev_both",
                event_id=ids["ev_a"],
                relation_id="rel_ex",
                decision=ReviewDecisionType.CONFIRMED,
                reviewed_at="2026-12-07T02:01:00Z",
            )
        )

    # Direct SQL on change_record with both None or both set
    with pytest.raises(IntegrityViolationError):
        repo._execute(
            """
            INSERT INTO change_record (
                change_id, event_id, relation_id, change_type, source, new_value, created_at
            )
            VALUES ('ch_none', NULL, NULL, 'EVENT_CREATED', 'AUTOMATED', 'x', '2026-12-07T02:01:00Z')
            """
        )
    with pytest.raises(IntegrityViolationError):
        repo._execute(
            """
            INSERT INTO change_record (
                change_id, event_id, relation_id, change_type, source, new_value, created_at
            )
            VALUES ('ch_both', ?, 'rel_ex', 'EVENT_CREATED', 'AUTOMATED', 'x', '2026-12-07T02:01:00Z')
            """,
            (ids["ev_a"],),
        )


# ----------------------------------------------------------------------
# 7. Atomic Review Commit & Amended Value Rules
# ----------------------------------------------------------------------


def test_atomic_review_commit_and_amended_validation(
    repo: ContextualMemoryRepository,
) -> None:
    ids = _seed_project_graph(repo)
    repo.create_relation_with_evidence(
        EventRelation(
            relation_id="rel_rev",
            source_event_id=ids["ev_a"],
            target_event_id=ids["ev_b"],
            relation_type=RelationType.SAME_INCIDENT,
            relation_status=RelationStatus.UNRESOLVED,
            evaluation_reason="Borderline overlap",
            created_at="2026-12-07T02:00:00Z",
            updated_at="2026-12-07T02:00:00Z",
        ),
        [],
    )

    # Invalid: non-None amended_value on CONFIRMED/REJECTED
    with pytest.raises(IntegrityViolationError):
        repo.record_review(
            ReviewDecision(
                review_id="rev_bad_1",
                relation_id="rel_rev",
                decision=ReviewDecisionType.CONFIRMED,
                amended_value="SUPPORTED",
                reviewed_at="2026-12-07T02:05:00Z",
            )
        )

    # Invalid: None or blank amended_value on AMENDED
    with pytest.raises(IntegrityViolationError):
        repo.record_review(
            ReviewDecision(
                review_id="rev_bad_2",
                relation_id="rel_rev",
                decision=ReviewDecisionType.AMENDED,
                amended_value="   ",
                reviewed_at="2026-12-07T02:05:00Z",
            )
        )

    # Invalid: amended_value identical to current relation_status
    with pytest.raises(IntegrityViolationError):
        repo.record_review(
            ReviewDecision(
                review_id="rev_bad_3",
                relation_id="rel_rev",
                decision=ReviewDecisionType.AMENDED,
                amended_value="UNRESOLVED",
                reviewed_at="2026-12-07T02:05:00Z",
            )
        )

    assert repo.list_reviews(relation_id="rel_rev") == []
    assert len(repo.list_change_records(relation_id="rel_rev")) == 1  # only RELATION_CREATED

    # Valid AMENDED review
    repo.record_review(
        ReviewDecision(
            review_id="rev_ok",
            relation_id="rel_rev",
            decision=ReviewDecisionType.AMENDED,
            amended_value="SUPPORTED",
            reason="Human verified",
            reviewed_at="2026-12-07T02:10:00Z",
        )
    )
    reviews = repo.list_reviews(relation_id="rel_rev")
    changes = repo.list_change_records(relation_id="rel_rev")
    assert len(reviews) == 1
    assert len(changes) == 2
    assert changes[1].change_type == ChangeType.REVIEW_RECORDED
    assert changes[1].source == ChangeSource.HUMAN_REVIEW
    assert changes[1].review_id == "rev_ok"
    assert changes[1].old_value == "UNRESOLVED"
    assert changes[1].new_value == "SUPPORTED"


# ----------------------------------------------------------------------
# 8. Relation Integrity, Canonicalization, and Selective Audit Logging
# ----------------------------------------------------------------------


def test_relation_integrity_and_in_place_audit(
    repo: ContextualMemoryRepository,
) -> None:
    ids = _seed_project_graph(repo)

    # Self-loop rejected
    with pytest.raises(IntegrityViolationError):
        repo.create_relation_with_evidence(
            EventRelation(
                relation_id="rel_self",
                source_event_id=ids["ev_a"],
                target_event_id=ids["ev_a"],
                relation_type=RelationType.CONTEXT_RELATED,
                relation_status=RelationStatus.SUPPORTED,
                evaluation_reason="Self",
                created_at="2026-12-07T02:00:00Z",
                updated_at="2026-12-07T02:00:00Z",
            ),
            [],
        )

    # Symmetric canonicalization: pass ev_b -> ev_a, stored as ev_a -> ev_b
    rel = repo.create_relation_with_evidence(
        EventRelation(
            relation_id="rel_sym",
            source_event_id=ids["ev_b"],
            target_event_id=ids["ev_a"],
            relation_type=RelationType.SAME_INCIDENT,
            relation_status=RelationStatus.UNRESOLVED,
            evaluation_reason="Initial",
            created_at="2026-12-07T02:00:00Z",
            updated_at="2026-12-07T02:00:00Z",
        ),
        [
            RelationEvidence(
                evidence_id="evid_s1",
                relation_id="rel_sym",
                evidence_type=EvidenceType.SYNC_STATE,
                evidence_role=EvidenceRole.NEUTRAL,
                categorical_value="SYNCHRONIZED",
            )
        ],
    )
    assert rel.source_event_id == ids["ev_a"]
    assert rel.target_event_id == ids["ev_b"]
    assert repo.find_relation(ids["ev_b"], ids["ev_a"], RelationType.SAME_INCIDENT) is not None

    # Duplicate (source, target, type) rejected even when reversed
    with pytest.raises(IntegrityViolationError):
        repo.create_relation_with_evidence(
            EventRelation(
                relation_id="rel_dup",
                source_event_id=ids["ev_a"],
                target_event_id=ids["ev_b"],
                relation_type=RelationType.SAME_INCIDENT,
                relation_status=RelationStatus.SUPPORTED,
                evaluation_reason="Dup",
                created_at="2026-12-07T02:01:00Z",
                updated_at="2026-12-07T02:01:00Z",
            ),
            [],
        )

    # TEMP_BEFORE preserves direction (ev_b -> ev_a stays ev_b -> ev_a)
    dir_rel = repo.create_relation_with_evidence(
        EventRelation(
            relation_id="rel_dir",
            source_event_id=ids["ev_b"],
            target_event_id=ids["ev_a"],
            relation_type=RelationType.TEMP_BEFORE,
            relation_status=RelationStatus.SUPPORTED,
            evaluation_reason="B precedes A",
            created_at="2026-12-07T02:02:00Z",
            updated_at="2026-12-07T02:02:00Z",
        ),
        [],
    )
    assert dir_rel.source_event_id == ids["ev_b"]
    assert dir_rel.target_event_id == ids["ev_a"]
    assert repo.find_relation(ids["ev_a"], ids["ev_b"], RelationType.TEMP_BEFORE) is None

    # SAME_INCIDENT on same recording_id rejected
    repo.create_event_record(
        EventRecord(
            event_id="ev_a2",
            recording_id=ids["rec_a"],
            event_type="FIGHT",
            start_time=30.0,
            end_time=40.0,
            creation_method=CreationMethod.AUTOMATED,
            created_at="2026-12-07T02:03:00Z",
        )
    )
    with pytest.raises(IntegrityViolationError, match="SAME_INCIDENT"):
        repo.create_relation_with_evidence(
            EventRelation(
                relation_id="rel_same_rec",
                source_event_id=ids["ev_a"],
                target_event_id="ev_a2",
                relation_type=RelationType.SAME_INCIDENT,
                relation_status=RelationStatus.SUPPORTED,
                evaluation_reason="Invalid same recording",
                created_at="2026-12-07T02:04:00Z",
                updated_at="2026-12-07T02:04:00Z",
            ),
            [],
        )

    # update_relation_in_place: change ONLY status -> logs ONLY RELATION_STATUS_CHANGED
    repo.update_relation_in_place(
        "rel_sym",
        new_status=RelationStatus.SUPPORTED,
        new_reason="Initial",
        new_evidence_list=[
            RelationEvidence(
                evidence_id="evid_s1_copy",
                relation_id="rel_sym",
                evidence_type=EvidenceType.SYNC_STATE,
                evidence_role=EvidenceRole.NEUTRAL,
                categorical_value="SYNCHRONIZED",
            )
        ],
        updated_at="2026-12-07T02:05:00Z",
    )
    changes = repo.list_change_records(relation_id="rel_sym")
    assert [c.change_type for c in changes] == [
        ChangeType.RELATION_CREATED,
        ChangeType.RELATION_STATUS_CHANGED,
    ]


# ----------------------------------------------------------------------
# 9. Project Isolation
# ----------------------------------------------------------------------


def test_project_isolation_across_all_boundaries(
    repo: ContextualMemoryRepository,
) -> None:
    p1 = _seed_project_graph(repo, suffix="1")
    p2 = _seed_project_graph(repo, suffix="2")

    # Cross-project camera on video_recording
    with pytest.raises(ProjectIsolationError):
        repo.create_recording(
            VideoRecording(
                recording_id="rec_cross_cam",
                project_id=p1["project_id"],
                camera_id=p2["cam_a"],
                file_path="/videos/cross.mp4",
                original_filename="cross.mp4",
                duration_seconds=10.0,
            )
        )

    # Cross-project sync_group on video_recording
    with pytest.raises(ProjectIsolationError):
        repo.create_recording(
            VideoRecording(
                recording_id="rec_cross_sg",
                project_id=p1["project_id"],
                sync_group_id=p2["sync_group_id"],
                file_path="/videos/cross2.mp4",
                original_filename="cross2.mp4",
                duration_seconds=10.0,
            )
        )

    # Cross-project processing_run_recording
    with pytest.raises(ProjectIsolationError):
        repo.create_run_recording(
            ProcessingRunRecording(
                processing_run_recording_id="prr_cross",
                processing_run_id=p1["run_id"],
                recording_id=p2["rec_a"],
                processing_status=RecordingProcessingStatus.PENDING,
                started_at="2026-12-07T02:00:00Z",
            )
        )

    # Cross-project event_detection -> event_record
    with pytest.raises(ProjectIsolationError):
        repo.create_event_detection(
            EventDetection(
                detection_id="det_cross",
                processing_run_recording_id=p1["prr_a"],
                event_id=p2["ev_a"],
                detected_class="FIGHT",
                start_time=1.0,
                end_time=2.0,
                confidence=0.9,
            )
        )

    # Cross-project event_relation
    with pytest.raises(ProjectIsolationError):
        repo.create_relation_with_evidence(
            EventRelation(
                relation_id="rel_cross",
                source_event_id=p1["ev_a"],
                target_event_id=p2["ev_a"],
                relation_type=RelationType.CONTEXT_RELATED,
                relation_status=RelationStatus.UNRESOLVED,
                evaluation_reason="Cross project",
                created_at="2026-12-07T02:00:00Z",
                updated_at="2026-12-07T02:00:00Z",
            ),
            [],
        )

    # Cross-project relation_evidence (source_recording_id and competing_event_id)
    repo.create_relation_with_evidence(
        EventRelation(
            relation_id="rel_p1",
            source_event_id=p1["ev_a"],
            target_event_id=p1["ev_b"],
            relation_type=RelationType.SAME_INCIDENT,
            relation_status=RelationStatus.SUPPORTED,
            evaluation_reason="Valid P1",
            created_at="2026-12-07T02:00:00Z",
            updated_at="2026-12-07T02:00:00Z",
        ),
        [],
    )
    with pytest.raises(ProjectIsolationError):
        repo.update_relation_in_place(
            "rel_p1",
            RelationStatus.UNRESOLVED,
            "Bad evidence",
            [
                RelationEvidence(
                    evidence_id="evid_cross_rec",
                    relation_id="rel_p1",
                    evidence_type=EvidenceType.VISUAL,
                    evidence_role=EvidenceRole.NEUTRAL,
                    source_recording_id=p2["rec_a"],
                )
            ],
            updated_at="2026-12-07T02:01:00Z",
        )
    with pytest.raises(ProjectIsolationError):
        repo.update_relation_in_place(
            "rel_p1",
            RelationStatus.UNRESOLVED,
            "Bad competing event",
            [
                RelationEvidence(
                    evidence_id="evid_cross_comp",
                    relation_id="rel_p1",
                    evidence_type=EvidenceType.COMPETING_CANDIDATE,
                    evidence_role=EvidenceRole.CONTRADICTING,
                    competing_event_id=p2["ev_a"],
                )
            ],
            updated_at="2026-12-07T02:02:00Z",
        )


# ----------------------------------------------------------------------
# 10. Dynamic ReviewDisplayState & Transaction / Timestamp Guards
# ----------------------------------------------------------------------


def test_review_display_state_transitions_and_timestamp_equality(
    repo: ContextualMemoryRepository,
) -> None:
    ids = _seed_project_graph(repo)
    repo.create_relation_with_evidence(
        EventRelation(
            relation_id="rel_state",
            source_event_id=ids["ev_a"],
            target_event_id=ids["ev_b"],
            relation_type=RelationType.SAME_INCIDENT,
            relation_status=RelationStatus.UNRESOLVED,
            evaluation_reason="Initial",
            created_at="2026-12-07T02:00:00Z",
            updated_at="2026-12-07T02:00:00Z",
        ),
        [],
    )

    # 1. NOT_REVIEWED initially
    assert repo.get_review_display_state(relation_id="rel_state") == ReviewDisplayState.NOT_REVIEWED
    assert repo.get_review_display_state(event_id=ids["ev_a"]) == ReviewDisplayState.NOT_REVIEWED

    # 2. REVIEWED_STABLE after review
    repo.record_review(
        ReviewDecision(
            review_id="rev_state_1",
            relation_id="rel_state",
            decision=ReviewDecisionType.CONFIRMED,
            reviewed_at="2026-12-07T02:10:00Z",
        )
    )
    assert repo.get_review_display_state(relation_id="rel_state") == ReviewDisplayState.REVIEWED_STABLE

    # 3. NEEDS_REREVIEW when automated change occurs at exact timestamp == reviewed_at
    repo.update_relation_in_place(
        "rel_state",
        new_status=RelationStatus.SUPPORTED,
        new_reason="Automated update at exact same second",
        new_evidence_list=[],
        source=ChangeSource.AUTOMATED,
        updated_at="2026-12-07T02:10:00Z",
    )
    assert repo.get_review_display_state(relation_id="rel_state") == ReviewDisplayState.NEEDS_REREVIEW

    # 4. Back to REVIEWED_STABLE on subsequent review
    repo.record_review(
        ReviewDecision(
            review_id="rev_state_2",
            relation_id="rel_state",
            decision=ReviewDecisionType.CONFIRMED,
            reviewed_at="2026-12-07T02:11:00Z",
        )
    )
    assert repo.get_review_display_state(relation_id="rel_state") == ReviewDisplayState.REVIEWED_STABLE


def test_transaction_rollback_and_timestamp_validation(
    repo: ContextualMemoryRepository,
) -> None:
    with pytest.raises(IntegrityViolationError):
        repo.create_project(
            Project(
                project_id="bad_ts",
                name="Bad TS",
                settings="{}",
                created_at="2026-02-30T00:00:00Z",
            )
        )

    with pytest.raises(RuntimeError):
        with repo.transaction():
            repo.create_project(
                Project(
                    project_id="p_rollback",
                    name="Rollback",
                    settings="{}",
                    created_at="2026-12-07T03:00:00Z",
                )
            )
            raise RuntimeError("Force rollback")

    assert repo.list_projects() == []
