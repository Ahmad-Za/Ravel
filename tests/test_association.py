"""Tests for Phase 2B contextual association engine and baseline matcher."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from src.association import (
    AssociationConfig,
    AssociationContext,
    BaselineConfig,
    BaselineLink,
    BaselineMatcher,
    EvaluatedRelation,
    EventAssociationService,
)
from src.domain.enums import (
    CreationMethod,
    EvidenceRole,
    EvidenceType,
    RelationStatus,
    RelationType,
    SyncStatus,
)
from src.domain.models import (
    Camera,
    EventRecord,
    SynchronizationGroup,
    VideoRecording,
)

TS = "2026-12-07T06:00:00Z"


def _make_camera(
    camera_id: str,
    *,
    zone: str | None = None,
    overlaps_with: list[str] | None = None,
    disjoint_from: list[str] | None = None,
    raw_coverage: str | None = None,
    project_id: str = "proj-1",
) -> Camera:
    if raw_coverage is not None:
        coverage = raw_coverage
    elif zone is not None or overlaps_with or disjoint_from:
        payload: dict[str, object] = {}
        if zone is not None:
            payload["zone"] = zone
        if overlaps_with:
            payload["overlaps_with"] = overlaps_with
        if disjoint_from:
            payload["disjoint_from"] = disjoint_from
        coverage = json.dumps(payload)
    else:
        coverage = ""
    return Camera(
        camera_id=camera_id,
        project_id=project_id,
        camera_name=f"Camera {camera_id}",
        location="Hallway",
        coverage_info=coverage,
    )


def _make_recording(
    recording_id: str,
    *,
    camera_id: str | None = None,
    sync_group_id: str | None = "sg-1",
    time_offset_seconds: float | None = 0.0,
    offset_uncertainty_seconds: float | None = 0.0,
    project_id: str = "proj-1",
) -> VideoRecording:
    return VideoRecording(
        recording_id=recording_id,
        project_id=project_id,
        camera_id=camera_id,
        sync_group_id=sync_group_id,
        time_offset_seconds=time_offset_seconds,
        offset_uncertainty_seconds=offset_uncertainty_seconds,
        file_path=f"/readonly/{recording_id}.mp4",
        original_filename=f"{recording_id}.mp4",
        duration_seconds=300.0,
    )


def _make_event(
    event_id: str,
    recording_id: str,
    *,
    event_type: str = "fight",
    start_time: float,
    end_time: float,
    time_uncertainty: float | None = 0.0,
) -> EventRecord:
    return EventRecord(
        event_id=event_id,
        recording_id=recording_id,
        event_type=event_type,
        start_time=start_time,
        end_time=end_time,
        time_uncertainty=time_uncertainty,
        creation_method=CreationMethod.AUTOMATED,
        created_at=TS,
    )


def _find_rel(
    results: list[EvaluatedRelation],
    src_id: str,
    tgt_id: str,
    rel_type: RelationType,
) -> EvaluatedRelation | None:
    for item in results:
        r = item.relation
        if (
            r.source_event_id == src_id
            and r.target_event_id == tgt_id
            and r.relation_type == rel_type
        ):
            return item
    return None


def test_time_alignment_and_uncertainty_propagation_math() -> None:
    sg = SynchronizationGroup("sg-1", "proj-1", "Main", "NTP", "clock", SyncStatus.ESTIMATED_OFFSET)
    cam1 = _make_camera("cam-1", zone="lobby")
    cam2 = _make_camera("cam-2", zone="lobby")
    # rec-1: t_ref = t + 10.0, u_off = 0.5
    # rec-2: t_ref = t + 2.0, u_off = 0.5 => u_sync = 1.0
    rec1 = _make_recording("rec-1", camera_id="cam-1", time_offset_seconds=10.0, offset_uncertainty_seconds=0.5)
    rec2 = _make_recording("rec-2", camera_id="cam-2", time_offset_seconds=2.0, offset_uncertainty_seconds=0.5)

    # e1 local [10, 20] -> ref [20, 30], eps=0.5
    # e2 local [22, 32] -> ref [24, 34], eps=0.5 => U_total = 0.5 + 0.5 + 1.0 = 2.0
    # delta_overlap = min(30, 34) - max(20, 24) = 6.0 > 2.0 -> SUPPORTED
    e1 = _make_event("e1", "rec-1", start_time=10.0, end_time=20.0, time_uncertainty=0.5)
    e2 = _make_event("e2", "rec-2", start_time=22.0, end_time=32.0, time_uncertainty=0.5)

    ctx = AssociationContext(
        project_id="proj-1",
        events=[e1, e2],
        recordings={"rec-1": rec1, "rec-2": rec2},
        cameras={"cam-1": cam1, "cam-2": cam2},
        sync_groups={"sg-1": sg},
    )
    service = EventAssociationService()
    results = service.evaluate_all(ctx, evaluated_at=TS)

    same_inc = _find_rel(results, "e1", "e2", RelationType.SAME_INCIDENT)
    assert same_inc is not None
    assert same_inc.relation.relation_status == RelationStatus.SUPPORTED
    temporal_ev = [ev for ev in same_inc.evidence if ev.evidence_type == EvidenceType.TEMPORAL]
    assert len(temporal_ev) == 1
    assert temporal_ev[0].metric_value == pytest.approx(6.0)

    # If offset_uncertainty_seconds is None on one recording, U_total must be None (never 0.0) -> UNRESOLVED
    rec2_unknown_off = _make_recording(
        "rec-2", camera_id="cam-2", time_offset_seconds=2.0, offset_uncertainty_seconds=None
    )
    ctx_unknown_off = AssociationContext(
        project_id="proj-1",
        events=[e1, e2],
        recordings={"rec-1": rec1, "rec-2": rec2_unknown_off},
        cameras={"cam-1": cam1, "cam-2": cam2},
        sync_groups={"sg-1": sg},
    )
    res_unknown_off = service.evaluate_all(ctx_unknown_off, evaluated_at=TS)
    same_inc_u = _find_rel(res_unknown_off, "e1", "e2", RelationType.SAME_INCIDENT)
    assert same_inc_u is not None
    assert same_inc_u.relation.relation_status == RelationStatus.UNRESOLVED


def test_same_incident_unresolved_causes() -> None:
    sg = SynchronizationGroup("sg-1", "proj-1", "Main", "NTP", "clock", SyncStatus.SYNCHRONIZED)
    cam1 = _make_camera("cam-1", zone="corridor")
    cam2 = _make_camera("cam-2", zone="corridor")
    service = EventAssociationService()

    # 1. Missing sync group
    rec1_nosync = _make_recording("rec-1", camera_id="cam-1", sync_group_id=None, time_offset_seconds=None)
    rec2_sync = _make_recording("rec-2", camera_id="cam-2")
    e1 = _make_event("e1", "rec-1", start_time=10.0, end_time=15.0, time_uncertainty=0.0)
    e2 = _make_event("e2", "rec-2", start_time=10.0, end_time=15.0, time_uncertainty=0.0)
    res_nosync = service.evaluate_all(
        AssociationContext("proj-1", [e1, e2], {"rec-1": rec1_nosync, "rec-2": rec2_sync}, {"cam-1": cam1, "cam-2": cam2}, {"sg-1": sg}),
        evaluated_at=TS,
    )
    rel = _find_rel(res_nosync, "e1", "e2", RelationType.SAME_INCIDENT)
    assert rel is not None
    assert rel.relation.relation_status == RelationStatus.UNRESOLVED
    assert any(ev.evidence_type == EvidenceType.SYNC_STATE for ev in rel.evidence)

    # 2. time_uncertainty=None
    rec1 = _make_recording("rec-1", camera_id="cam-1")
    e1_none = _make_event("e1", "rec-1", start_time=10.0, end_time=15.0, time_uncertainty=None)
    res_none_u = service.evaluate_all(
        AssociationContext("proj-1", [e1_none, e2], {"rec-1": rec1, "rec-2": rec2_sync}, {"cam-1": cam1, "cam-2": cam2}, {"sg-1": sg}),
        evaluated_at=TS,
    )
    rel_u = _find_rel(res_none_u, "e1", "e2", RelationType.SAME_INCIDENT)
    assert rel_u is not None
    assert rel_u.relation.relation_status == RelationStatus.UNRESOLVED

    # 3. Boundary inside U_total: overlap = 1.0 <= U_total = 2.0
    e1_bnd = _make_event("e1", "rec-1", start_time=10.0, end_time=15.0, time_uncertainty=1.0)
    e2_bnd = _make_event("e2", "rec-2", start_time=14.0, end_time=19.0, time_uncertainty=1.0)
    res_bnd = service.evaluate_all(
        AssociationContext("proj-1", [e1_bnd, e2_bnd], {"rec-1": rec1, "rec-2": rec2_sync}, {"cam-1": cam1, "cam-2": cam2}, {"sg-1": sg}),
        evaluated_at=TS,
    )
    rel_bnd = _find_rel(res_bnd, "e1", "e2", RelationType.SAME_INCIDENT)
    assert rel_bnd is not None
    assert rel_bnd.relation.relation_status == RelationStatus.UNRESOLVED

    # 4. Missing/unknown spatial coverage
    cam2_unknown = _make_camera("cam-2", raw_coverage="")
    e1_ok = _make_event("e1", "rec-1", start_time=10.0, end_time=15.0, time_uncertainty=0.0)
    e2_ok = _make_event("e2", "rec-2", start_time=10.0, end_time=15.0, time_uncertainty=0.0)
    res_cov = service.evaluate_all(
        AssociationContext("proj-1", [e1_ok, e2_ok], {"rec-1": rec1, "rec-2": rec2_sync}, {"cam-1": cam1, "cam-2": cam2_unknown}, {"sg-1": sg}),
        evaluated_at=TS,
    )
    rel_cov = _find_rel(res_cov, "e1", "e2", RelationType.SAME_INCIDENT)
    assert rel_cov is not None
    assert rel_cov.relation.relation_status == RelationStatus.UNRESOLVED
    assert any(
        ev.evidence_type == EvidenceType.SPATIAL_COVERAGE and ev.categorical_value == "UNKNOWN"
        for ev in rel_cov.evidence
    )


def test_same_incident_unsupported_temporal_and_disjoint_spatial() -> None:
    sg = SynchronizationGroup("sg-1", "proj-1", "Main", "NTP", "clock", SyncStatus.SYNCHRONIZED)
    cam1 = _make_camera("cam-1", zone="corridor_a")
    cam2 = _make_camera("cam-2", zone="corridor_a")
    cam3 = _make_camera("cam-3", zone="parking_lot", disjoint_from=["corridor_a"])
    rec1 = _make_recording("rec-1", camera_id="cam-1")
    rec2 = _make_recording("rec-2", camera_id="cam-2")
    rec3 = _make_recording("rec-3", camera_id="cam-3")

    # Clearly disjoint time within candidate window: [10, 12] vs [20, 22], U_total=1.0 -> delta_overlap=-8.0 < -1.0
    e1 = _make_event("e1", "rec-1", start_time=10.0, end_time=12.0, time_uncertainty=0.5)
    e2 = _make_event("e2", "rec-2", start_time=20.0, end_time=22.0, time_uncertainty=0.5)
    # Simultaneous in disjoint spatial zone -> UNSUPPORTED with SPATIAL_COVERAGE CONTRADICTING
    e3 = _make_event("e3", "rec-3", start_time=10.0, end_time=12.0, time_uncertainty=0.0)

    service = EventAssociationService()
    results = service.evaluate_all(
        AssociationContext(
            "proj-1",
            [e1, e2, e3],
            {"rec-1": rec1, "rec-2": rec2, "rec-3": rec3},
            {"cam-1": cam1, "cam-2": cam2, "cam-3": cam3},
            {"sg-1": sg},
        ),
        evaluated_at=TS,
    )

    rel_time = _find_rel(results, "e1", "e2", RelationType.SAME_INCIDENT)
    assert rel_time is not None
    assert rel_time.relation.relation_status == RelationStatus.UNSUPPORTED
    assert any(
        ev.evidence_type == EvidenceType.TEMPORAL and ev.evidence_role == EvidenceRole.CONTRADICTING
        for ev in rel_time.evidence
    )

    rel_space = _find_rel(results, "e1", "e3", RelationType.SAME_INCIDENT)
    assert rel_space is not None
    assert rel_space.relation.relation_status == RelationStatus.UNSUPPORTED
    assert any(
        ev.evidence_type == EvidenceType.SPATIAL_COVERAGE and ev.evidence_role == EvidenceRole.CONTRADICTING
        for ev in rel_space.evidence
    )


def test_temp_overlap_temp_before_and_context_related_all_three_states() -> None:
    sg = SynchronizationGroup("sg-1", "proj-1", "Main", "NTP", "clock", SyncStatus.SYNCHRONIZED)
    rec1 = _make_recording("rec-1")
    # Same recording for exact control over TEMP_OVERLAP, TEMP_BEFORE, CONTEXT_RELATED
    # e1: [10, 15], eps=0.5
    # e2: [12, 18], eps=0.5 -> overlap=3.0 > U_total=1.0 (TEMP_OVERLAP SUPPORTED, TEMP_BEFORE UNSUPPORTED)
    # e3: [15.5, 20], eps=0.5 -> gap(e1->e3)=0.5 <= U_total=1.0 (TEMP_OVERLAP UNRESOLVED, TEMP_BEFORE UNRESOLVED)
    # e4: [22, 25], eps=0.5 -> gap(e1->e4)=7.0 > U_total=1.0 (TEMP_BEFORE SUPPORTED, TEMP_OVERLAP UNSUPPORTED)
    # e5: [140, 145], eps=0.5 -> gap(e1->e5)=125.0 > 120.0 + 1.0 (CONTEXT_RELATED UNSUPPORTED)
    # e6: [135, 140], eps=0.5 -> gap(e1->e6)=120.0 within 120 +/- 1.0 (CONTEXT_RELATED UNRESOLVED)
    e1 = _make_event("e1", "rec-1", event_type="fight", start_time=10.0, end_time=15.0, time_uncertainty=0.5)
    e2 = _make_event("e2", "rec-1", event_type="shouting", start_time=12.0, end_time=18.0, time_uncertainty=0.5)
    e3 = _make_event("e3", "rec-1", event_type="fall", start_time=15.5, end_time=20.0, time_uncertainty=0.5)
    e4 = _make_event("e4", "rec-1", event_type="running", start_time=22.0, end_time=25.0, time_uncertainty=0.5)
    e5 = _make_event("e5", "rec-1", event_type="loitering", start_time=140.0, end_time=145.0, time_uncertainty=0.5)
    e6 = _make_event("e6", "rec-1", event_type="loitering", start_time=135.0, end_time=140.0, time_uncertainty=0.5)

    service = EventAssociationService()
    results = service.evaluate_all(
        AssociationContext("proj-1", [e1, e2, e3, e4, e5, e6], {"rec-1": rec1}, {}, {"sg-1": sg}),
        evaluated_at=TS,
    )

    # TEMP_OVERLAP
    assert _find_rel(results, "e1", "e2", RelationType.TEMP_OVERLAP).relation.relation_status == RelationStatus.SUPPORTED
    assert _find_rel(results, "e1", "e3", RelationType.TEMP_OVERLAP).relation.relation_status == RelationStatus.UNRESOLVED
    assert _find_rel(results, "e1", "e4", RelationType.TEMP_OVERLAP).relation.relation_status == RelationStatus.UNSUPPORTED

    # TEMP_BEFORE (directional)
    assert _find_rel(results, "e1", "e4", RelationType.TEMP_BEFORE).relation.relation_status == RelationStatus.SUPPORTED
    assert _find_rel(results, "e1", "e3", RelationType.TEMP_BEFORE).relation.relation_status == RelationStatus.UNRESOLVED
    assert _find_rel(results, "e1", "e2", RelationType.TEMP_BEFORE).relation.relation_status == RelationStatus.UNSUPPORTED

    # CONTEXT_RELATED
    assert _find_rel(results, "e1", "e4", RelationType.CONTEXT_RELATED).relation.relation_status == RelationStatus.SUPPORTED
    assert _find_rel(results, "e1", "e6", RelationType.CONTEXT_RELATED).relation.relation_status == RelationStatus.UNRESOLVED
    assert _find_rel(results, "e1", "e5", RelationType.CONTEXT_RELATED).relation.relation_status == RelationStatus.UNSUPPORTED

    # Same-recording must NEVER emit SAME_INCIDENT
    assert not any(r.relation.relation_type == RelationType.SAME_INCIDENT for r in results)


def test_candidate_scope_canonical_ordering_and_no_transitivity() -> None:
    sg = SynchronizationGroup("sg-1", "proj-1", "Main", "NTP", "clock", SyncStatus.SYNCHRONIZED)
    cam1 = _make_camera("cam-1", zone="zone_a")
    cam2 = _make_camera("cam-2", zone="zone_a")
    cam3 = _make_camera("cam-3", zone="zone_a")
    rec1 = _make_recording("rec-1", camera_id="cam-1")
    rec2 = _make_recording("rec-2", camera_id="cam-2")
    rec3 = _make_recording("rec-3", camera_id="cam-3")

    # E1 [0, 15], E2 [10, 40], E3 [22, 30]:
    # TEMP_OVERLAP: (E1, E2) overlap 5s -> SUPPORTED; (E2, E3) overlap 8s -> SUPPORTED;
    # (E1, E3) gap 7s (<= 10s candidate window) -> UNSUPPORTED (no automatic transitivity!)
    # E_far [1000, 1010] -> completely outside candidate scope -> NO relation rows at all!
    e1 = _make_event("e3_id", "rec-1", start_time=0.0, end_time=15.0, time_uncertainty=0.0)
    e2 = _make_event("e1_id", "rec-2", start_time=10.0, end_time=40.0, time_uncertainty=0.0)
    e3 = _make_event("e2_id", "rec-3", start_time=22.0, end_time=30.0, time_uncertainty=0.0)
    e_far = _make_event("e9_far", "rec-2", start_time=1000.0, end_time=1010.0, time_uncertainty=0.0)

    service = EventAssociationService()
    results = service.evaluate_all(
        AssociationContext(
            "proj-1",
            [e1, e2, e3, e_far],
            {"rec-1": rec1, "rec-2": rec2, "rec-3": rec3},
            {"cam-1": cam1, "cam-2": cam2, "cam-3": cam3},
            {"sg-1": sg},
        ),
        evaluated_at=TS,
    )

    # Canonical ordering for symmetric types
    for item in results:
        r = item.relation
        if r.relation_type in {RelationType.SAME_INCIDENT, RelationType.CONTEXT_RELATED, RelationType.TEMP_OVERLAP}:
            assert r.source_event_id < r.target_event_id

    # Far event produces zero relations
    assert not any(
        "e9_far" in (r.relation.source_event_id, r.relation.target_event_id)
        for r in results
    )

    # No automatic transitivity
    assert _find_rel(results, "e1_id", "e3_id", RelationType.TEMP_OVERLAP).relation.relation_status == RelationStatus.SUPPORTED
    assert _find_rel(results, "e1_id", "e2_id", RelationType.TEMP_OVERLAP).relation.relation_status == RelationStatus.SUPPORTED
    assert _find_rel(results, "e2_id", "e3_id", RelationType.TEMP_OVERLAP).relation.relation_status == RelationStatus.UNSUPPORTED
    assert _find_rel(results, "e2_id", "e3_id", RelationType.SAME_INCIDENT).relation.relation_status == RelationStatus.UNSUPPORTED


def test_competing_candidate_incremental_parity_and_baseline_comparison() -> None:
    sg = SynchronizationGroup("sg-1", "proj-1", "Main", "NTP", "clock", SyncStatus.SYNCHRONIZED)
    cam1 = _make_camera("cam-1", zone="hall")
    cam2 = _make_camera("cam-2", zone="hall")
    cam3 = _make_camera("cam-3", zone="hall")
    rec1 = _make_recording("rec-1", camera_id="cam-1")
    rec2 = _make_recording("rec-2", camera_id="cam-2")
    rec3 = _make_recording("rec-3", camera_id="cam-3")

    e1 = _make_event("e1", "rec-1", start_time=10.0, end_time=20.0, time_uncertainty=0.0)
    e2 = _make_event("e2", "rec-2", start_time=12.0, end_time=22.0, time_uncertainty=0.0)
    # Batch 2 adds e3 on cam-3 overlapping e1 & e2 -> competing candidate!
    e3 = _make_event("e3", "rec-3", start_time=13.0, end_time=21.0, time_uncertainty=0.0)

    service = EventAssociationService(AssociationConfig(competition_margin_seconds=3.0))

    # Before e3: (e1, e2) is SUPPORTED
    ctx_before = AssociationContext(
        "proj-1",
        [e1, e2],
        {"rec-1": rec1, "rec-2": rec2},
        {"cam-1": cam1, "cam-2": cam2},
        {"sg-1": sg},
    )
    res_before = service.evaluate_all(ctx_before, evaluated_at=TS)
    assert _find_rel(res_before, "e1", "e2", RelationType.SAME_INCIDENT).relation.relation_status == RelationStatus.SUPPORTED

    # After e3: full recalculation vs incremental evaluate_for_events({"e1", "e2", "e3"})
    ctx_after = AssociationContext(
        "proj-1",
        [e1, e2, e3],
        {"rec-1": rec1, "rec-2": rec2, "rec-3": rec3},
        {"cam-1": cam1, "cam-2": cam2, "cam-3": cam3},
        {"sg-1": sg},
    )
    full_after = service.evaluate_all(ctx_after, evaluated_at=TS)
    inc_after = service.evaluate_for_events(ctx_after, {"e1"}, evaluated_at=TS)

    # Every pair touching e1 must match identically between evaluate_for_events and evaluate_all
    full_touching_e1 = {
        (r.relation.source_event_id, r.relation.target_event_id, r.relation.relation_type): (
            r.relation.relation_status,
            r.relation.evaluation_reason,
            [(ev.evidence_type, ev.evidence_role, ev.competing_event_id, ev.metric_value) for ev in r.evidence],
        )
        for r in full_after
        if "e1" in (r.relation.source_event_id, r.relation.target_event_id)
    }
    inc_map = {
        (r.relation.source_event_id, r.relation.target_event_id, r.relation.relation_type): (
            r.relation.relation_status,
            r.relation.evaluation_reason,
            [(ev.evidence_type, ev.evidence_role, ev.competing_event_id, ev.metric_value) for ev in r.evidence],
        )
        for r in inc_after
    }
    assert inc_map == full_touching_e1

    # (e1, e2) is now UNRESOLVED with COMPETING_CANDIDATE evidence pointing to e3
    rel_12 = _find_rel(full_after, "e1", "e2", RelationType.SAME_INCIDENT)
    assert rel_12 is not None
    assert rel_12.relation.relation_status == RelationStatus.UNRESOLVED
    assert any(
        ev.evidence_type == EvidenceType.COMPETING_CANDIDATE and ev.competing_event_id == "e3"
        for ev in rel_12.evidence
    )

    # BaselineMatcher on the exact same scenario blindly links all 3 pairs with no UNRESOLVED/evidence
    baseline = BaselineMatcher(BaselineConfig(temporal_window_seconds=10.0))
    baseline_links = baseline.match_context(ctx_after)
    assert len(baseline_links) == 3
    assert all(isinstance(link, BaselineLink) for link in baseline_links)
    assert {(l.source_event_id, l.target_event_id) for l in baseline_links} == {
        ("e1", "e2"),
        ("e1", "e3"),
        ("e2", "e3"),
    }


def test_association_layer_has_no_sqlite_or_data_imports() -> None:
    assoc_dir = Path(__file__).resolve().parents[1] / "src" / "association"
    py_files = sorted(assoc_dir.glob("*.py"))
    assert len(py_files) >= 5

    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] != "sqlite3", f"{py_file} imports {alias.name}"
                    assert not alias.name.startswith("src.data"), f"{py_file} imports {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] != "sqlite3", f"{py_file} imports {node.module}"
                assert not node.module.startswith("src.data"), f"{py_file} imports {node.module}"
