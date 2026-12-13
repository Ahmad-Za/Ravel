"""Incremental update service supporting Path A (new videos) and Path B (metadata updates)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional, Sequence
from uuid import uuid4

from src.analysis.video_service import VideoAnalysisService
from src.association.service import EventAssociationService
from src.data.repository import ContextualMemoryRepository
from src.domain.enums import RunStatus, SyncStatus
from src.domain.models import (
    Camera,
    ProcessingRun,
    SynchronizationGroup,
    VideoRecording,
)
from src.services._shared import (
    _UNSET,
    build_association_context,
    expand_affected_event_neighborhood,
    process_and_persist_recording,
    reconcile_evaluated_relations,
    resolve_automated_timestamp,
    resolve_project_recordings,
    utc_now_str,
)
from src.services.exceptions import ServiceValidationError
from src.services.models import IncrementalUpdateSummary, NewRecordingSpec


class IncrementalUpdateService:
    """Orchestrates incremental Path A (new batch) and Path B (metadata) updates."""

    def __init__(
        self,
        repository: ContextualMemoryRepository,
        video_service: VideoAnalysisService,
        association_service: EventAssociationService,
    ) -> None:
        self._repo = repository
        self._video_service = video_service
        self._association_service = association_service

    # ------------------------------------------------------------------
    # Path A — New Video Batch
    # ------------------------------------------------------------------

    def process_new_recordings(
        self,
        project_id: str,
        recording_ids: Optional[Sequence[str]] = None,
        *,
        file_specs: Optional[Sequence[NewRecordingSpec | str | Path]] = None,
        run_association: bool = True,
    ) -> IncrementalUpdateSummary:
        """Path A: validate & analyze ONLY newly provided recordings, then re-evaluate affected relations.

        Never re-runs video detection on already-processed project recordings.
        """
        self._repo.get_project(project_id)

        target_recordings = (
            resolve_project_recordings(self._repo, project_id, recording_ids)
            if recording_ids is not None
            else []
        )

        failed_recordings: dict[str, str] = {}
        ingested_recordings: list[VideoRecording] = []

        for raw_spec in file_specs or ():
            spec = (
                raw_spec
                if isinstance(raw_spec, NewRecordingSpec)
                else NewRecordingSpec(file_path=raw_spec)
            )
            validation = self._video_service.validate_and_inspect(spec.file_path)
            if not validation.is_valid or validation.metadata is None:
                failed_recordings[str(spec.file_path)] = (
                    validation.error_message
                    or f"Failed to validate video file: {spec.file_path}"
                )
                continue

            meta = validation.metadata
            created_rec = self._repo.create_recording(
                VideoRecording(
                    recording_id=str(uuid4()),
                    project_id=project_id,
                    camera_id=spec.camera_id,
                    sync_group_id=spec.sync_group_id,
                    time_offset_seconds=spec.time_offset_seconds,
                    offset_uncertainty_seconds=spec.offset_uncertainty_seconds,
                    file_path=meta.file_path,
                    original_filename=meta.original_filename,
                    duration_seconds=meta.duration_seconds,
                    recorded_at=spec.recorded_at,
                    time_precision=spec.time_precision,
                    file_hash=meta.file_hash,
                )
            )
            ingested_recordings.append(created_rec)

        all_target_recordings = target_recordings + ingested_recordings
        seen_ids: set[str] = set()
        deduped_recordings: list[VideoRecording] = []
        for rec in all_target_recordings:
            if rec.recording_id not in seen_ids:
                seen_ids.add(rec.recording_id)
                deduped_recordings.append(rec)

        if not deduped_recordings and not failed_recordings:
            return IncrementalUpdateSummary(
                path="PATH_A",
                processing_run=None,
                detector_invocations=0,
                new_events_count=0,
                failed_recordings={},
                relations_created=0,
                relations_updated=0,
                affected_event_ids=[],
            )

        detector = self._video_service.detector
        run = ProcessingRun(
            processing_run_id=str(uuid4()),
            project_id=project_id,
            model_name=detector.model_name,
            model_version=detector.model_version,
            model_settings=json.dumps(detector.model_settings, sort_keys=True),
            run_status=RunStatus.RUNNING,
            started_at=utc_now_str(),
            completed_at=None,
        )
        self._repo.create_processing_run(run)

        detector_invocations = 0
        succeeded_count = 0
        new_event_ids: list[str] = []

        for rec in deduped_recordings:
            _, created_ids, err_msg, invoked = process_and_persist_recording(
                repository=self._repo,
                video_service=self._video_service,
                processing_run_id=run.processing_run_id,
                recording=rec,
            )
            if invoked:
                detector_invocations += 1
            if err_msg is not None:
                failed_recordings[rec.recording_id] = err_msg
            else:
                succeeded_count += 1
                new_event_ids.extend(created_ids)

        if not failed_recordings:
            final_status = RunStatus.COMPLETED
        elif succeeded_count > 0:
            final_status = RunStatus.COMPLETED_WITH_ERRORS
        else:
            final_status = RunStatus.FAILED

        final_run = self._repo.update_processing_run_status(
            run.processing_run_id,
            final_status,
            completed_at=utc_now_str(),
        )

        relations_created = 0
        relations_updated = 0
        affected_event_ids: list[str] = []

        if run_association and new_event_ids:
            context = build_association_context(self._repo, project_id)
            affected_set = expand_affected_event_neighborhood(
                self._repo,
                context,
                set(new_event_ids),
                self._association_service.config,
            )
            affected_event_ids = sorted(affected_set)
            eval_ts = resolve_automated_timestamp(self._repo, project_id)
            evaluated = self._association_service.evaluate_for_events(
                context, affected_set, evaluated_at=eval_ts
            )
            relations_created, relations_updated = reconcile_evaluated_relations(
                repository=self._repo,
                context=context,
                evaluated_relations=evaluated,
                evaluated_event_scope=affected_set,
                timestamp=eval_ts,
                change_reason=f"Incremental Path A association update for run {run.processing_run_id}",
            )

        return IncrementalUpdateSummary(
            path="PATH_A",
            processing_run=final_run,
            detector_invocations=detector_invocations,
            new_events_count=len(new_event_ids),
            failed_recordings=failed_recordings,
            relations_created=relations_created,
            relations_updated=relations_updated,
            affected_event_ids=affected_event_ids,
        )

    # ------------------------------------------------------------------
    # Path B — Sync / Coverage Metadata Updates (Zero Detector Calls)
    # ------------------------------------------------------------------

    def _reassociate_after_metadata_update(
        self,
        project_id: str,
        seed_event_ids: set[str],
        change_reason: str,
    ) -> IncrementalUpdateSummary:
        if not seed_event_ids:
            return IncrementalUpdateSummary(
                path="PATH_B",
                processing_run=None,
                detector_invocations=0,
                new_events_count=0,
                failed_recordings={},
                relations_created=0,
                relations_updated=0,
                affected_event_ids=[],
            )

        context = build_association_context(self._repo, project_id)
        affected_set = expand_affected_event_neighborhood(
            self._repo,
            context,
            seed_event_ids,
            self._association_service.config,
        )
        eval_ts = resolve_automated_timestamp(self._repo, project_id)
        evaluated = self._association_service.evaluate_for_events(
            context, affected_set, evaluated_at=eval_ts
        )
        relations_created, relations_updated = reconcile_evaluated_relations(
            repository=self._repo,
            context=context,
            evaluated_relations=evaluated,
            evaluated_event_scope=affected_set,
            timestamp=eval_ts,
            change_reason=change_reason,
        )
        return IncrementalUpdateSummary(
            path="PATH_B",
            processing_run=None,
            detector_invocations=0,
            new_events_count=0,
            failed_recordings={},
            relations_created=relations_created,
            relations_updated=relations_updated,
            affected_event_ids=sorted(affected_set),
        )

    def update_recording_sync_metadata(
        self,
        recording_id: str,
        camera_id: Optional[str] | Any = _UNSET,
        sync_group_id: Optional[str] | Any = _UNSET,
        time_offset_seconds: Optional[float] | Any = _UNSET,
        offset_uncertainty_seconds: Optional[float] | Any = _UNSET,
        recorded_at: Optional[str] | Any = _UNSET,
        time_precision: Optional[str] | Any = _UNSET,
    ) -> IncrementalUpdateSummary:
        """Path B: update recording sync/camera metadata and re-evaluate affected relations."""
        kwargs: dict[str, Any] = {}
        if camera_id is not _UNSET:
            kwargs["camera_id"] = camera_id
        if sync_group_id is not _UNSET:
            kwargs["sync_group_id"] = sync_group_id
        if time_offset_seconds is not _UNSET:
            kwargs["time_offset_seconds"] = time_offset_seconds
        if offset_uncertainty_seconds is not _UNSET:
            kwargs["offset_uncertainty_seconds"] = offset_uncertainty_seconds
        if recorded_at is not _UNSET:
            kwargs["recorded_at"] = recorded_at
        if time_precision is not _UNSET:
            kwargs["time_precision"] = time_precision

        updated = self._repo.update_recording_metadata(
            recording_id=recording_id,
            **kwargs,
        )
        seed_events = {
            ev.event_id
            for ev in self._repo.list_event_records(
                project_id=updated.project_id, recording_id=updated.recording_id
            )
        }
        return self._reassociate_after_metadata_update(
            project_id=updated.project_id,
            seed_event_ids=seed_events,
            change_reason=f"Incremental Path B recording metadata update ({recording_id})",
        )

    def update_camera_coverage(
        self,
        camera_id: str,
        coverage_info: str,
        location: str | Any = _UNSET,
        camera_name: str | Any = _UNSET,
    ) -> IncrementalUpdateSummary:
        """Path B: update camera spatial coverage/location and re-evaluate affected relations."""
        existing = self._repo.get_camera(camera_id)
        updated_camera = Camera(
            camera_id=existing.camera_id,
            project_id=existing.project_id,
            camera_name=existing.camera_name
            if camera_name is _UNSET
            else str(camera_name).strip(),
            location=existing.location if location is _UNSET else str(location),
            coverage_info=coverage_info,
        )
        if not updated_camera.camera_name:
            raise ServiceValidationError("Camera name must be a non-empty string.")
        self._repo.update_camera(updated_camera)

        recs = self._repo.list_recordings(
            existing.project_id, camera_id=existing.camera_id
        )
        seed_events: set[str] = set()
        for rec in recs:
            for ev in self._repo.list_event_records(
                project_id=existing.project_id, recording_id=rec.recording_id
            ):
                seed_events.add(ev.event_id)

        return self._reassociate_after_metadata_update(
            project_id=existing.project_id,
            seed_event_ids=seed_events,
            change_reason=f"Incremental Path B camera coverage update ({camera_id})",
        )

    def update_sync_group_metadata(
        self,
        sync_group_id: str,
        sync_status: SyncStatus | Any = _UNSET,
        group_name: str | Any = _UNSET,
        time_reference_basis: str | Any = _UNSET,
        sync_source: str | Any = _UNSET,
    ) -> IncrementalUpdateSummary:
        """Path B: update synchronization group metadata and re-evaluate affected relations."""
        existing = self._repo.get_sync_group(sync_group_id)
        updated_sg = SynchronizationGroup(
            sync_group_id=existing.sync_group_id,
            project_id=existing.project_id,
            group_name=existing.group_name
            if group_name is _UNSET
            else str(group_name).strip(),
            time_reference_basis=existing.time_reference_basis
            if time_reference_basis is _UNSET
            else str(time_reference_basis),
            sync_source=existing.sync_source
            if sync_source is _UNSET
            else str(sync_source),
            sync_status=existing.sync_status
            if sync_status is _UNSET
            else SyncStatus(sync_status),
        )
        if not updated_sg.group_name:
            raise ServiceValidationError("Sync group name must be a non-empty string.")
        self._repo.update_sync_group(updated_sg)

        recs = self._repo.list_recordings(
            existing.project_id, sync_group_id=existing.sync_group_id
        )
        seed_events: set[str] = set()
        for rec in recs:
            for ev in self._repo.list_event_records(
                project_id=existing.project_id, recording_id=rec.recording_id
            ):
                seed_events.add(ev.event_id)

        return self._reassociate_after_metadata_update(
            project_id=existing.project_id,
            seed_event_ids=seed_events,
            change_reason=f"Incremental Path B sync group update ({sync_group_id})",
        )

    def update_sync_or_coverage_metadata(
        self,
        project_id: str,
        *,
        recording_updates: Optional[Sequence[dict[str, Any]]] = None,
        camera_updates: Optional[Sequence[dict[str, Any]]] = None,
        sync_group_updates: Optional[Sequence[dict[str, Any]]] = None,
    ) -> IncrementalUpdateSummary:
        """Path B batch metadata update across recordings, cameras, and sync groups.

        Persists all supplied metadata updates atomically without invoking video
        detection, then re-evaluates the union of affected event neighborhoods.
        """
        self._repo.get_project(project_id)
        seed_events: set[str] = set()

        with self._repo.transaction():
            for upd in sync_group_updates or ():
                sg_id = upd["sync_group_id"]
                existing_sg = self._repo.get_sync_group(sg_id)
                if existing_sg.project_id != project_id:
                    raise ServiceValidationError(
                        f"SynchronizationGroup '{sg_id}' does not belong to project '{project_id}'."
                    )
                new_sg = SynchronizationGroup(
                    sync_group_id=existing_sg.sync_group_id,
                    project_id=existing_sg.project_id,
                    group_name=str(upd.get("group_name", existing_sg.group_name)).strip(),
                    time_reference_basis=str(
                        upd.get("time_reference_basis", existing_sg.time_reference_basis)
                    ),
                    sync_source=str(upd.get("sync_source", existing_sg.sync_source)),
                    sync_status=SyncStatus(upd.get("sync_status", existing_sg.sync_status)),
                )
                self._repo.update_sync_group(new_sg)
                for rec in self._repo.list_recordings(project_id, sync_group_id=sg_id):
                    for ev in self._repo.list_event_records(
                        project_id=project_id, recording_id=rec.recording_id
                    ):
                        seed_events.add(ev.event_id)

            for upd in camera_updates or ():
                cam_id = upd["camera_id"]
                existing_cam = self._repo.get_camera(cam_id)
                if existing_cam.project_id != project_id:
                    raise ServiceValidationError(
                        f"Camera '{cam_id}' does not belong to project '{project_id}'."
                    )
                new_cam = Camera(
                    camera_id=existing_cam.camera_id,
                    project_id=existing_cam.project_id,
                    camera_name=str(upd.get("camera_name", existing_cam.camera_name)).strip(),
                    location=str(upd.get("location", existing_cam.location)),
                    coverage_info=str(upd.get("coverage_info", existing_cam.coverage_info)),
                )
                self._repo.update_camera(new_cam)
                for rec in self._repo.list_recordings(project_id, camera_id=cam_id):
                    for ev in self._repo.list_event_records(
                        project_id=project_id, recording_id=rec.recording_id
                    ):
                        seed_events.add(ev.event_id)

            for upd in recording_updates or ():
                rec_id = upd["recording_id"]
                existing_rec = self._repo.get_recording(rec_id)
                if existing_rec.project_id != project_id:
                    raise ServiceValidationError(
                        f"VideoRecording '{rec_id}' does not belong to project '{project_id}'."
                    )
                rec_kwargs: dict[str, Any] = {}
                for field_name in (
                    "camera_id",
                    "sync_group_id",
                    "time_offset_seconds",
                    "offset_uncertainty_seconds",
                    "recorded_at",
                    "time_precision",
                ):
                    if field_name in upd:
                        rec_kwargs[field_name] = upd[field_name]
                self._repo.update_recording_metadata(
                    recording_id=rec_id,
                    **rec_kwargs,
                )
                for ev in self._repo.list_event_records(
                    project_id=project_id, recording_id=rec_id
                ):
                    seed_events.add(ev.event_id)

        return self._reassociate_after_metadata_update(
            project_id=project_id,
            seed_event_ids=seed_events,
            change_reason="Incremental Path B metadata update",
        )
