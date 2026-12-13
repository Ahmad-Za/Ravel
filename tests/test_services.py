"""Integration tests for Phase 3 Application Service Layer (src/services/)."""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest

from src.analysis import (
    AggregationConfig,
    EventDetector,
    MockEventDetector,
    RawDetection,
    VideoAnalysisService,
)
from src.association import (
    AssociationConfig,
    BaselineConfig,
    BaselineLink,
    EventAssociationService,
)
from src.data import (
    ContextualMemoryRepository,
    IntegrityViolationError,
)
from src.domain.enums import (
    ChangeSource,
    ChangeType,
    CreationMethod,
    EvidenceType,
    RecordingProcessingStatus,
    RelationStatus,
    RelationType,
    ReviewDecisionType,
    ReviewDisplayState,
    RunStatus,
    SyncStatus,
)
from src.domain.models import VideoRecording
from src.services import (
    BatchProcessingService,
    BatchProcessingSummary,
    EventDetail,
    IncrementalUpdateService,
    IncrementalUpdateSummary,
    NewRecordingSpec,
    PlaybackReference,
    ProjectRecordingService,
    RelationDetail,
    ReviewService,
    VideoValidationError,
)


class CountingDetector(EventDetector):
    """Wrapper around an EventDetector that counts exact detect() invocations."""

    def __init__(self, inner: EventDetector) -> None:
        self._inner = inner
        self.calls: list[str] = []

    @property
    def model_name(self) -> str:
        return self._inner.model_name

    @property
    def model_version(self) -> str:
        return self._inner.model_version

    @property
    def model_settings(self) -> dict[str, Any]:
        return self._inner.model_settings

    def detect(
        self,
        video_path: Path,
        recording_id: str,
        duration_seconds: float,
        fps: float | None = None,
    ) -> list[RawDetection]:
        self.calls.append(recording_id)
        return self._inner.detect(
            video_path=video_path,
            recording_id=recording_id,
            duration_seconds=duration_seconds,
            fps=fps,
        )


def _create_synthetic_video(
    path: Path,
    *,
    fps: float = 10.0,
    frame_count: int = 200,
    width: int = 64,
    height: int = 48,
) -> Path:
    """Create a synthetic AVI video (20.0s by default) using OpenCV MJPG."""
    fourcc = cv2.VideoWriter_fourcc(*"MJPG")
    writer = cv2.VideoWriter(str(path), fourcc, fps, (width, height))
    assert writer.isOpened(), "OpenCV VideoWriter failed to open"
    try:
        for idx in range(frame_count):
            frame = np.full(
                (height, width, 3), fill_value=(idx * 5) % 255, dtype=np.uint8
            )
            writer.write(frame)
    finally:
        writer.release()
    return path


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_services(
    db_path: Path,
    detector: EventDetector,
    *,
    agg_config: AggregationConfig | None = None,
    assoc_config: AssociationConfig | None = None,
) -> tuple[
    ContextualMemoryRepository,
    ProjectRecordingService,
    BatchProcessingService,
    IncrementalUpdateService,
    ReviewService,
]:
    repo = ContextualMemoryRepository(db_path)
    repo.initialize_schema()
    video_service = VideoAnalysisService(
        detector=detector,
        aggregation_config=agg_config
        or AggregationConfig(
            min_confidence=0.5,
            merge_gap_seconds=2.0,
            default_time_uncertainty=0.0,
        ),
    )
    assoc_service = EventAssociationService(
        config=assoc_config or AssociationConfig(competition_margin_seconds=3.0)
    )
    project_service = ProjectRecordingService(repo, video_service)
    batch_service = BatchProcessingService(repo, video_service, assoc_service)
    inc_service = IncrementalUpdateService(repo, video_service, assoc_service)
    review_service = ReviewService(repo)
    return repo, project_service, batch_service, inc_service, review_service


def _relation_snapshot(
    repo: ContextualMemoryRepository, project_id: str
) -> dict[tuple[str, str, str, float, float, str, float, float, RelationType], tuple[Any, ...]]:
    """Capture semantic relation graph keyed by recording/time/type (ignoring UUIDs & timestamps)."""
    events_by_id = {
        e.event_id: e for e in repo.list_event_records(project_id=project_id)
    }
    recs_by_id = {r.recording_id: r for r in repo.list_recordings(project_id)}
    sgs_by_id = {sg.sync_group_id: sg.group_name for sg in repo.list_sync_groups(project_id)}

    def _ev_key(event_id: str) -> tuple[str, str, float, float]:
        ev = events_by_id[event_id]
        rec = recs_by_id[ev.recording_id]
        return (rec.original_filename, ev.event_type, ev.start_time, ev.end_time)

    snapshot: dict[Any, tuple[Any, ...]] = {}
    for rel in repo.list_relations(project_id):
        src_k = _ev_key(rel.source_event_id)
        tgt_k = _ev_key(rel.target_event_id)
        if rel.relation_type in {
            RelationType.SAME_INCIDENT,
            RelationType.CONTEXT_RELATED,
            RelationType.TEMP_OVERLAP,
        } and src_k > tgt_k:
            src_k, tgt_k = tgt_k, src_k

        evidence = repo.get_relation_evidence(rel.relation_id)
        # Normalize competing event IDs out of reason string for cross-DB comparison
        reason = rel.evaluation_reason
        if rel.relation_type == RelationType.SAME_INCIDENT and "Competing candidate(s)" in reason:
            reason = "COMPETING_CANDIDATE_UNRESOLVED"
        # For COMPETING_CANDIDATE evidence across two separate DBs with random UUIDs,
        # _find_competing_candidates inspects (src, tgt) in UUID order, so metric_value
        # reflects overlap against whichever endpoint sorted first.
        ev_sigs = tuple(
            sorted(
                (
                    ev.evidence_type.value,
                    ev.evidence_role.value,
                    recs_by_id[ev.source_recording_id].original_filename
                    if ev.source_recording_id
                    else "",
                    _ev_key(ev.competing_event_id)
                    if ev.competing_event_id
                    else ("", "", -1.0, -1.0),
                    ev.metric_name or "",
                    ev.metric_value is not None,
                    0.0
                    if ev.evidence_type == EvidenceType.COMPETING_CANDIDATE
                    else (ev.metric_value if ev.metric_value is not None else 0.0),
                    sgs_by_id.get(ev.categorical_value, ev.categorical_value or ""),
                )
                for ev in evidence
            )
        )
        snapshot[(src_k, tgt_k, rel.relation_type)] = (
            rel.relation_status,
            reason,
            ev_sigs,
        )
    return snapshot


# ----------------------------------------------------------------------
# 1. End-to-End Batch Processing & Fault Isolation
# ----------------------------------------------------------------------


def test_batch_processing_and_fault_isolation(tmp_path: Path) -> None:
    vid1 = _create_synthetic_video(tmp_path / "cam1.avi")
    vid2 = _create_synthetic_video(tmp_path / "cam2.avi")
    corrupt_vid = tmp_path / "corrupt.avi"
    corrupt_vid.write_bytes(b"NOT_A_VALID_VIDEO_FILE_PAYLOAD")

    hash1_before = _sha256(vid1)
    hash2_before = _sha256(vid2)
    hash_corrupt_before = _sha256(corrupt_vid)

    detector = CountingDetector(
        MockEventDetector(
            detections_by_key={
                "cam1.avi": [
                    RawDetection("fight", 2.0, 8.0, 0.92),
                    RawDetection("fight", 15.0, 17.0, 0.20),  # below threshold
                ],
                "cam2.avi": [
                    RawDetection("fight", 3.0, 9.0, 0.88),
                ],
            }
        )
    )
    repo, proj_svc, batch_svc, _, _ = _make_services(
        tmp_path / "batch.db", detector
    )
    try:
        project = proj_svc.create_project("Test Batch Project")
        cam1 = proj_svc.create_camera(project.project_id, "Cam 1", "North", '{"zone": "lobby"}')
        cam2 = proj_svc.create_camera(project.project_id, "Cam 2", "South", '{"zone": "lobby"}')
        sg = proj_svc.create_sync_group(
            project.project_id, "NTP Group", "NTP", "server", SyncStatus.SYNCHRONIZED
        )

        rec1, err1 = proj_svc.register_recording(
            project.project_id,
            vid1,
            camera_id=cam1.camera_id,
            sync_group_id=sg.sync_group_id,
            time_offset_seconds=0.0,
            offset_uncertainty_seconds=0.0,
        )
        rec2, err2 = proj_svc.register_recording(
            project.project_id,
            vid2,
            camera_id=cam2.camera_id,
            sync_group_id=sg.sync_group_id,
            time_offset_seconds=0.0,
            offset_uncertainty_seconds=0.0,
        )
        assert rec1 is not None and err1 is None
        assert rec2 is not None and err2 is None

        # Register corrupt recording row directly to simulate post-registration corruption
        corrupt_rec = repo.create_recording(
            VideoRecording(
                recording_id="rec-corrupt",
                project_id=project.project_id,
                file_path=str(corrupt_vid),
                original_filename="corrupt.avi",
                duration_seconds=10.0,
            )
        )

        summary = batch_svc.run_batch(project.project_id)
        assert isinstance(summary, BatchProcessingSummary)
        assert summary.processing_run.run_status == RunStatus.COMPLETED_WITH_ERRORS
        assert summary.new_events_count == 2
        assert list(summary.failed_recordings.keys()) == [corrupt_rec.recording_id]
        assert len(summary.run_recordings) == 3

        status_by_rec = {
            rr.recording_id: rr.processing_status for rr in summary.run_recordings
        }
        assert status_by_rec[rec1.recording_id] == RecordingProcessingStatus.COMPLETED
        assert status_by_rec[rec2.recording_id] == RecordingProcessingStatus.COMPLETED
        assert status_by_rec[corrupt_rec.recording_id] == RecordingProcessingStatus.FAILED

        # Detector ran only on the 2 valid videos
        assert len(detector.calls) == 2

        # EventRecords, EventDetections (including unlinked below-threshold), Relations, Evidence, Audits
        events = repo.list_event_records(project_id=project.project_id)
        assert len(events) == 2
        assert all(ev.creation_method == CreationMethod.AUTOMATED for ev in events)

        prr1 = next(
            rr for rr in summary.run_recordings if rr.recording_id == rec1.recording_id
        )
        dets1 = repo.list_detections_by_run_recording(prr1.processing_run_recording_id)
        assert len(dets1) == 2
        assert any(d.event_id is not None for d in dets1)
        assert any(d.event_id is None and d.confidence == 0.20 for d in dets1)

        same_inc = [
            r
            for r in repo.list_relations(project.project_id)
            if r.relation_type == RelationType.SAME_INCIDENT
        ]
        assert len(same_inc) == 1
        assert same_inc[0].relation_status == RelationStatus.SUPPORTED
        assert len(repo.get_relation_evidence(same_inc[0].relation_id)) >= 3
        assert len(repo.list_change_records(project_id=project.project_id)) >= 3

        # Source video files strictly read-only
        assert _sha256(vid1) == hash1_before
        assert _sha256(vid2) == hash2_before
        assert _sha256(corrupt_vid) == hash_corrupt_before

        # All-failed batch produces RunStatus.FAILED
        all_fail_summary = batch_svc.run_batch(
            project.project_id, recording_ids=[corrupt_rec.recording_id]
        )
        assert all_fail_summary.processing_run.run_status == RunStatus.FAILED
    finally:
        repo.close()


# ----------------------------------------------------------------------
# 2. Incremental Update — Path A (New Video Batch & Competing Candidate)
# ----------------------------------------------------------------------


def test_incremental_path_a_new_recording_and_competing_candidate(
    tmp_path: Path,
) -> None:
    vid1 = _create_synthetic_video(tmp_path / "cam1.avi")
    vid2 = _create_synthetic_video(tmp_path / "cam2.avi")
    vid3 = _create_synthetic_video(tmp_path / "cam3.avi")
    corrupt = tmp_path / "bad_batch.avi"
    corrupt.write_bytes(b"corrupt")

    detector = CountingDetector(
        MockEventDetector(
            detections_by_key={
                "cam1.avi": [RawDetection("fight", 5.0, 12.0, 0.9)],
                "cam2.avi": [RawDetection("fight", 6.0, 13.0, 0.9)],
                "cam3.avi": [RawDetection("fight", 7.0, 14.0, 0.9)],
            }
        )
    )
    repo, proj_svc, batch_svc, inc_svc, _ = _make_services(
        tmp_path / "path_a.db", detector
    )
    try:
        project = proj_svc.create_project("Path A Project")
        cam1 = proj_svc.create_camera(project.project_id, "Cam 1", "Zone A", '{"zone": "hall"}')
        cam2 = proj_svc.create_camera(project.project_id, "Cam 2", "Zone A", '{"zone": "hall"}')
        cam3 = proj_svc.create_camera(project.project_id, "Cam 3", "Zone A", '{"zone": "hall"}')
        sg = proj_svc.create_sync_group(
            project.project_id, "Sync", "NTP", "clock", SyncStatus.SYNCHRONIZED
        )

        rec1, _ = proj_svc.register_recording(
            project.project_id,
            vid1,
            camera_id=cam1.camera_id,
            sync_group_id=sg.sync_group_id,
            time_offset_seconds=0.0,
            offset_uncertainty_seconds=0.0,
        )
        rec2, _ = proj_svc.register_recording(
            project.project_id,
            vid2,
            camera_id=cam2.camera_id,
            sync_group_id=sg.sync_group_id,
            time_offset_seconds=0.0,
            offset_uncertainty_seconds=0.0,
        )
        assert rec1 is not None and rec2 is not None

        batch_svc.run_batch(project.project_id)
        assert detector.calls == [rec1.recording_id, rec2.recording_id]

        events_before = repo.list_event_records(project_id=project.project_id)
        assert len(events_before) == 2
        e1, e2 = events_before[0], events_before[1]
        rel_12_before = repo.find_relation(
            e1.event_id, e2.event_id, RelationType.SAME_INCIDENT
        )
        assert rel_12_before is not None
        assert rel_12_before.relation_status == RelationStatus.SUPPORTED

        # Path A: ingest vid3 + isolate corrupt file in the same call
        detector.calls.clear()
        inc_summary = inc_svc.process_new_recordings(
            project.project_id,
            file_specs=[
                NewRecordingSpec(
                    file_path=vid3,
                    camera_id=cam3.camera_id,
                    sync_group_id=sg.sync_group_id,
                    time_offset_seconds=0.0,
                    offset_uncertainty_seconds=0.0,
                ),
                NewRecordingSpec(file_path=corrupt),
            ],
        )
        assert isinstance(inc_summary, IncrementalUpdateSummary)
        assert inc_summary.path == "PATH_A"
        assert inc_summary.processing_run is not None
        assert inc_summary.processing_run.run_status == RunStatus.COMPLETED_WITH_ERRORS
        assert inc_summary.detector_invocations == 1
        assert len(detector.calls) == 1  # Detector ran ONLY on vid3, NEVER on vid1/vid2
        assert inc_summary.new_events_count == 1
        assert str(corrupt) in inc_summary.failed_recordings

        # Existing events were not duplicated
        events_after = repo.list_event_records(project_id=project.project_id)
        assert len(events_after) == 3
        e3 = next(ev for ev in events_after if ev.event_id not in {e1.event_id, e2.event_id})

        # Existing relation (e1, e2) updated in-place to UNRESOLVED with COMPETING_CANDIDATE (e3)
        rel_12_after = repo.get_relation(rel_12_before.relation_id)
        assert rel_12_after.relation_status == RelationStatus.UNRESOLVED
        evid_12 = repo.get_relation_evidence(rel_12_after.relation_id)
        assert any(
            ev.evidence_type == EvidenceType.COMPETING_CANDIDATE
            and ev.competing_event_id == e3.event_id
            for ev in evid_12
        )

        changes_12 = repo.list_change_records(relation_id=rel_12_after.relation_id)
        change_types = {c.change_type for c in changes_12}
        assert ChangeType.RELATION_CREATED in change_types
        assert ChangeType.RELATION_STATUS_CHANGED in change_types
        assert ChangeType.RELATION_REASON_UPDATED in change_types
        assert ChangeType.RELATION_EVIDENCE_UPDATED in change_types
    finally:
        repo.close()


# ----------------------------------------------------------------------
# 3. Incremental Update — Path B (Sync & Coverage Metadata Update)
# ----------------------------------------------------------------------


def test_incremental_path_b_metadata_updates_zero_detector_calls(
    tmp_path: Path,
) -> None:
    vid1 = _create_synthetic_video(tmp_path / "cam1.avi")
    vid2 = _create_synthetic_video(tmp_path / "cam2.avi")

    detector = CountingDetector(
        MockEventDetector(
            detections_by_key={
                "cam1.avi": [RawDetection("fight", 4.0, 10.0, 0.9)],
                "cam2.avi": [RawDetection("fight", 5.0, 11.0, 0.9)],
            }
        )
    )
    repo, proj_svc, batch_svc, inc_svc, _ = _make_services(
        tmp_path / "path_b.db", detector
    )
    try:
        project = proj_svc.create_project("Path B Project")
        cam1 = proj_svc.create_camera(project.project_id, "Cam 1", "Gate", "")
        cam2 = proj_svc.create_camera(project.project_id, "Cam 2", "Gate", "")
        rec1, _ = proj_svc.register_recording(project.project_id, vid1, camera_id=cam1.camera_id)
        rec2, _ = proj_svc.register_recording(project.project_id, vid2, camera_id=cam2.camera_id)
        assert rec1 is not None and rec2 is not None

        # Initial batch with no sync group -> UNRESOLVED
        batch_svc.run_batch(project.project_id)
        assert len(detector.calls) == 2
        detector.calls.clear()

        e1, e2 = repo.list_event_records(project_id=project.project_id)
        rel_before = repo.find_relation(
            e1.event_id, e2.event_id, RelationType.SAME_INCIDENT
        )
        assert rel_before is not None
        assert rel_before.relation_status == RelationStatus.UNRESOLVED

        # Path B: add sync group, recording offsets, and overlapping camera coverage
        sg = proj_svc.create_sync_group(
            project.project_id, "Shared Sync", "NTP", "server", SyncStatus.ESTIMATED_OFFSET
        )
        res_rec1 = inc_svc.update_recording_sync_metadata(
            rec1.recording_id,
            sync_group_id=sg.sync_group_id,
            time_offset_seconds=0.0,
            offset_uncertainty_seconds=0.0,
        )
        res_rec2 = inc_svc.update_recording_sync_metadata(
            rec2.recording_id,
            sync_group_id=sg.sync_group_id,
            time_offset_seconds=0.0,
            offset_uncertainty_seconds=0.0,
        )
        res_cam1 = inc_svc.update_camera_coverage(cam1.camera_id, '{"zone": "gate"}')
        res_cam2 = inc_svc.update_camera_coverage(cam2.camera_id, '{"zone": "gate"}')
        res_sg = inc_svc.update_sync_group_metadata(
            sg.sync_group_id, sync_status=SyncStatus.SYNCHRONIZED
        )

        for res in (res_rec1, res_rec2, res_cam1, res_cam2, res_sg):
            assert res.path == "PATH_B"
            assert res.processing_run is None
            assert res.detector_invocations == 0
        assert detector.calls == []

        # Relation transitioned in-place from UNRESOLVED to SUPPORTED
        rel_after = repo.get_relation(rel_before.relation_id)
        assert rel_after.relation_status == RelationStatus.SUPPORTED
        changes = repo.list_change_records(relation_id=rel_after.relation_id)
        assert any(
            c.change_type == ChangeType.RELATION_STATUS_CHANGED
            and c.old_value == RelationStatus.UNRESOLVED.value
            and c.new_value == RelationStatus.SUPPORTED.value
            for c in changes
        )

        # Path B: large offset shift moves pair outside candidate window ->
        # ON DELETE RESTRICT preserved cleanly, relation transitions to UNSUPPORTED,
        # and recalculate_project_relations agrees with it!
        shift_summary = inc_svc.update_recording_sync_metadata(
            rec2.recording_id, time_offset_seconds=500.0
        )
        assert shift_summary.detector_invocations == 0
        assert detector.calls == []
        rel_shifted = repo.get_relation(rel_before.relation_id)
        assert rel_shifted.relation_status == RelationStatus.UNSUPPORTED
        assert batch_svc.recalculate_project_relations(project.project_id) == (0, 0)
    finally:
        repo.close()


# ----------------------------------------------------------------------
# 4. Incremental vs. Full Recalculation Consistency Parity
# ----------------------------------------------------------------------


def test_incremental_vs_full_recalculation_consistency_parity(
    tmp_path: Path,
) -> None:
    vid1 = _create_synthetic_video(tmp_path / "cam1.avi")
    vid2 = _create_synthetic_video(tmp_path / "cam2.avi")
    vid3 = _create_synthetic_video(tmp_path / "cam3.avi")

    raw_map = {
        "cam1.avi": [RawDetection("fight", 4.0, 10.0, 0.9)],
        "cam2.avi": [RawDetection("fight", 5.0, 11.0, 0.85)],
        "cam3.avi": [RawDetection("fight", 6.0, 12.0, 0.88)],
    }

    # DB 1: Incremental (initial unsynced batch -> Path A vid3 -> Path B sync & coverage)
    repo1, proj1, batch1, inc1, _ = _make_services(
        tmp_path / "inc.db", MockEventDetector(detections_by_key=raw_map)
    )
    # DB 2: Fresh full batch with exact final metadata
    repo2, proj2, batch2, _, _ = _make_services(
        tmp_path / "full.db", MockEventDetector(detections_by_key=raw_map)
    )
    try:
        # --- DB 1 Incremental ---
        p1 = proj1.create_project("Parity")
        c1_a = proj1.create_camera(p1.project_id, "CamA", "Lobby", "")
        c1_b = proj1.create_camera(p1.project_id, "CamB", "Lobby", "")
        c1_c = proj1.create_camera(p1.project_id, "CamC", "Lobby", "")
        r1_a, _ = proj1.register_recording(p1.project_id, vid1, camera_id=c1_a.camera_id)
        r1_b, _ = proj1.register_recording(p1.project_id, vid2, camera_id=c1_b.camera_id)
        assert r1_a is not None and r1_b is not None
        batch1.run_batch(p1.project_id)

        r1_c, _ = proj1.register_recording(p1.project_id, vid3, camera_id=c1_c.camera_id)
        assert r1_c is not None
        inc1.process_new_recordings(p1.project_id, recording_ids=[r1_c.recording_id])

        sg1 = proj1.create_sync_group(
            p1.project_id, "Main", "NTP", "server", SyncStatus.SYNCHRONIZED
        )
        inc1.update_sync_or_coverage_metadata(
            p1.project_id,
            camera_updates=[
                {"camera_id": c1_a.camera_id, "coverage_info": '{"zone": "lobby"}'},
                {"camera_id": c1_b.camera_id, "coverage_info": '{"zone": "lobby"}'},
                {"camera_id": c1_c.camera_id, "coverage_info": '{"zone": "lobby"}'},
            ],
            recording_updates=[
                {
                    "recording_id": r1_a.recording_id,
                    "sync_group_id": sg1.sync_group_id,
                    "time_offset_seconds": 0.0,
                    "offset_uncertainty_seconds": 0.0,
                },
                {
                    "recording_id": r1_b.recording_id,
                    "sync_group_id": sg1.sync_group_id,
                    "time_offset_seconds": 1.0,
                    "offset_uncertainty_seconds": 0.0,
                },
                {
                    "recording_id": r1_c.recording_id,
                    "sync_group_id": sg1.sync_group_id,
                    "time_offset_seconds": 0.5,
                    "offset_uncertainty_seconds": 0.0,
                },
            ],
        )

        # --- DB 2 Fresh Full Batch ---
        p2 = proj2.create_project("Parity")
        c2_a = proj2.create_camera(p2.project_id, "CamA", "Lobby", '{"zone": "lobby"}')
        c2_b = proj2.create_camera(p2.project_id, "CamB", "Lobby", '{"zone": "lobby"}')
        c2_c = proj2.create_camera(p2.project_id, "CamC", "Lobby", '{"zone": "lobby"}')
        sg2 = proj2.create_sync_group(
            p2.project_id, "Main", "NTP", "server", SyncStatus.SYNCHRONIZED
        )
        proj2.register_recording(
            p2.project_id,
            vid1,
            camera_id=c2_a.camera_id,
            sync_group_id=sg2.sync_group_id,
            time_offset_seconds=0.0,
            offset_uncertainty_seconds=0.0,
        )
        proj2.register_recording(
            p2.project_id,
            vid2,
            camera_id=c2_b.camera_id,
            sync_group_id=sg2.sync_group_id,
            time_offset_seconds=1.0,
            offset_uncertainty_seconds=0.0,
        )
        proj2.register_recording(
            p2.project_id,
            vid3,
            camera_id=c2_c.camera_id,
            sync_group_id=sg2.sync_group_id,
            time_offset_seconds=0.5,
            offset_uncertainty_seconds=0.0,
        )
        batch2.run_batch(p2.project_id)

        assert _relation_snapshot(repo1, p1.project_id) == _relation_snapshot(
            repo2, p2.project_id
        )
        # Full recalculation on DB 1 must be a complete no-op (exact parity)
        assert batch1.recalculate_project_relations(p1.project_id) == (0, 0)
    finally:
        repo1.close()
        repo2.close()


# ----------------------------------------------------------------------
# 5. Review Independence & NEEDS_REREVIEW Lifecycle
# ----------------------------------------------------------------------


def test_review_independence_and_needs_rereview_lifecycle(tmp_path: Path) -> None:
    vid1 = _create_synthetic_video(tmp_path / "cam1.avi")
    vid2 = _create_synthetic_video(tmp_path / "cam2.avi")

    detector = MockEventDetector(
        detections_by_key={
            "cam1.avi": [RawDetection("fight", 4.0, 10.0, 0.9)],
            "cam2.avi": [RawDetection("fight", 5.0, 11.0, 0.9)],
        }
    )
    repo, proj_svc, batch_svc, inc_svc, rev_svc = _make_services(
        tmp_path / "review.db", detector
    )
    try:
        project = proj_svc.create_project("Review Project")
        cam1 = proj_svc.create_camera(project.project_id, "Cam 1", "Hall", '{"zone": "hall"}')
        cam2 = proj_svc.create_camera(project.project_id, "Cam 2", "Hall", '{"zone": "hall"}')
        rec1, _ = proj_svc.register_recording(project.project_id, vid1, camera_id=cam1.camera_id)
        rec2, _ = proj_svc.register_recording(project.project_id, vid2, camera_id=cam2.camera_id)
        assert rec1 is not None and rec2 is not None

        batch_svc.run_batch(project.project_id)
        e1, e2 = repo.list_event_records(project_id=project.project_id)
        rel = repo.find_relation(e1.event_id, e2.event_id, RelationType.SAME_INCIDENT)
        assert rel is not None
        assert rel.relation_status == RelationStatus.UNRESOLVED

        # Initial review state
        assert rev_svc.get_relation_review_state(rel.relation_id) == ReviewDisplayState.NOT_REVIEWED
        assert rev_svc.get_event_review_state(e1.event_id) == ReviewDisplayState.NOT_REVIEWED

        # Submit CONFIRMED review on relation
        rev1 = rev_svc.submit_relation_review(
            rel.relation_id,
            ReviewDecisionType.CONFIRMED,
            reason="Initial confirmation while unsynced",
        )
        assert rev_svc.get_relation_review_state(rel.relation_id) == ReviewDisplayState.REVIEWED_STABLE
        rel_changes_after_rev1 = rev_svc.list_change_records(relation_id=rel.relation_id)
        assert rel_changes_after_rev1[-1].change_type == ChangeType.REVIEW_RECORDED
        assert rel_changes_after_rev1[-1].review_id == rev1.review_id
        assert rel_changes_after_rev1[-1].source == ChangeSource.HUMAN_REVIEW

        # Path B metadata update transitions relation UNRESOLVED -> SUPPORTED
        sg = proj_svc.create_sync_group(
            project.project_id, "Sync", "NTP", "server", SyncStatus.SYNCHRONIZED
        )
        inc_svc.update_sync_or_coverage_metadata(
            project.project_id,
            recording_updates=[
                {
                    "recording_id": rec1.recording_id,
                    "sync_group_id": sg.sync_group_id,
                    "time_offset_seconds": 0.0,
                    "offset_uncertainty_seconds": 0.0,
                },
                {
                    "recording_id": rec2.recording_id,
                    "sync_group_id": sg.sync_group_id,
                    "time_offset_seconds": 0.0,
                    "offset_uncertainty_seconds": 0.0,
                },
            ],
        )

        # Review row untouched; display state dynamically switches to NEEDS_REREVIEW
        stored_reviews = rev_svc.list_reviews(relation_id=rel.relation_id)
        assert stored_reviews == [rev1]
        assert rev_svc.get_relation_review_state(rel.relation_id) == ReviewDisplayState.NEEDS_REREVIEW
        assert repo.get_relation(rel.relation_id).relation_status == RelationStatus.SUPPORTED

        # Invalid AMENDED reviews fail atomically (same value or blank)
        before_count = len(rev_svc.list_reviews(relation_id=rel.relation_id))
        before_changes = len(rev_svc.list_change_records(relation_id=rel.relation_id))
        with pytest.raises(IntegrityViolationError):
            rev_svc.submit_relation_review(
                rel.relation_id,
                ReviewDecisionType.AMENDED,
                amended_value=RelationStatus.SUPPORTED,
            )
        with pytest.raises(IntegrityViolationError):
            rev_svc.submit_relation_review(
                rel.relation_id,
                ReviewDecisionType.AMENDED,
                amended_value="   ",
            )
        assert len(rev_svc.list_reviews(relation_id=rel.relation_id)) == before_count
        assert len(rev_svc.list_change_records(relation_id=rel.relation_id)) == before_changes

        # Valid AMENDED review returns state to REVIEWED_STABLE
        rev2 = rev_svc.submit_relation_review(
            rel.relation_id,
            ReviewDecisionType.AMENDED,
            amended_value=RelationStatus.UNSUPPORTED,
            reason="Verified different incidents on playback",
        )
        assert rev2.amended_value == "UNSUPPORTED"
        assert rev_svc.get_relation_review_state(rel.relation_id) == ReviewDisplayState.REVIEWED_STABLE

        # Event review works identically
        rev_ev = rev_svc.submit_event_review(
            e1.event_id,
            ReviewDecisionType.AMENDED,
            amended_value="assault",
            reason="Refined label",
        )
        assert rev_ev.event_id == e1.event_id
        assert rev_svc.get_event_review_state(e1.event_id) == ReviewDisplayState.REVIEWED_STABLE

        # Append-only guarantee: ReviewService exposes no update/delete methods
        forbidden_names = [
            name
            for name in dir(rev_svc)
            if any(verb in name.lower() for verb in ("update", "delete", "remove", "edit"))
        ]
        assert forbidden_names == []
    finally:
        repo.close()


# ----------------------------------------------------------------------
# 6. Baseline Comparison, Validation Isolation & UI Query Helpers
# ----------------------------------------------------------------------


def test_baseline_comparison_manual_events_and_ui_query_helpers(
    tmp_path: Path,
) -> None:
    vid1 = _create_synthetic_video(tmp_path / "cam1.avi")
    vid2 = _create_synthetic_video(tmp_path / "cam2.avi")
    corrupt = tmp_path / "bad.avi"
    corrupt.write_bytes(b"garbage")

    detector = MockEventDetector(
        detections_by_key={
            "cam1.avi": [RawDetection("fight", 2.0, 6.0, 0.9)],
            "cam2.avi": [RawDetection("fight", 4.0, 8.0, 0.9)],
        }
    )
    repo, proj_svc, batch_svc, _, rev_svc = _make_services(
        tmp_path / "ui_helpers.db", detector
    )
    try:
        project = proj_svc.create_project("UI Helper Project")
        cam1 = proj_svc.create_camera(project.project_id, "Cam 1", "North", '{"zone": "yard"}')
        cam2 = proj_svc.create_camera(project.project_id, "Cam 2", "South", '{"zone": "yard"}')
        sg = proj_svc.create_sync_group(
            project.project_id, "Sync", "NTP", "server", SyncStatus.SYNCHRONIZED
        )

        # Single-file corrupt registration raises VideoValidationError by default
        with pytest.raises(VideoValidationError):
            proj_svc.register_recording(project.project_id, corrupt)

        # Opt-in non-raising mode returns (None, error_message)
        bad_rec, bad_err = proj_svc.register_recording(
            project.project_id, corrupt, raise_on_invalid=False
        )
        assert bad_rec is None
        assert bad_err is not None

        rec1, err1 = proj_svc.register_recording(
            project.project_id,
            vid1,
            camera_id=cam1.camera_id,
            sync_group_id=sg.sync_group_id,
            time_offset_seconds=0.0,
            offset_uncertainty_seconds=0.0,
        )
        rec2, err2 = proj_svc.register_recording(
            project.project_id,
            vid2,
            camera_id=cam2.camera_id,
            sync_group_id=sg.sync_group_id,
            time_offset_seconds=0.0,
            offset_uncertainty_seconds=0.0,
        )
        assert rec1 is not None and err1 is None
        assert rec2 is not None and err2 is None

        batch_svc.run_batch(project.project_id)

        # Manual reference event
        manual_ev = proj_svc.create_manual_event(
            recording_id=rec2.recording_id,
            event_type="fight",
            start_time=12.0,
            end_time=15.0,
            description="Operator-annotated follow-up",
            time_uncertainty=0.0,
            key_frame_number=135,
        )
        assert manual_ev.creation_method == CreationMethod.MANUAL_REFERENCE
        batch_svc.recalculate_project_relations(project.project_id)

        # EventDetail & PlaybackReference
        details = proj_svc.list_event_details(project.project_id)
        assert len(details) == 3
        manual_detail = proj_svc.get_event_detail(manual_ev.event_id)
        assert isinstance(manual_detail, EventDetail)
        assert manual_detail.camera is not None
        assert manual_detail.camera.camera_id == cam2.camera_id
        assert manual_detail.review_state == ReviewDisplayState.NOT_REVIEWED
        assert manual_detail.latest_review is None
        assert manual_detail.playback == PlaybackReference(
            recording_id=rec2.recording_id,
            file_path=rec2.file_path,
            start_time=12.0,
            end_time=15.0,
            key_frame_number=135,
        )

        # RelationDetail
        rel_details = proj_svc.list_relation_details(
            project.project_id, status=RelationStatus.SUPPORTED
        )
        assert len(rel_details) >= 1
        first_rel = proj_svc.get_relation_detail(rel_details[0].relation.relation_id)
        assert isinstance(first_rel, RelationDetail)
        assert len(first_rel.evidence) >= 1
        rev_svc.submit_relation_review(
            first_rel.relation.relation_id, ReviewDecisionType.CONFIRMED
        )
        updated_rel_detail = proj_svc.get_relation_detail(
            first_rel.relation.relation_id
        )
        assert updated_rel_detail.review_state == ReviewDisplayState.REVIEWED_STABLE
        assert updated_rel_detail.latest_review is not None

        # On-the-fly connected events (no cluster table)
        auto_e1 = next(d.event for d in details if d.event.recording_id == rec1.recording_id)
        connected = proj_svc.get_connected_events(auto_e1.event_id)
        assert len(connected) == 2
        assert {ev.event_id for ev in connected} == {
            d.event.event_id for d in details if d.event.event_id != auto_e1.event_id
        }

        # BaselineMatcher comparison
        baseline_links = proj_svc.run_baseline_matcher(
            project.project_id, BaselineConfig(temporal_window_seconds=10.0)
        )
        assert len(baseline_links) == 2
        assert all(isinstance(link, BaselineLink) for link in baseline_links)
    finally:
        repo.close()


# ----------------------------------------------------------------------
# 7. Architectural Guardrail Check
# ----------------------------------------------------------------------


def _collect_imports(directory: Path) -> set[str]:
    imported: set[str] = set()
    for py_file in directory.glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
    return imported


def test_architectural_import_guardrails() -> None:
    root = Path(__file__).resolve().parent.parent / "src"

    services_imports = _collect_imports(root / "services")
    assert not any(
        mod.startswith(("PySide6", "torch", "sqlite3")) for mod in services_imports
    ), f"Forbidden imports in src/services/: {services_imports}"

    for pure_layer in ("analysis", "association"):
        layer_imports = _collect_imports(root / pure_layer)
        assert not any(
            mod == "sqlite3" or mod.startswith(("sqlite3.", "src.data"))
            for mod in layer_imports
        ), f"Forbidden DB imports in src/{pure_layer}/: {layer_imports}"
