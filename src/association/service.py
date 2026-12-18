"""Uncertainty-aware pairwise contextual association service.

This module operates purely in memory and never imports sqlite3 or src.data.
Pairwise evaluation only: never auto-merges events into transitive clusters.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
import json
from typing import Sequence
from uuid import uuid4

from src.association.config import AssociationConfig
from src.association.models import AssociationContext, EvaluatedRelation
from src.domain.enums import (
    EvidenceRole,
    EvidenceType,
    RelationStatus,
    RelationType,
)
from src.domain.models import (
    Camera,
    EventRecord,
    EventRelation,
    RelationEvidence,
    VideoRecording,
)


class SpatialCoverageClass(str, Enum):
    """Classified spatial relationship between two camera views."""

    OVERLAPPING = "OVERLAPPING"
    DISJOINT = "DISJOINT"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class _ParsedCoverage:
    zone: str | None
    overlaps_with: frozenset[str]
    disjoint_from: frozenset[str]


@dataclass(frozen=True)
class PairAlignment:
    sync_valid: bool
    same_recording: bool
    start_a: float | None
    end_a: float | None
    start_b: float | None
    end_b: float | None
    u_sync: float | None
    u_total: float | None
    delta_overlap: float | None
    gap_ab: float | None
    sync_group_id: str | None
    sync_reason: str


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_coverage_info(camera: Camera | None) -> _ParsedCoverage:
    if camera is None:
        return _ParsedCoverage(zone=None, overlaps_with=frozenset(), disjoint_from=frozenset())

    raw = (camera.coverage_info or "").strip()
    if not raw:
        return _ParsedCoverage(zone=None, overlaps_with=frozenset(), disjoint_from=frozenset())

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return _ParsedCoverage(zone=raw, overlaps_with=frozenset(), disjoint_from=frozenset())

    if isinstance(parsed, dict):
        zone_raw = parsed.get("zone")
        zone = str(zone_raw).strip() if zone_raw is not None and str(zone_raw).strip() else None
        overlaps = frozenset(
            str(item).strip()
            for item in (parsed.get("overlaps_with") or [])
            if str(item).strip()
        )
        disjoint = frozenset(
            str(item).strip()
            for item in (parsed.get("disjoint_from") or [])
            if str(item).strip()
        )
        return _ParsedCoverage(zone=zone, overlaps_with=overlaps, disjoint_from=disjoint)

    if isinstance(parsed, str):
        zone = parsed.strip() or None
        return _ParsedCoverage(zone=zone, overlaps_with=frozenset(), disjoint_from=frozenset())

    return _ParsedCoverage(zone=None, overlaps_with=frozenset(), disjoint_from=frozenset())


def _classify_spatial_coverage(
    rec_a: VideoRecording | None,
    rec_b: VideoRecording | None,
    cameras: dict[str, Camera],
) -> tuple[SpatialCoverageClass, str]:
    if rec_a is not None and rec_b is not None and rec_a.recording_id == rec_b.recording_id:
        return SpatialCoverageClass.OVERLAPPING, "Same recording/camera view"

    cam_a = cameras.get(rec_a.camera_id) if rec_a and rec_a.camera_id else None
    cam_b = cameras.get(rec_b.camera_id) if rec_b and rec_b.camera_id else None

    if cam_a is None or cam_b is None:
        return SpatialCoverageClass.UNKNOWN, "Missing camera metadata for one or both recordings"

    if cam_a.camera_id == cam_b.camera_id:
        return SpatialCoverageClass.OVERLAPPING, f"Same camera '{cam_a.camera_id}'"

    cov_a = _parse_coverage_info(cam_a)
    cov_b = _parse_coverage_info(cam_b)

    if (
        (cov_b.zone and cov_b.zone in cov_a.disjoint_from)
        or (cov_a.zone and cov_a.zone in cov_b.disjoint_from)
        or (cam_b.camera_id in cov_a.disjoint_from)
        or (cam_a.camera_id in cov_b.disjoint_from)
    ):
        return (
            SpatialCoverageClass.DISJOINT,
            f"Cameras '{cam_a.camera_name}' and '{cam_b.camera_name}' are explicitly disjoint",
        )

    if (
        (cov_b.zone and cov_b.zone in cov_a.overlaps_with)
        or (cov_a.zone and cov_a.zone in cov_b.overlaps_with)
        or (cam_b.camera_id in cov_a.overlaps_with)
        or (cam_a.camera_id in cov_b.overlaps_with)
    ):
        return (
            SpatialCoverageClass.OVERLAPPING,
            f"Cameras '{cam_a.camera_name}' and '{cam_b.camera_name}' have declared overlapping coverage",
        )

    if cov_a.zone is not None and cov_b.zone is not None:
        if cov_a.zone == cov_b.zone:
            return (
                SpatialCoverageClass.OVERLAPPING,
                f"Both cameras share documented zone '{cov_a.zone}'",
            )
        return (
            SpatialCoverageClass.DISJOINT,
            f"Cameras cover distinct documented zones ('{cov_a.zone}' vs '{cov_b.zone}')",
        )

    return SpatialCoverageClass.UNKNOWN, "Undocumented spatial coverage_info for one or both cameras"


def align_pair(
    event_a: EventRecord,
    event_b: EventRecord,
    context: AssociationContext,
) -> PairAlignment:
    rec_a = context.recordings.get(event_a.recording_id)
    rec_b = context.recordings.get(event_b.recording_id)

    if event_a.recording_id == event_b.recording_id:
        start_a, end_a = event_a.start_time, event_a.end_time
        start_b, end_b = event_b.start_time, event_b.end_time
        u_sync: float | None = 0.0
        u_total: float | None = (
            event_a.time_uncertainty + event_b.time_uncertainty + u_sync
            if event_a.time_uncertainty is not None
            and event_b.time_uncertainty is not None
            else None
        )
        delta_overlap = min(end_a, end_b) - max(start_a, start_b)
        gap_ab = start_b - end_a
        return PairAlignment(
            sync_valid=True,
            same_recording=True,
            start_a=start_a,
            end_a=end_a,
            start_b=start_b,
            end_b=end_b,
            u_sync=u_sync,
            u_total=u_total,
            delta_overlap=delta_overlap,
            gap_ab=gap_ab,
            sync_group_id=rec_a.sync_group_id if rec_a else None,
            sync_reason="Same recording (local time basis, u_sync=0.0s)",
        )

    if (
        rec_a is None
        or rec_b is None
        or rec_a.sync_group_id is None
        or rec_a.sync_group_id != rec_b.sync_group_id
        or rec_a.sync_group_id not in context.sync_groups
        or rec_a.time_offset_seconds is None
        or rec_b.time_offset_seconds is None
    ):
        return PairAlignment(
            sync_valid=False,
            same_recording=False,
            start_a=None,
            end_a=None,
            start_b=None,
            end_b=None,
            u_sync=None,
            u_total=None,
            delta_overlap=None,
            gap_ab=None,
            sync_group_id=None,
            sync_reason="Missing shared synchronization_group or documented time_offset_seconds",
        )

    start_a = event_a.start_time + rec_a.time_offset_seconds
    end_a = event_a.end_time + rec_a.time_offset_seconds
    start_b = event_b.start_time + rec_b.time_offset_seconds
    end_b = event_b.end_time + rec_b.time_offset_seconds

    if (
        rec_a.offset_uncertainty_seconds is not None
        and rec_b.offset_uncertainty_seconds is not None
    ):
        u_sync = rec_a.offset_uncertainty_seconds + rec_b.offset_uncertainty_seconds
    else:
        u_sync = None

    if (
        u_sync is not None
        and event_a.time_uncertainty is not None
        and event_b.time_uncertainty is not None
    ):
        u_total = event_a.time_uncertainty + event_b.time_uncertainty + u_sync
    else:
        u_total = None

    delta_overlap = min(end_a, end_b) - max(start_a, start_b)
    gap_ab = start_b - end_a
    sync_group = context.sync_groups[rec_a.sync_group_id]

    return PairAlignment(
        sync_valid=True,
        same_recording=False,
        start_a=start_a,
        end_a=end_a,
        start_b=start_b,
        end_b=end_b,
        u_sync=u_sync,
        u_total=u_total,
        delta_overlap=delta_overlap,
        gap_ab=gap_ab,
        sync_group_id=sync_group.sync_group_id,
        sync_reason=(
            f"Shared sync_group '{sync_group.group_name}' "
            f"({sync_group.sync_status.value}, u_sync={u_sync})"
        ),
    )


class EventAssociationService:
    """In-memory contextual association engine implementing SPEC.md Sections 6 & 7."""

    def __init__(self, config: AssociationConfig | None = None) -> None:
        self._config = config or AssociationConfig()

    @property
    def config(self) -> AssociationConfig:
        return self._config

    def evaluate_all(
        self,
        context: AssociationContext,
        evaluated_at: str | None = None,
    ) -> list[EvaluatedRelation]:
        """Evaluate all candidate pairwise relations in the project context."""
        self._validate_project_isolation(context)
        timestamp = evaluated_at or _utc_now_iso()
        events = sorted(context.events, key=lambda e: e.event_id)
        return self._evaluate_pairs(context, events, affected_event_ids=None, timestamp=timestamp)

    def evaluate_for_events(
        self,
        context: AssociationContext,
        affected_event_ids: set[str],
        evaluated_at: str | None = None,
    ) -> list[EvaluatedRelation]:
        """Evaluate all candidate pairs touching affected_event_ids with full-context parity."""
        self._validate_project_isolation(context)
        if not affected_event_ids:
            return []
        timestamp = evaluated_at or _utc_now_iso()
        events = sorted(context.events, key=lambda e: e.event_id)
        return self._evaluate_pairs(
            context,
            events,
            affected_event_ids=affected_event_ids,
            timestamp=timestamp,
        )

    def _validate_project_isolation(self, context: AssociationContext) -> None:
        for rec in context.recordings.values():
            if rec.project_id != context.project_id:
                raise ValueError(
                    f"Recording '{rec.recording_id}' belongs to project '{rec.project_id}', "
                    f"expected '{context.project_id}'"
                )
        for cam in context.cameras.values():
            if cam.project_id != context.project_id:
                raise ValueError(
                    f"Camera '{cam.camera_id}' belongs to project '{cam.project_id}', "
                    f"expected '{context.project_id}'"
                )
        for sg in context.sync_groups.values():
            if sg.project_id != context.project_id:
                raise ValueError(
                    f"Sync group '{sg.sync_group_id}' belongs to project '{sg.project_id}', "
                    f"expected '{context.project_id}'"
                )

    def _evaluate_pairs(
        self,
        context: AssociationContext,
        sorted_events: Sequence[EventRecord],
        affected_event_ids: set[str] | None,
        timestamp: str,
    ) -> list[EvaluatedRelation]:
        results: list[EvaluatedRelation] = []
        n = len(sorted_events)

        for i in range(n):
            e_a = sorted_events[i]
            for j in range(i + 1, n):
                e_b = sorted_events[j]
                # sorted_events is sorted by event_id, so e_a.event_id < e_b.event_id.
                if (
                    affected_event_ids is not None
                    and e_a.event_id not in affected_event_ids
                    and e_b.event_id not in affected_event_ids
                ):
                    continue

                alignment = align_pair(e_a, e_b, context)

                same_inc = self._evaluate_same_incident(
                    e_a, e_b, alignment, context, sorted_events, timestamp
                )
                if same_inc is not None:
                    results.append(same_inc)

                temp_ov = self._evaluate_temp_overlap(
                    e_a, e_b, alignment, timestamp
                )
                if temp_ov is not None:
                    results.append(temp_ov)

                ctx_rel = self._evaluate_context_related(
                    e_a, e_b, alignment, timestamp
                )
                if ctx_rel is not None:
                    results.append(ctx_rel)

                # Directional TEMP_BEFORE in both directions
                tb_ab = self._evaluate_temp_before(
                    e_a, e_b, alignment, reverse=False, timestamp=timestamp
                )
                if tb_ab is not None:
                    results.append(tb_ab)

                tb_ba = self._evaluate_temp_before(
                    e_b, e_a, alignment, reverse=True, timestamp=timestamp
                )
                if tb_ba is not None:
                    results.append(tb_ba)

        return results

    def _evaluate_same_incident(
        self,
        src: EventRecord,
        tgt: EventRecord,
        alignment: PairAlignment,
        context: AssociationContext,
        all_events: Sequence[EventRecord],
        timestamp: str,
    ) -> EvaluatedRelation | None:
        if src.recording_id == tgt.recording_id or src.event_type != tgt.event_type:
            return None

        if alignment.sync_valid:
            assert alignment.delta_overlap is not None
            if -alignment.delta_overlap > self._config.same_incident_candidate_window_seconds:
                return None

        relation_id = str(uuid4())
        evidence: list[RelationEvidence] = []

        rec_src = context.recordings.get(src.recording_id)
        rec_tgt = context.recordings.get(tgt.recording_id)
        spatial_class, spatial_reason = _classify_spatial_coverage(
            rec_src, rec_tgt, context.cameras
        )

        # Missing synchronization basis -> UNRESOLVED
        if not alignment.sync_valid:
            evidence.append(
                RelationEvidence(
                    evidence_id=str(uuid4()),
                    relation_id=relation_id,
                    evidence_type=EvidenceType.SYNC_STATE,
                    evidence_role=EvidenceRole.NEUTRAL,
                    categorical_value="MISSING_SYNC",
                )
            )
            return self._build_result(
                relation_id=relation_id,
                src=src,
                tgt=tgt,
                relation_type=RelationType.SAME_INCIDENT,
                status=RelationStatus.UNRESOLVED,
                reason=f"Cannot verify SAME_INCIDENT: {alignment.sync_reason}.",
                evidence=evidence,
                timestamp=timestamp,
            )

        assert alignment.delta_overlap is not None
        delta_overlap = alignment.delta_overlap
        u_total = alignment.u_total

        evidence.append(
            RelationEvidence(
                evidence_id=str(uuid4()),
                relation_id=relation_id,
                evidence_type=EvidenceType.SYNC_STATE,
                evidence_role=EvidenceRole.SUPPORTING
                if alignment.u_sync is not None
                else EvidenceRole.NEUTRAL,
                metric_name="u_sync_seconds",
                metric_value=alignment.u_sync,
                categorical_value=alignment.sync_group_id,
            )
        )

        # Unknown total uncertainty -> UNRESOLVED
        if u_total is None:
            evidence.append(
                RelationEvidence(
                    evidence_id=str(uuid4()),
                    relation_id=relation_id,
                    evidence_type=EvidenceType.TEMPORAL,
                    evidence_role=EvidenceRole.NEUTRAL,
                    metric_name="delta_overlap_seconds",
                    metric_value=delta_overlap,
                    categorical_value="UNKNOWN_UNCERTAINTY",
                )
            )
            evidence.append(
                RelationEvidence(
                    evidence_id=str(uuid4()),
                    relation_id=relation_id,
                    evidence_type=EvidenceType.SPATIAL_COVERAGE,
                    evidence_role=EvidenceRole.NEUTRAL
                    if spatial_class == SpatialCoverageClass.UNKNOWN
                    else (
                        EvidenceRole.SUPPORTING
                        if spatial_class == SpatialCoverageClass.OVERLAPPING
                        else EvidenceRole.CONTRADICTING
                    ),
                    categorical_value=spatial_class.value,
                )
            )
            return self._build_result(
                relation_id=relation_id,
                src=src,
                tgt=tgt,
                relation_type=RelationType.SAME_INCIDENT,
                status=RelationStatus.UNRESOLVED,
                reason=(
                    f"Unknown total uncertainty U_total (delta_overlap={delta_overlap:.3f}s; "
                    f"cannot rule out boundary ambiguity)."
                ),
                evidence=evidence,
                timestamp=timestamp,
            )

        # Clearly disjoint time outside U_total -> UNSUPPORTED
        if delta_overlap < -u_total:
            evidence.append(
                RelationEvidence(
                    evidence_id=str(uuid4()),
                    relation_id=relation_id,
                    evidence_type=EvidenceType.TEMPORAL,
                    evidence_role=EvidenceRole.CONTRADICTING,
                    metric_name="delta_overlap_seconds",
                    metric_value=delta_overlap,
                )
            )
            return self._build_result(
                relation_id=relation_id,
                src=src,
                tgt=tgt,
                relation_type=RelationType.SAME_INCIDENT,
                status=RelationStatus.UNSUPPORTED,
                reason=(
                    f"Aligned intervals are clearly disjoint outside U_total "
                    f"(delta_overlap={delta_overlap:.3f}s < -U_total=-{u_total:.3f}s)."
                ),
                evidence=evidence,
                timestamp=timestamp,
            )

        # Documented disjoint spatial coverage incompatible with overlapping/near-simultaneous timing -> UNSUPPORTED
        if spatial_class == SpatialCoverageClass.DISJOINT:
            gap = max(0.0, -delta_overlap)
            if delta_overlap >= -u_total and gap <= self._config.max_cross_zone_travel_seconds:
                evidence.append(
                    RelationEvidence(
                        evidence_id=str(uuid4()),
                        relation_id=relation_id,
                        evidence_type=EvidenceType.SPATIAL_COVERAGE,
                        evidence_role=EvidenceRole.CONTRADICTING,
                        categorical_value=SpatialCoverageClass.DISJOINT.value,
                    )
                )
                return self._build_result(
                    relation_id=relation_id,
                    src=src,
                    tgt=tgt,
                    relation_type=RelationType.SAME_INCIDENT,
                    status=RelationStatus.UNSUPPORTED,
                    reason=(
                        f"Incompatible spatial coverage for simultaneous/near-simultaneous events: "
                        f"{spatial_reason}."
                    ),
                    evidence=evidence,
                    timestamp=timestamp,
                )

        # Unknown spatial coverage -> UNRESOLVED
        if spatial_class == SpatialCoverageClass.UNKNOWN:
            evidence.append(
                RelationEvidence(
                    evidence_id=str(uuid4()),
                    relation_id=relation_id,
                    evidence_type=EvidenceType.TEMPORAL,
                    evidence_role=EvidenceRole.SUPPORTING
                    if delta_overlap > u_total
                    else EvidenceRole.NEUTRAL,
                    metric_name="delta_overlap_seconds",
                    metric_value=delta_overlap,
                )
            )
            evidence.append(
                RelationEvidence(
                    evidence_id=str(uuid4()),
                    relation_id=relation_id,
                    evidence_type=EvidenceType.SPATIAL_COVERAGE,
                    evidence_role=EvidenceRole.NEUTRAL,
                    categorical_value=SpatialCoverageClass.UNKNOWN.value,
                )
            )
            return self._build_result(
                relation_id=relation_id,
                src=src,
                tgt=tgt,
                relation_type=RelationType.SAME_INCIDENT,
                status=RelationStatus.UNRESOLVED,
                reason=f"Cannot verify SAME_INCIDENT: {spatial_reason}.",
                evidence=evidence,
                timestamp=timestamp,
            )

        # Boundary inside U_total -> UNRESOLVED
        if delta_overlap <= u_total:
            evidence.append(
                RelationEvidence(
                    evidence_id=str(uuid4()),
                    relation_id=relation_id,
                    evidence_type=EvidenceType.TEMPORAL,
                    evidence_role=EvidenceRole.NEUTRAL,
                    metric_name="delta_overlap_seconds",
                    metric_value=delta_overlap,
                )
            )
            evidence.append(
                RelationEvidence(
                    evidence_id=str(uuid4()),
                    relation_id=relation_id,
                    evidence_type=EvidenceType.SPATIAL_COVERAGE,
                    evidence_role=EvidenceRole.SUPPORTING,
                    categorical_value=spatial_class.value,
                )
            )
            return self._build_result(
                relation_id=relation_id,
                src=src,
                tgt=tgt,
                relation_type=RelationType.SAME_INCIDENT,
                status=RelationStatus.UNRESOLVED,
                reason=(
                    f"Temporal overlap/gap falls within uncertainty margin U_total "
                    f"(delta_overlap={delta_overlap:.3f}s in [-{u_total:.3f}s, {u_total:.3f}s])."
                ),
                evidence=evidence,
                timestamp=timestamp,
            )

        # delta_overlap > u_total and spatial_class == OVERLAPPING -> check competing candidates
        evidence.append(
            RelationEvidence(
                evidence_id=str(uuid4()),
                relation_id=relation_id,
                evidence_type=EvidenceType.TEMPORAL,
                evidence_role=EvidenceRole.SUPPORTING,
                metric_name="delta_overlap_seconds",
                metric_value=delta_overlap,
            )
        )
        evidence.append(
            RelationEvidence(
                evidence_id=str(uuid4()),
                relation_id=relation_id,
                evidence_type=EvidenceType.SPATIAL_COVERAGE,
                evidence_role=EvidenceRole.SUPPORTING,
                categorical_value=spatial_class.value,
            )
        )

        competitors = self._find_competing_candidates(
            src, tgt, delta_overlap, context, all_events
        )
        if competitors:
            for comp_event, comp_overlap in competitors:
                evidence.append(
                    RelationEvidence(
                        evidence_id=str(uuid4()),
                        relation_id=relation_id,
                        evidence_type=EvidenceType.COMPETING_CANDIDATE,
                        evidence_role=EvidenceRole.CONTRADICTING,
                        source_recording_id=comp_event.recording_id,
                        ref_start_time=comp_event.start_time,
                        ref_end_time=comp_event.end_time,
                        competing_event_id=comp_event.event_id,
                        metric_name="delta_overlap_seconds",
                        metric_value=comp_overlap,
                    )
                )
            comp_ids = ", ".join(c.event_id for c, _ in competitors)
            return self._build_result(
                relation_id=relation_id,
                src=src,
                tgt=tgt,
                relation_type=RelationType.SAME_INCIDENT,
                status=RelationStatus.UNRESOLVED,
                reason=(
                    f"Competing candidate(s) [{comp_ids}] within "
                    f"{self._config.competition_margin_seconds:.1f}s competition margin."
                ),
                evidence=evidence,
                timestamp=timestamp,
            )

        return self._build_result(
            relation_id=relation_id,
            src=src,
            tgt=tgt,
            relation_type=RelationType.SAME_INCIDENT,
            status=RelationStatus.SUPPORTED,
            reason=(
                f"Possible same incident, subject to review. Overlap delta={delta_overlap:.3f}s exceeds U_total={u_total:.3f}s "
                f"with overlapping spatial coverage and no competing candidates."
            ),
            evidence=evidence,
            timestamp=timestamp,
        )

    def _find_competing_candidates(
        self,
        src: EventRecord,
        tgt: EventRecord,
        pair_overlap: float,
        context: AssociationContext,
        all_events: Sequence[EventRecord],
    ) -> list[tuple[EventRecord, float]]:
        competitors: list[tuple[EventRecord, float]] = []
        seen_ids: set[str] = set()

        for anchor, partner in ((src, tgt), (tgt, src)):
            for cand in all_events:
                if cand.event_id in (src.event_id, tgt.event_id) or cand.event_id in seen_ids:
                    continue
                if cand.event_type != anchor.event_type:
                    continue
                if cand.recording_id == anchor.recording_id:
                    continue

                cand_align = align_pair(anchor, cand, context)
                if not cand_align.sync_valid or cand_align.delta_overlap is None:
                    continue

                rec_anchor = context.recordings.get(anchor.recording_id)
                rec_cand = context.recordings.get(cand.recording_id)
                spatial_cls, _ = _classify_spatial_coverage(
                    rec_anchor, rec_cand, context.cameras
                )
                if spatial_cls == SpatialCoverageClass.DISJOINT:
                    continue

                cand_overlap = cand_align.delta_overlap
                margin = self._config.competition_margin_seconds
                # Competes if it also overlaps compatibly or is within competition_margin_seconds
                if (
                    cand_overlap >= -margin
                    and (
                        cand_overlap > 0.0
                        or abs(pair_overlap - cand_overlap) <= margin
                    )
                ):
                    seen_ids.add(cand.event_id)
                    competitors.append((cand, cand_overlap))

        return competitors

    def _evaluate_temp_overlap(
        self,
        src: EventRecord,
        tgt: EventRecord,
        alignment: PairAlignment,
        timestamp: str,
    ) -> EvaluatedRelation | None:
        if alignment.sync_valid:
            assert alignment.delta_overlap is not None
            if -alignment.delta_overlap > self._config.temp_overlap_candidate_window_seconds:
                return None

        relation_id = str(uuid4())
        evidence: list[RelationEvidence] = []

        if not alignment.sync_valid:
            evidence.append(
                RelationEvidence(
                    evidence_id=str(uuid4()),
                    relation_id=relation_id,
                    evidence_type=EvidenceType.SYNC_STATE,
                    evidence_role=EvidenceRole.NEUTRAL,
                    categorical_value="MISSING_SYNC",
                )
            )
            return self._build_result(
                relation_id=relation_id,
                src=src,
                tgt=tgt,
                relation_type=RelationType.TEMP_OVERLAP,
                status=RelationStatus.UNRESOLVED,
                reason=f"Cannot verify TEMP_OVERLAP: {alignment.sync_reason}.",
                evidence=evidence,
                timestamp=timestamp,
            )

        assert alignment.delta_overlap is not None
        delta_overlap = alignment.delta_overlap
        u_total = alignment.u_total

        if u_total is None:
            evidence.append(
                RelationEvidence(
                    evidence_id=str(uuid4()),
                    relation_id=relation_id,
                    evidence_type=EvidenceType.TEMPORAL,
                    evidence_role=EvidenceRole.NEUTRAL,
                    metric_name="delta_overlap_seconds",
                    metric_value=delta_overlap,
                    categorical_value="UNKNOWN_UNCERTAINTY",
                )
            )
            return self._build_result(
                relation_id=relation_id,
                src=src,
                tgt=tgt,
                relation_type=RelationType.TEMP_OVERLAP,
                status=RelationStatus.UNRESOLVED,
                reason=(
                    f"Unknown total uncertainty U_total for TEMP_OVERLAP "
                    f"(delta_overlap={delta_overlap:.3f}s)."
                ),
                evidence=evidence,
                timestamp=timestamp,
            )

        if delta_overlap > u_total:
            status = RelationStatus.SUPPORTED
            role = EvidenceRole.SUPPORTING
            reason = f"Intervals overlap outside U_total (delta_overlap={delta_overlap:.3f}s > U_total={u_total:.3f}s)."
        elif delta_overlap < -u_total:
            status = RelationStatus.UNSUPPORTED
            role = EvidenceRole.CONTRADICTING
            reason = f"Intervals are disjoint outside U_total (delta_overlap={delta_overlap:.3f}s < -U_total=-{u_total:.3f}s)."
        else:
            status = RelationStatus.UNRESOLVED
            role = EvidenceRole.NEUTRAL
            reason = (
                f"Overlap/gap falls within uncertainty margin U_total "
                f"(delta_overlap={delta_overlap:.3f}s in [-{u_total:.3f}s, {u_total:.3f}s])."
            )

        evidence.append(
            RelationEvidence(
                evidence_id=str(uuid4()),
                relation_id=relation_id,
                evidence_type=EvidenceType.TEMPORAL,
                evidence_role=role,
                metric_name="delta_overlap_seconds",
                metric_value=delta_overlap,
            )
        )
        return self._build_result(
            relation_id=relation_id,
            src=src,
            tgt=tgt,
            relation_type=RelationType.TEMP_OVERLAP,
            status=status,
            reason=reason,
            evidence=evidence,
            timestamp=timestamp,
        )

    def _evaluate_temp_before(
        self,
        src: EventRecord,
        tgt: EventRecord,
        canonical_alignment: PairAlignment,
        *,
        reverse: bool,
        timestamp: str,
    ) -> EvaluatedRelation | None:
        if not canonical_alignment.sync_valid:
            return None

        assert canonical_alignment.start_a is not None
        assert canonical_alignment.end_a is not None
        assert canonical_alignment.start_b is not None
        assert canonical_alignment.end_b is not None

        if not reverse:
            gap = canonical_alignment.start_b - canonical_alignment.end_a
        else:
            gap = canonical_alignment.start_a - canonical_alignment.end_b

        if gap > self._config.temp_before_max_gap_seconds:
            return None
        if gap < -self._config.temp_overlap_candidate_window_seconds:
            return None

        relation_id = str(uuid4())
        u_total = canonical_alignment.u_total
        evidence: list[RelationEvidence] = []

        if u_total is None:
            evidence.append(
                RelationEvidence(
                    evidence_id=str(uuid4()),
                    relation_id=relation_id,
                    evidence_type=EvidenceType.TEMPORAL,
                    evidence_role=EvidenceRole.NEUTRAL,
                    metric_name="temporal_gap_seconds",
                    metric_value=gap,
                    categorical_value="UNKNOWN_UNCERTAINTY",
                )
            )
            return self._build_result(
                relation_id=relation_id,
                src=src,
                tgt=tgt,
                relation_type=RelationType.TEMP_BEFORE,
                status=RelationStatus.UNRESOLVED,
                reason=f"Unknown total uncertainty U_total for TEMP_BEFORE (gap={gap:.3f}s).",
                evidence=evidence,
                timestamp=timestamp,
            )

        if gap > u_total:
            status = RelationStatus.SUPPORTED
            role = EvidenceRole.SUPPORTING
            reason = f"Source precedes target outside U_total (gap={gap:.3f}s > U_total={u_total:.3f}s)."
        elif gap < -u_total:
            status = RelationStatus.UNSUPPORTED
            role = EvidenceRole.CONTRADICTING
            reason = f"Source does not precede target (gap={gap:.3f}s < -U_total=-{u_total:.3f}s)."
        else:
            status = RelationStatus.UNRESOLVED
            role = EvidenceRole.NEUTRAL
            reason = (
                f"Precedence gap falls within uncertainty margin U_total "
                f"(gap={gap:.3f}s in [-{u_total:.3f}s, {u_total:.3f}s])."
            )

        evidence.append(
            RelationEvidence(
                evidence_id=str(uuid4()),
                relation_id=relation_id,
                evidence_type=EvidenceType.TEMPORAL,
                evidence_role=role,
                metric_name="temporal_gap_seconds",
                metric_value=gap,
            )
        )
        return self._build_result(
            relation_id=relation_id,
            src=src,
            tgt=tgt,
            relation_type=RelationType.TEMP_BEFORE,
            status=status,
            reason=reason,
            evidence=evidence,
            timestamp=timestamp,
        )

    def _evaluate_context_related(
        self,
        src: EventRecord,
        tgt: EventRecord,
        alignment: PairAlignment,
        timestamp: str,
    ) -> EvaluatedRelation | None:
        max_gap = self._config.context_related_max_gap_seconds
        # Candidate scope allows up to 2x max_gap so near-threshold exclusions can be UNSUPPORTED
        # while far-apart pairs remain out of scope (no relation row).
        candidate_ceiling = max_gap * 2.0

        if alignment.sync_valid:
            assert alignment.delta_overlap is not None
            gap = max(0.0, -alignment.delta_overlap)
            if gap > candidate_ceiling:
                return None
        else:
            gap = None

        relation_id = str(uuid4())
        evidence: list[RelationEvidence] = []

        if not alignment.sync_valid:
            evidence.append(
                RelationEvidence(
                    evidence_id=str(uuid4()),
                    relation_id=relation_id,
                    evidence_type=EvidenceType.SYNC_STATE,
                    evidence_role=EvidenceRole.NEUTRAL,
                    categorical_value="MISSING_SYNC",
                )
            )
            return self._build_result(
                relation_id=relation_id,
                src=src,
                tgt=tgt,
                relation_type=RelationType.CONTEXT_RELATED,
                status=RelationStatus.UNRESOLVED,
                reason=f"Cannot verify CONTEXT_RELATED: {alignment.sync_reason}.",
                evidence=evidence,
                timestamp=timestamp,
            )

        assert gap is not None
        u_total = alignment.u_total

        if u_total is None:
            evidence.append(
                RelationEvidence(
                    evidence_id=str(uuid4()),
                    relation_id=relation_id,
                    evidence_type=EvidenceType.TEMPORAL,
                    evidence_role=EvidenceRole.NEUTRAL,
                    metric_name="temporal_gap_seconds",
                    metric_value=gap,
                    categorical_value="UNKNOWN_UNCERTAINTY",
                )
            )
            return self._build_result(
                relation_id=relation_id,
                src=src,
                tgt=tgt,
                relation_type=RelationType.CONTEXT_RELATED,
                status=RelationStatus.UNRESOLVED,
                reason=(
                    f"Unknown total uncertainty U_total for CONTEXT_RELATED "
                    f"(gap={gap:.3f}s, window={max_gap:.1f}s)."
                ),
                evidence=evidence,
                timestamp=timestamp,
            )

        if gap <= max_gap - u_total:
            status = RelationStatus.SUPPORTED
            role = EvidenceRole.SUPPORTING
            reason = (
                f"Events within contextual proximity window outside U_total "
                f"(gap={gap:.3f}s <= {max_gap:.1f}s - {u_total:.3f}s)."
            )
        elif gap > max_gap + u_total:
            status = RelationStatus.UNSUPPORTED
            role = EvidenceRole.CONTRADICTING
            reason = (
                f"Events exceed contextual proximity window outside U_total "
                f"(gap={gap:.3f}s > {max_gap:.1f}s + {u_total:.3f}s)."
            )
        else:
            status = RelationStatus.UNRESOLVED
            role = EvidenceRole.NEUTRAL
            reason = (
                f"Contextual proximity boundary falls within U_total "
                f"(gap={gap:.3f}s near {max_gap:.1f}s +/- {u_total:.3f}s)."
            )

        evidence.append(
            RelationEvidence(
                evidence_id=str(uuid4()),
                relation_id=relation_id,
                evidence_type=EvidenceType.TEMPORAL,
                evidence_role=role,
                metric_name="temporal_gap_seconds",
                metric_value=gap,
            )
        )
        return self._build_result(
            relation_id=relation_id,
            src=src,
            tgt=tgt,
            relation_type=RelationType.CONTEXT_RELATED,
            status=status,
            reason=reason,
            evidence=evidence,
            timestamp=timestamp,
        )

    @staticmethod
    def _build_result(
        *,
        relation_id: str,
        src: EventRecord,
        tgt: EventRecord,
        relation_type: RelationType,
        status: RelationStatus,
        reason: str,
        evidence: list[RelationEvidence],
        timestamp: str,
    ) -> EvaluatedRelation:
        relation = EventRelation(
            relation_id=relation_id,
            source_event_id=src.event_id,
            target_event_id=tgt.event_id,
            relation_type=relation_type,
            relation_status=status,
            evaluation_reason=reason,
            created_at=timestamp,
            updated_at=timestamp,
        )
        return EvaluatedRelation(relation=relation, evidence=evidence)
