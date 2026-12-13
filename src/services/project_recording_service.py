"""Application service for projects, cameras, sync groups, recordings, and UI queries."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Optional
from uuid import uuid4

from src.analysis.video_service import VideoAnalysisService
from src.association.baseline_matcher import BaselineMatcher
from src.association.config import BaselineConfig
from src.association.models import BaselineLink
from src.data.repository import ContextualMemoryRepository
from src.domain.enums import (
    ChangeSource,
    CreationMethod,
    RelationStatus,
    SyncStatus,
)
from src.domain.models import (
    Camera,
    EventRecord,
    EventRelation,
    Project,
    ReviewDecision,
    SynchronizationGroup,
    VideoRecording,
)
from src.services._shared import (
    _UNSET,
    build_association_context,
    utc_now_str,
)
from src.services.exceptions import ServiceValidationError, VideoValidationError
from src.services.models import (
    EventDetail,
    PlaybackReference,
    RelationDetail,
)


def _serialize_settings(settings: str | Mapping[str, Any]) -> str:
    if isinstance(settings, str):
        return settings
    return json.dumps(dict(settings), sort_keys=True)


class ProjectRecordingService:
    """Orchestrates project setup, read-only recording registration, manual events, and queries."""

    def __init__(
        self,
        repository: ContextualMemoryRepository,
        video_service: VideoAnalysisService,
    ) -> None:
        self._repo = repository
        self._video_service = video_service

    # ------------------------------------------------------------------
    # Project management
    # ------------------------------------------------------------------

    def create_project(
        self,
        name: str,
        settings: str | Mapping[str, Any] = "{}",
        project_id: Optional[str] = None,
        created_at: Optional[str] = None,
    ) -> Project:
        """Create and persist a new isolated project."""
        if not name or not name.strip():
            raise ServiceValidationError("Project name must be a non-empty string.")
        project = Project(
            project_id=project_id or str(uuid4()),
            name=name.strip(),
            settings=_serialize_settings(settings),
            created_at=created_at or utc_now_str(),
        )
        return self._repo.create_project(project)

    def get_project(self, project_id: str) -> Project:
        """Retrieve a project by ID."""
        return self._repo.get_project(project_id)

    def list_projects(self) -> list[Project]:
        """List all projects."""
        return self._repo.list_projects()

    def update_project_settings(
        self, project_id: str, settings: str | Mapping[str, Any]
    ) -> Project:
        """Update serialized settings for an existing project."""
        return self._repo.update_project_settings(
            project_id, _serialize_settings(settings)
        )

    # ------------------------------------------------------------------
    # Camera management
    # ------------------------------------------------------------------

    def create_camera(
        self,
        project_id: str,
        camera_name: str,
        location: str = "",
        coverage_info: str = "",
        camera_id: Optional[str] = None,
    ) -> Camera:
        """Create a camera inside a project."""
        if not camera_name or not camera_name.strip():
            raise ServiceValidationError("Camera name must be a non-empty string.")
        self._repo.get_project(project_id)
        camera = Camera(
            camera_id=camera_id or str(uuid4()),
            project_id=project_id,
            camera_name=camera_name.strip(),
            location=location,
            coverage_info=coverage_info,
        )
        return self._repo.create_camera(camera)

    def get_camera(self, camera_id: str) -> Camera:
        """Retrieve a camera by ID."""
        return self._repo.get_camera(camera_id)

    def list_cameras(self, project_id: str) -> list[Camera]:
        """List all cameras in a project."""
        self._repo.get_project(project_id)
        return self._repo.list_cameras(project_id)

    def update_camera(
        self,
        camera_or_id: str | Camera,
        camera_name: str | Any = _UNSET,
        location: str | Any = _UNSET,
        coverage_info: str | Any = _UNSET,
    ) -> Camera:
        """Update an existing camera's metadata."""
        if isinstance(camera_or_id, Camera):
            return self._repo.update_camera(camera_or_id)

        existing = self._repo.get_camera(camera_or_id)
        updated = Camera(
            camera_id=existing.camera_id,
            project_id=existing.project_id,
            camera_name=existing.camera_name
            if camera_name is _UNSET
            else str(camera_name).strip(),
            location=existing.location if location is _UNSET else str(location),
            coverage_info=existing.coverage_info
            if coverage_info is _UNSET
            else str(coverage_info),
        )
        if not updated.camera_name:
            raise ServiceValidationError("Camera name must be a non-empty string.")
        return self._repo.update_camera(updated)

    def delete_camera(self, camera_id: str) -> None:
        """Delete an unreferenced camera (enforces ON DELETE RESTRICT)."""
        self._repo.delete_camera(camera_id)

    # ------------------------------------------------------------------
    # Synchronization group management
    # ------------------------------------------------------------------

    def create_sync_group(
        self,
        project_id: str,
        group_name: str,
        time_reference_basis: str = "",
        sync_source: str = "",
        sync_status: SyncStatus = SyncStatus.ESTIMATED_OFFSET,
        sync_group_id: Optional[str] = None,
    ) -> SynchronizationGroup:
        """Create a synchronization group inside a project."""
        if not group_name or not group_name.strip():
            raise ServiceValidationError("Sync group name must be a non-empty string.")
        self._repo.get_project(project_id)
        sync_group = SynchronizationGroup(
            sync_group_id=sync_group_id or str(uuid4()),
            project_id=project_id,
            group_name=group_name.strip(),
            time_reference_basis=time_reference_basis,
            sync_source=sync_source,
            sync_status=sync_status,
        )
        return self._repo.create_sync_group(sync_group)

    def get_sync_group(self, sync_group_id: str) -> SynchronizationGroup:
        """Retrieve a synchronization group by ID."""
        return self._repo.get_sync_group(sync_group_id)

    def list_sync_groups(self, project_id: str) -> list[SynchronizationGroup]:
        """List all synchronization groups in a project."""
        self._repo.get_project(project_id)
        return self._repo.list_sync_groups(project_id)

    def update_sync_group(
        self,
        sync_group_or_id: str | SynchronizationGroup,
        group_name: str | Any = _UNSET,
        time_reference_basis: str | Any = _UNSET,
        sync_source: str | Any = _UNSET,
        sync_status: SyncStatus | Any = _UNSET,
    ) -> SynchronizationGroup:
        """Update an existing synchronization group."""
        if isinstance(sync_group_or_id, SynchronizationGroup):
            return self._repo.update_sync_group(sync_group_or_id)

        existing = self._repo.get_sync_group(sync_group_or_id)
        updated = SynchronizationGroup(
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
        if not updated.group_name:
            raise ServiceValidationError("Sync group name must be a non-empty string.")
        return self._repo.update_sync_group(updated)

    def delete_sync_group(self, sync_group_id: str) -> None:
        """Delete an unreferenced synchronization group (enforces ON DELETE RESTRICT)."""
        self._repo.delete_sync_group(sync_group_id)

    # ------------------------------------------------------------------
    # Recording registration & querying
    # ------------------------------------------------------------------

    def register_recording(
        self,
        project_id: str,
        file_path: str | Path,
        camera_id: Optional[str] = None,
        sync_group_id: Optional[str] = None,
        time_offset_seconds: Optional[float] = None,
        offset_uncertainty_seconds: Optional[float] = None,
        recorded_at: Optional[str] = None,
        time_precision: Optional[str] = None,
        *,
        recording_id: Optional[str] = None,
        raise_on_invalid: bool = True,
    ) -> tuple[Optional[VideoRecording], Optional[str]]:
        """Inspect a local video file read-only and register its metadata.

        - When valid: stores ``VideoRecording`` (including ``duration_seconds`` and
          ``file_hash``) in the repository and returns ``(recording, None)``.
        - When corrupt or unreadable:
          - If ``raise_on_invalid=True`` (default): raises ``VideoValidationError``
            so single-file registration never fails silently.
          - If ``raise_on_invalid=False``: returns ``(None, error_message)`` so
            batch/multi-file callers can isolate invalid files cleanly.
        """
        self._repo.get_project(project_id)
        validation = self._video_service.validate_and_inspect(file_path)
        if not validation.is_valid or validation.metadata is None:
            error_msg = (
                validation.error_message
                or f"Failed to validate video file: {file_path}"
            )
            if raise_on_invalid:
                raise VideoValidationError(str(file_path), error_msg)
            return None, error_msg

        meta = validation.metadata
        recording = VideoRecording(
            recording_id=recording_id or str(uuid4()),
            project_id=project_id,
            camera_id=camera_id,
            sync_group_id=sync_group_id,
            time_offset_seconds=time_offset_seconds,
            offset_uncertainty_seconds=offset_uncertainty_seconds,
            file_path=meta.file_path,
            original_filename=meta.original_filename,
            duration_seconds=meta.duration_seconds,
            recorded_at=recorded_at,
            time_precision=time_precision,
            file_hash=meta.file_hash,
        )
        created = self._repo.create_recording(recording)
        return created, None

    def list_recordings(
        self,
        project_id: str,
        camera_id: Optional[str] = None,
        sync_group_id: Optional[str] = None,
    ) -> list[VideoRecording]:
        """List recordings in a project with optional camera/sync group filters."""
        self._repo.get_project(project_id)
        return self._repo.list_recordings(
            project_id, camera_id=camera_id, sync_group_id=sync_group_id
        )

    def get_recording(self, recording_id: str) -> VideoRecording:
        """Retrieve a video recording by ID."""
        return self._repo.get_recording(recording_id)

    # ------------------------------------------------------------------
    # Manual reference events & UI read queries
    # ------------------------------------------------------------------

    def create_manual_event(
        self,
        recording_id: str,
        event_type: str,
        start_time: float,
        end_time: float,
        description: Optional[str] = None,
        time_uncertainty: Optional[float] = None,
        key_frame_number: Optional[int] = None,
        created_at: Optional[str] = None,
        *,
        event_id: Optional[str] = None,
        reason: Optional[str] = None,
    ) -> EventRecord:
        """Create a manual reference EventRecord and log EVENT_CREATED."""
        self._repo.get_recording(recording_id)
        if not event_type or not event_type.strip():
            raise ServiceValidationError("event_type must be a non-empty string.")
        if start_time < 0.0:
            raise ServiceValidationError(
                f"start_time must be >= 0.0, got {start_time}."
            )
        if end_time < start_time:
            raise ServiceValidationError(
                f"end_time ({end_time}) must be >= start_time ({start_time})."
            )
        if time_uncertainty is not None and time_uncertainty < 0.0:
            raise ServiceValidationError(
                f"time_uncertainty must be >= 0.0 when provided, got {time_uncertainty}."
            )
        if key_frame_number is not None and key_frame_number < 0:
            raise ServiceValidationError(
                f"key_frame_number must be >= 0 when provided, got {key_frame_number}."
            )

        event = EventRecord(
            event_id=event_id or str(uuid4()),
            recording_id=recording_id,
            event_type=event_type.strip(),
            description=description,
            start_time=start_time,
            end_time=end_time,
            time_uncertainty=time_uncertainty,
            key_frame_number=key_frame_number,
            creation_method=CreationMethod.MANUAL_REFERENCE,
            created_at=created_at or utc_now_str(),
        )
        return self._repo.create_event_record(
            event,
            source=ChangeSource.HUMAN_REVIEW,
            reason=reason or "Manual reference event created",
        )

    def _build_event_detail(
        self,
        event: EventRecord,
        recording: VideoRecording,
        cameras_by_id: dict[str, Camera],
    ) -> EventDetail:
        camera = (
            cameras_by_id.get(recording.camera_id)
            if recording.camera_id is not None
            else None
        )
        reviews = self._repo.list_reviews(event_id=event.event_id)
        latest_review: Optional[ReviewDecision] = reviews[-1] if reviews else None
        review_state = self._repo.get_review_display_state(event_id=event.event_id)
        playback = PlaybackReference(
            recording_id=recording.recording_id,
            file_path=recording.file_path,
            start_time=event.start_time,
            end_time=event.end_time,
            key_frame_number=event.key_frame_number,
        )
        return EventDetail(
            event=event,
            recording=recording,
            camera=camera,
            review_state=review_state,
            latest_review=latest_review,
            playback=playback,
        )

    def get_event_detail(self, event_id: str) -> EventDetail:
        """Build a UI-ready EventDetail DTO with recording, camera, review state, and playback."""
        event = self._repo.get_event_record(event_id)
        recording = self._repo.get_recording(event.recording_id)
        cameras_by_id = (
            {recording.camera_id: self._repo.get_camera(recording.camera_id)}
            if recording.camera_id is not None
            else {}
        )
        return self._build_event_detail(event, recording, cameras_by_id)

    def list_event_details(
        self, project_id: str, recording_id: Optional[str] = None
    ) -> list[EventDetail]:
        """List UI-ready EventDetail DTOs for a project (optionally filtered by recording)."""
        self._repo.get_project(project_id)
        recordings_by_id = {
            rec.recording_id: rec for rec in self._repo.list_recordings(project_id)
        }
        cameras_by_id = {
            cam.camera_id: cam for cam in self._repo.list_cameras(project_id)
        }
        events = self._repo.list_event_records(
            project_id=project_id, recording_id=recording_id
        )
        return [
            self._build_event_detail(
                ev, recordings_by_id[ev.recording_id], cameras_by_id
            )
            for ev in events
        ]

    def _build_relation_detail(self, relation: EventRelation) -> RelationDetail:
        evidence = self._repo.get_relation_evidence(relation.relation_id)
        reviews = self._repo.list_reviews(relation_id=relation.relation_id)
        latest_review: Optional[ReviewDecision] = reviews[-1] if reviews else None
        review_state = self._repo.get_review_display_state(
            relation_id=relation.relation_id
        )
        return RelationDetail(
            relation=relation,
            evidence=evidence,
            review_state=review_state,
            latest_review=latest_review,
        )

    def get_relation_detail(self, relation_id: str) -> RelationDetail:
        """Build a UI-ready RelationDetail DTO including evidence and review state."""
        relation = self._repo.get_relation(relation_id)
        return self._build_relation_detail(relation)

    def list_relation_details(
        self,
        project_id: str,
        event_id: Optional[str] = None,
        status: Optional[RelationStatus] = None,
    ) -> list[RelationDetail]:
        """List UI-ready RelationDetail DTOs for a project."""
        self._repo.get_project(project_id)
        relations = self._repo.list_relations(
            project_id=project_id, event_id=event_id, status=status
        )
        return [self._build_relation_detail(rel) for rel in relations]

    def get_connected_events(self, event_id: str) -> list[EventRecord]:
        """Derive connected EventRecords on-the-fly from stored relations (no cluster table)."""
        return self._repo.get_connected_events(event_id)

    def run_baseline_matcher(
        self,
        project_id: str,
        baseline_config: Optional[BaselineConfig] = None,
    ) -> list[BaselineLink]:
        """Run the binary temporal BaselineMatcher on the project's current events and sync data."""
        context = build_association_context(self._repo, project_id)
        matcher = BaselineMatcher(config=baseline_config)
        return matcher.match_context(context)
