"""Internal shared orchestration helpers for RAVEL application services.

Provides context assembly, candidate-neighborhood expansion, recording analysis
persistence, and relation reconciliation so service classes never duplicate logic.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Optional, Sequence
from uuid import uuid4

from src.analysis.video_service import VideoAnalysisService
from src.association.config import AssociationConfig
from src.association.models import AssociationContext, EvaluatedRelation
from src.data.exceptions import ProjectIsolationError
from src.data.repository import ContextualMemoryRepository
from src.domain.enums import (
    ChangeSource,
    RecordingProcessingStatus,
    RelationStatus,
    RelationType,
)
from src.domain.models import (
    EventRecord,
    EventRelation,
    ProcessingRunRecording,
    RelationEvidence,
    VideoRecording,
)

_UNSET: Any = object()

_SYMMETRIC_RELATION_TYPES = frozenset(
    {
        RelationType.SAME_INCIDENT,
        RelationType.CONTEXT_RELATED,
        RelationType.TEMP_OVERLAP,
    }
)


def utc_now_str() -> str:
    """Return current UTC timestamp formatted as YYYY-MM-DDTHH:MM:SSZ."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def resolve_automated_timestamp(
    repository: ContextualMemoryRepository, project_id: str
) -> str:
    """Return a UTC timestamp >= wall-clock now and >= any prior project review.

    Prevents 1-second ISO-8601 timestamp collisions when automated updates
    immediately follow human reviews within the same second.
    """
    now_str = utc_now_str()
    reviews = repository.list_reviews(project_id=project_id)
    if not reviews:
        return now_str
    latest_review = max(r.reviewed_at for r in reviews)
    return max(now_str, latest_review)


def canonical_relation_key(
    source_event_id: str,
    target_event_id: str,
    relation_type: RelationType,
) -> tuple[str, str, RelationType]:
    """Return canonical endpoint key matching repository/schema symmetry rules."""
    if relation_type in _SYMMETRIC_RELATION_TYPES and source_event_id > target_event_id:
        return target_event_id, source_event_id, relation_type
    return source_event_id, target_event_id, relation_type


def _evidence_sort_key(ev: RelationEvidence) -> tuple[Any, ...]:
    """Total-order sort key distinguishing None from 0.0 without TypeErrors."""
    return (
        ev.evidence_type.value,
        ev.evidence_role.value,
        ev.source_recording_id or "",
        ev.ref_start_time is not None,
        ev.ref_start_time if ev.ref_start_time is not None else 0.0,
        ev.ref_end_time is not None,
        ev.ref_end_time if ev.ref_end_time is not None else 0.0,
        ev.ref_frame_number is not None,
        ev.ref_frame_number if ev.ref_frame_number is not None else -1,
        ev.competing_event_id or "",
        ev.metric_name or "",
        ev.metric_value is not None,
        ev.metric_value if ev.metric_value is not None else 0.0,
        ev.categorical_value or "",
    )


def evidence_signature(
    evidence_list: Sequence[RelationEvidence],
) -> tuple[tuple[Any, ...], ...]:
    """Return a deterministic value-based signature ignoring generated IDs."""
    return tuple(sorted(_evidence_sort_key(ev) for ev in evidence_list))


def build_association_context(
    repository: ContextualMemoryRepository,
    project_id: str,
) -> AssociationContext:
    """Build an in-memory AssociationContext snapshot for a single project."""
    repository.get_project(project_id)
    recordings = {
        rec.recording_id: rec for rec in repository.list_recordings(project_id)
    }
    cameras = {cam.camera_id: cam for cam in repository.list_cameras(project_id)}
    sync_groups = {
        sg.sync_group_id: sg for sg in repository.list_sync_groups(project_id)
    }
    events = repository.list_event_records(project_id=project_id)
    return AssociationContext(
        project_id=project_id,
        events=events,
        recordings=recordings,
        cameras=cameras,
        sync_groups=sync_groups,
    )


def resolve_project_recordings(
    repository: ContextualMemoryRepository,
    project_id: str,
    recording_ids: Sequence[str] | None,
) -> list[VideoRecording]:
    """Fetch target recordings and verify all belong to project_id."""
    repository.get_project(project_id)
    if recording_ids is None:
        return repository.list_recordings(project_id)

    unique_ids = list(dict.fromkeys(recording_ids))
    resolved: list[VideoRecording] = []
    for rec_id in unique_ids:
        rec = repository.get_recording(rec_id)
        if rec.project_id != project_id:
            raise ProjectIsolationError(
                f"Recording '{rec_id}' belongs to project '{rec.project_id}', "
                f"expected '{project_id}'."
            )
        resolved.append(rec)
    return resolved


def process_and_persist_recording(
    *,
    repository: ContextualMemoryRepository,
    video_service: VideoAnalysisService,
    processing_run_id: str,
    recording: VideoRecording,
) -> tuple[ProcessingRunRecording, list[str], Optional[str], bool]:
    """Analyze one recording with fault isolation and persist its detections/events.

    Returns ``(run_recording, created_event_ids, error_message, detector_invoked)``.
    """
    prr_started = utc_now_str()
    prr = ProcessingRunRecording(
        processing_run_recording_id=str(uuid4()),
        processing_run_id=processing_run_id,
        recording_id=recording.recording_id,
        processing_status=RecordingProcessingStatus.RUNNING,
        started_at=prr_started,
        completed_at=None,
        error_message=None,
    )
    repository.create_run_recording(prr)

    detector_invoked = False
    try:
        result = video_service.analyze_recording(
            recording_id=recording.recording_id,
            video_path=recording.file_path,
            processing_run_recording_id=prr.processing_run_recording_id,
        )
    except Exception as exc:  # noqa: BLE001 — isolate unexpected detector/video errors
        detector_invoked = True
        err_msg = f"Analysis failed for recording '{recording.recording_id}': {exc}"
        failed_prr = repository.update_run_recording_status(
            prr.processing_run_recording_id,
            RecordingProcessingStatus.FAILED,
            completed_at=utc_now_str(),
            error_message=err_msg,
        )
        return failed_prr, [], err_msg, detector_invoked

    if not result.is_valid:
        err_msg = (
            result.error_message
            or f"Invalid or unreadable recording '{recording.recording_id}'"
        )
        failed_prr = repository.update_run_recording_status(
            prr.processing_run_recording_id,
            RecordingProcessingStatus.FAILED,
            completed_at=utc_now_str(),
            error_message=err_msg,
        )
        return failed_prr, [], err_msg, False

    detector_invoked = True
    created_event_ids: list[str] = []
    try:
        with repository.transaction():
            for agg in result.aggregated_events:
                repository.create_event_record(
                    agg.event_record,
                    source=ChangeSource.AUTOMATED,
                    reason=f"Automated detection in run {processing_run_id}",
                )
                created_event_ids.append(agg.event_record.event_id)

            if result.detections:
                repository.bulk_create_event_detections(result.detections)

            completed_prr = repository.update_run_recording_status(
                prr.processing_run_recording_id,
                RecordingProcessingStatus.COMPLETED,
                completed_at=utc_now_str(),
                error_message=None,
            )
    except Exception as exc:  # noqa: BLE001 — isolate persistence failures per recording
        err_msg = (
            f"Persistence failed for recording '{recording.recording_id}': {exc}"
        )
        failed_prr = repository.update_run_recording_status(
            prr.processing_run_recording_id,
            RecordingProcessingStatus.FAILED,
            completed_at=utc_now_str(),
            error_message=err_msg,
        )
        return failed_prr, [], err_msg, detector_invoked

    return completed_prr, created_event_ids, None, detector_invoked


def expand_affected_event_neighborhood(
    repository: ContextualMemoryRepository,
    context: AssociationContext,
    seed_event_ids: set[str],
    config: AssociationConfig,
) -> set[str]:
    """Expand seed events to include neighbors affected via competing-candidate checks.

    Any pair (X, Y) whose evaluation can change when seed events are added or
    modified either directly touches a seed event or has a seed event as a
    current/former COMPETING_CANDIDATE (which requires X or Y to align with the
    seed event within ``competition_margin_seconds`` or appear alongside the
    seed event in stored COMPETING_CANDIDATE evidence).
    """
    if not seed_event_ids:
        return set()

    affected = set(seed_event_ids)

    # 1. Include endpoints of existing SAME_INCIDENT relations that previously cited
    #    any seed event as a competing candidate.
    for rel in repository.list_relations(context.project_id):
        if (
            rel.relation_type == RelationType.SAME_INCIDENT
            and rel.relation_status == RelationStatus.UNRESOLVED
        ):
            evidences = repository.get_relation_evidence(rel.relation_id)
            if any(ev.competing_event_id in seed_event_ids for ev in evidences):
                affected.add(rel.source_event_id)
                affected.add(rel.target_event_id)

    # 2. Include existing events that currently align with a seed event within
    #    competition_margin_seconds so newly introduced/updated competing candidates
    #    trigger re-evaluation of pairs touching those neighbors.
    events_by_id = {ev.event_id: ev for ev in context.events}
    seed_events = [events_by_id[eid] for eid in seed_event_ids if eid in events_by_id]

    for seed in seed_events:
        rec_seed = context.recordings.get(seed.recording_id)
        if (
            rec_seed is None
            or rec_seed.sync_group_id is None
            or rec_seed.sync_group_id not in context.sync_groups
            or rec_seed.time_offset_seconds is None
        ):
            continue

        seed_start = seed.start_time + rec_seed.time_offset_seconds
        seed_end = seed.end_time + rec_seed.time_offset_seconds

        for other in context.events:
            if other.event_id in affected:
                continue
            if other.event_type != seed.event_type:
                continue
            if other.recording_id == seed.recording_id:
                continue

            rec_other = context.recordings.get(other.recording_id)
            if (
                rec_other is None
                or rec_other.sync_group_id != rec_seed.sync_group_id
                or rec_other.time_offset_seconds is None
            ):
                continue

            other_start = other.start_time + rec_other.time_offset_seconds
            other_end = other.end_time + rec_other.time_offset_seconds
            delta_overlap = min(seed_end, other_end) - max(seed_start, other_start)
            if delta_overlap >= -config.competition_margin_seconds:
                affected.add(other.event_id)

    return affected


def _recordings_have_valid_sync(
    event_a_id: str,
    event_b_id: str,
    context: AssociationContext,
) -> bool:
    events_by_id = {ev.event_id: ev for ev in context.events}
    ev_a = events_by_id.get(event_a_id)
    ev_b = events_by_id.get(event_b_id)
    if ev_a is None or ev_b is None:
        return False
    if ev_a.recording_id == ev_b.recording_id:
        return True
    rec_a = context.recordings.get(ev_a.recording_id)
    rec_b = context.recordings.get(ev_b.recording_id)
    return (
        rec_a is not None
        and rec_b is not None
        and rec_a.sync_group_id is not None
        and rec_a.sync_group_id == rec_b.sync_group_id
        and rec_a.sync_group_id in context.sync_groups
        and rec_a.time_offset_seconds is not None
        and rec_b.time_offset_seconds is not None
    )


def reconcile_evaluated_relations(
    *,
    repository: ContextualMemoryRepository,
    context: AssociationContext,
    evaluated_relations: Sequence[EvaluatedRelation],
    evaluated_event_scope: Optional[set[str]],
    timestamp: str,
    change_reason: str,
) -> tuple[int, int]:
    """Persist new relations and update changed existing relations in-place.

    If a previously stored relation inside ``evaluated_event_scope`` is no longer
    returned by ``EventAssociationService`` (e.g., an offset shift moved the pair
    outside the candidate window), ``ON DELETE RESTRICT`` on ``change_record`` and
    ``review_decision`` forbids deleting the row. Instead, it is transitioned
    in-place to ``UNSUPPORTED`` (or ``UNRESOLVED`` for ``TEMP_BEFORE`` when sync
    basis was removed), preserving full audit integrity and review independence.
    """
    evaluated_by_key: dict[tuple[str, str, RelationType], EvaluatedRelation] = {}
    for item in evaluated_relations:
        rel = item.relation
        key = canonical_relation_key(
            rel.source_event_id, rel.target_event_id, rel.relation_type
        )
        evaluated_by_key[key] = item

    all_existing = repository.list_relations(context.project_id)
    existing_in_scope: dict[tuple[str, str, RelationType], EventRelation] = {}
    for rel in all_existing:
        if evaluated_event_scope is None or (
            rel.source_event_id in evaluated_event_scope
            or rel.target_event_id in evaluated_event_scope
        ):
            key = canonical_relation_key(
                rel.source_event_id, rel.target_event_id, rel.relation_type
            )
            existing_in_scope[key] = rel

    created_count = 0
    updated_count = 0

    with repository.transaction():
        for key, evaluated in evaluated_by_key.items():
            existing = existing_in_scope.get(key)
            if existing is None:
                repository.create_relation_with_evidence(
                    evaluated.relation,
                    evaluated.evidence,
                    source=ChangeSource.AUTOMATED,
                    reason=change_reason,
                )
                created_count += 1
                continue

            old_evidence = repository.get_relation_evidence(existing.relation_id)
            if (
                existing.relation_status != evaluated.relation.relation_status
                or existing.evaluation_reason != evaluated.relation.evaluation_reason
                or evidence_signature(old_evidence)
                != evidence_signature(evaluated.evidence)
            ):
                normalized_evidence = [
                    replace(ev, relation_id=existing.relation_id)
                    for ev in evaluated.evidence
                ]
                repository.update_relation_in_place(
                    relation_id=existing.relation_id,
                    new_status=evaluated.relation.relation_status,
                    new_reason=evaluated.relation.evaluation_reason,
                    new_evidence_list=normalized_evidence,
                    source=ChangeSource.AUTOMATED,
                    change_reason=change_reason,
                    updated_at=timestamp,
                )
                updated_count += 1

        # Handle existing relations in scope that fell out of candidate scope.
        for key, existing in existing_in_scope.items():
            if key in evaluated_by_key:
                continue

            if (
                existing.relation_type == RelationType.TEMP_BEFORE
                and not _recordings_have_valid_sync(
                    existing.source_event_id, existing.target_event_id, context
                )
            ):
                fallback_status = RelationStatus.UNRESOLVED
                fallback_reason = (
                    "Synchronization basis removed or incomplete; TEMP_BEFORE "
                    "moved outside active candidate scope."
                )
            else:
                fallback_status = RelationStatus.UNSUPPORTED
                fallback_reason = (
                    "Pair moved outside candidate window after metadata update; "
                    "no longer supported."
                )

            old_evidence = repository.get_relation_evidence(existing.relation_id)
            if (
                existing.relation_status != fallback_status
                or existing.evaluation_reason != fallback_reason
                or len(old_evidence) > 0
            ):
                repository.update_relation_in_place(
                    relation_id=existing.relation_id,
                    new_status=fallback_status,
                    new_reason=fallback_reason,
                    new_evidence_list=[],
                    source=ChangeSource.AUTOMATED,
                    change_reason=change_reason,
                    updated_at=timestamp,
                )
                updated_count += 1

    return created_count, updated_count
