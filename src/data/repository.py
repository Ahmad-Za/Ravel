"""SQLite persistence repository for RAVEL's Contextual Memory."""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional, Sequence

from src.data.exceptions import (
    AppendOnlyViolationError,
    IntegrityViolationError,
    NotFoundError,
    ProjectIsolationError,
    RepositoryError,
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

_SCHEMA_PATH = Path(__file__).with_name("schema.sql")
_TIMESTAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_SYMMETRIC_RELATION_TYPES = frozenset(
    {
        RelationType.SAME_INCIDENT,
        RelationType.CONTEXT_RELATED,
        RelationType.TEMP_OVERLAP,
    }
)
_UNSET: Any = object()


def utc_now_str() -> str:
    """Return current UTC timestamp formatted as YYYY-MM-DDTHH:MM:SSZ."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def validate_utc_timestamp(value: str, field_name: str = "timestamp") -> str:
    """Validate strict ISO-8601 UTC format (YYYY-MM-DDTHH:MM:SSZ) and calendar validity."""
    if not isinstance(value, str) or not _TIMESTAMP_RE.match(value):
        raise IntegrityViolationError(
            f"Invalid UTC timestamp format for {field_name}: {value!r} "
            "(expected YYYY-MM-DDTHH:MM:SSZ)"
        )
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise IntegrityViolationError(
            f"Invalid calendar date/time for {field_name}: {value!r}"
        ) from exc
    return value


def _canonicalize_endpoints(
    source_event_id: str,
    target_event_id: str,
    relation_type: RelationType,
) -> tuple[str, str]:
    """Enforce source_event_id < target_event_id for symmetric relation types."""
    if relation_type in _SYMMETRIC_RELATION_TYPES and source_event_id > target_event_id:
        return target_event_id, source_event_id
    return source_event_id, target_event_id


def _serialize_event_snapshot(event: EventRecord) -> str:
    """Serialize an EventRecord into a deterministic JSON string for audit logs."""
    return json.dumps(
        {
            "event_id": event.event_id,
            "recording_id": event.recording_id,
            "event_type": event.event_type,
            "description": event.description,
            "start_time": event.start_time,
            "end_time": event.end_time,
            "time_uncertainty": event.time_uncertainty,
            "key_frame_number": event.key_frame_number,
            "creation_method": event.creation_method.value,
            "created_at": event.created_at,
        },
        sort_keys=True,
    )


def _evidence_sort_key(ev: RelationEvidence) -> tuple[Any, ...]:
    """Deterministic key for comparing and ordering RelationEvidence items."""
    return (
        ev.evidence_type.value,
        ev.evidence_role.value,
        ev.source_recording_id or "",
        ev.ref_start_time if ev.ref_start_time is not None else float("-inf"),
        ev.ref_end_time if ev.ref_end_time is not None else float("-inf"),
        ev.ref_frame_number if ev.ref_frame_number is not None else -1,
        ev.competing_event_id or "",
        ev.metric_name or "",
        ev.metric_value if ev.metric_value is not None else float("-inf"),
        ev.categorical_value or "",
    )


def _serialize_evidence_list(evidence_list: Sequence[RelationEvidence]) -> str:
    """Serialize a RelationEvidence collection deterministically for audit logs."""
    items = [
        {
            "evidence_type": ev.evidence_type.value,
            "evidence_role": ev.evidence_role.value,
            "source_recording_id": ev.source_recording_id,
            "ref_start_time": ev.ref_start_time,
            "ref_end_time": ev.ref_end_time,
            "ref_frame_number": ev.ref_frame_number,
            "competing_event_id": ev.competing_event_id,
            "metric_name": ev.metric_name,
            "metric_value": ev.metric_value,
            "categorical_value": ev.categorical_value,
        }
        for ev in sorted(evidence_list, key=_evidence_sort_key)
    ]
    return json.dumps(items, sort_keys=True)


def _translate_sqlite_error(exc: sqlite3.Error) -> RepositoryError:
    """Map low-level SQLite exceptions into domain-specific RepositoryError subclasses."""
    msg = str(exc)
    lowered = msg.lower()
    if "append-only" in lowered:
        return AppendOnlyViolationError(msg)
    if "project isolation" in lowered:
        return ProjectIsolationError(msg)
    if isinstance(exc, sqlite3.IntegrityError):
        return IntegrityViolationError(msg)
    return RepositoryError(msg)


class ContextualMemoryRepository:
    """Single SQLite persistence entry point for RAVEL's Contextual Memory."""

    def __init__(self, db_path: str | Path) -> None:
        raw_path = str(db_path)
        self._is_memory = raw_path == ":memory:"
        self._db_path: str | Path = ":memory:" if self._is_memory else Path(db_path)
        if not self._is_memory:
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)

        self._conn = sqlite3.connect(str(self._db_path), isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._tx_depth = 0
        self._configure_connection()

    def _configure_connection(self) -> None:
        """Apply required SQLite pragmas on the active connection."""
        try:
            self._conn.execute("PRAGMA foreign_keys = ON;")
            if not self._is_memory:
                self._conn.execute("PRAGMA journal_mode = WAL;")
        except sqlite3.Error as exc:
            raise _translate_sqlite_error(exc) from exc

    @property
    def connection(self) -> sqlite3.Connection:
        """Return the underlying SQLite connection."""
        return self._conn

    def close(self) -> None:
        """Close the SQLite connection."""
        self._conn.close()

    def __enter__(self) -> ContextualMemoryRepository:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Atomic transaction context manager with nested SAVEPOINT support."""
        if self._tx_depth == 0:
            self._conn.execute("BEGIN")
            self._tx_depth += 1
            try:
                yield
            except Exception:
                self._tx_depth -= 1
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise
            else:
                self._tx_depth -= 1
                if self._conn.in_transaction:
                    self._conn.execute("COMMIT")
        else:
            sp_name = f"sp_{self._tx_depth}"
            self._conn.execute(f"SAVEPOINT {sp_name}")
            self._tx_depth += 1
            try:
                yield
            except Exception:
                self._tx_depth -= 1
                self._conn.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
                self._conn.execute(f"RELEASE SAVEPOINT {sp_name}")
                raise
            else:
                self._tx_depth -= 1
                self._conn.execute(f"RELEASE SAVEPOINT {sp_name}")

    def initialize_schema(self) -> None:
        """Load and apply src/data/schema.sql on the database."""
        schema_sql = _SCHEMA_PATH.read_text(encoding="utf-8")
        try:
            self._conn.executescript(schema_sql)
            self._configure_connection()
        except sqlite3.Error as exc:
            raise _translate_sqlite_error(exc) from exc

    def _execute(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Cursor:
        """Execute a SQL statement and translate sqlite3 errors."""
        try:
            return self._conn.execute(sql, params)
        except sqlite3.Error as exc:
            raise _translate_sqlite_error(exc) from exc

    def _executemany(
        self, sql: str, param_seq: Sequence[Sequence[Any]]
    ) -> sqlite3.Cursor:
        """Execute a parameterized SQL statement across multiple rows."""
        try:
            return self._conn.executemany(sql, param_seq)
        except sqlite3.Error as exc:
            raise _translate_sqlite_error(exc) from exc

    # ------------------------------------------------------------------
    # Row mappers
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_project(row: sqlite3.Row) -> Project:
        return Project(
            project_id=row["project_id"],
            name=row["name"],
            settings=row["settings"],
            created_at=row["created_at"],
        )

    @staticmethod
    def _row_to_camera(row: sqlite3.Row) -> Camera:
        return Camera(
            camera_id=row["camera_id"],
            project_id=row["project_id"],
            camera_name=row["camera_name"],
            location=row["location"],
            coverage_info=row["coverage_info"],
        )

    @staticmethod
    def _row_to_sync_group(row: sqlite3.Row) -> SynchronizationGroup:
        return SynchronizationGroup(
            sync_group_id=row["sync_group_id"],
            project_id=row["project_id"],
            group_name=row["group_name"],
            time_reference_basis=row["time_reference_basis"],
            sync_source=row["sync_source"],
            sync_status=SyncStatus(row["sync_status"]),
        )

    @staticmethod
    def _row_to_recording(row: sqlite3.Row) -> VideoRecording:
        return VideoRecording(
            recording_id=row["recording_id"],
            project_id=row["project_id"],
            camera_id=row["camera_id"],
            sync_group_id=row["sync_group_id"],
            time_offset_seconds=row["time_offset_seconds"],
            offset_uncertainty_seconds=row["offset_uncertainty_seconds"],
            file_path=row["file_path"],
            original_filename=row["original_filename"],
            duration_seconds=row["duration_seconds"],
            recorded_at=row["recorded_at"],
            time_precision=row["time_precision"],
            file_hash=row["file_hash"],
        )

    @staticmethod
    def _row_to_processing_run(row: sqlite3.Row) -> ProcessingRun:
        return ProcessingRun(
            processing_run_id=row["processing_run_id"],
            project_id=row["project_id"],
            model_name=row["model_name"],
            model_version=row["model_version"],
            model_settings=row["model_settings"],
            run_status=RunStatus(row["run_status"]),
            started_at=row["started_at"],
            completed_at=row["completed_at"],
        )

    @staticmethod
    def _row_to_run_recording(row: sqlite3.Row) -> ProcessingRunRecording:
        return ProcessingRunRecording(
            processing_run_recording_id=row["processing_run_recording_id"],
            processing_run_id=row["processing_run_id"],
            recording_id=row["recording_id"],
            processing_status=RecordingProcessingStatus(row["processing_status"]),
            started_at=row["started_at"],
            completed_at=row["completed_at"],
            error_message=row["error_message"],
        )

    @staticmethod
    def _row_to_event_detection(row: sqlite3.Row) -> EventDetection:
        return EventDetection(
            detection_id=row["detection_id"],
            processing_run_recording_id=row["processing_run_recording_id"],
            event_id=row["event_id"],
            detected_class=row["detected_class"],
            start_time=row["start_time"],
            end_time=row["end_time"],
            confidence=row["confidence"],
        )

    @staticmethod
    def _row_to_event_record(row: sqlite3.Row) -> EventRecord:
        return EventRecord(
            event_id=row["event_id"],
            recording_id=row["recording_id"],
            event_type=row["event_type"],
            description=row["description"],
            start_time=row["start_time"],
            end_time=row["end_time"],
            time_uncertainty=row["time_uncertainty"],
            key_frame_number=row["key_frame_number"],
            creation_method=CreationMethod(row["creation_method"]),
            created_at=row["created_at"],
        )

    @staticmethod
    def _row_to_event_relation(row: sqlite3.Row) -> EventRelation:
        return EventRelation(
            relation_id=row["relation_id"],
            source_event_id=row["source_event_id"],
            target_event_id=row["target_event_id"],
            relation_type=RelationType(row["relation_type"]),
            relation_status=RelationStatus(row["relation_status"]),
            evaluation_reason=row["evaluation_reason"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_to_relation_evidence(row: sqlite3.Row) -> RelationEvidence:
        return RelationEvidence(
            evidence_id=row["evidence_id"],
            relation_id=row["relation_id"],
            evidence_type=EvidenceType(row["evidence_type"]),
            evidence_role=EvidenceRole(row["evidence_role"]),
            source_recording_id=row["source_recording_id"],
            ref_start_time=row["ref_start_time"],
            ref_end_time=row["ref_end_time"],
            ref_frame_number=row["ref_frame_number"],
            competing_event_id=row["competing_event_id"],
            metric_name=row["metric_name"],
            metric_value=row["metric_value"],
            categorical_value=row["categorical_value"],
        )

    @staticmethod
    def _row_to_review_decision(row: sqlite3.Row) -> ReviewDecision:
        return ReviewDecision(
            review_id=row["review_id"],
            event_id=row["event_id"],
            relation_id=row["relation_id"],
            decision=ReviewDecisionType(row["decision"]),
            amended_value=row["amended_value"],
            reason=row["reason"],
            reviewed_at=row["reviewed_at"],
        )

    @staticmethod
    def _row_to_change_record(row: sqlite3.Row) -> ChangeRecord:
        return ChangeRecord(
            change_id=row["change_id"],
            event_id=row["event_id"],
            relation_id=row["relation_id"],
            review_id=row["review_id"],
            change_type=ChangeType(row["change_type"]),
            source=ChangeSource(row["source"]),
            old_value=row["old_value"],
            new_value=row["new_value"],
            reason=row["reason"],
            created_at=row["created_at"],
        )

    # ------------------------------------------------------------------
    # Projects
    # ------------------------------------------------------------------

    def create_project(self, project: Project) -> Project:
        """Insert a new project."""
        validate_utc_timestamp(project.created_at, "project.created_at")
        with self.transaction():
            self._execute(
                """
                INSERT INTO project (project_id, name, settings, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (project.project_id, project.name, project.settings, project.created_at),
            )
        return project

    def get_project(self, project_id: str) -> Project:
        """Fetch a project by ID."""
        row = self._execute(
            "SELECT * FROM project WHERE project_id = ?", (project_id,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"Project not found: {project_id}")
        return self._row_to_project(row)

    def list_projects(self) -> list[Project]:
        """List all projects ordered by creation time."""
        rows = self._execute(
            "SELECT * FROM project ORDER BY created_at, project_id"
        ).fetchall()
        return [self._row_to_project(r) for r in rows]

    def update_project_settings(self, project_id: str, settings: str) -> Project:
        """Update serialized settings for an existing project."""
        with self.transaction():
            cur = self._execute(
                "UPDATE project SET settings = ? WHERE project_id = ?",
                (settings, project_id),
            )
            if cur.rowcount == 0:
                raise NotFoundError(f"Project not found: {project_id}")
        return self.get_project(project_id)

    # ------------------------------------------------------------------
    # Cameras
    # ------------------------------------------------------------------

    def create_camera(self, camera: Camera) -> Camera:
        """Insert a new camera."""
        with self.transaction():
            self._execute(
                """
                INSERT INTO camera (camera_id, project_id, camera_name, location, coverage_info)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    camera.camera_id,
                    camera.project_id,
                    camera.camera_name,
                    camera.location,
                    camera.coverage_info,
                ),
            )
        return camera

    def get_camera(self, camera_id: str) -> Camera:
        """Fetch a camera by ID."""
        row = self._execute(
            "SELECT * FROM camera WHERE camera_id = ?", (camera_id,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"Camera not found: {camera_id}")
        return self._row_to_camera(row)

    def list_cameras(self, project_id: str) -> list[Camera]:
        """List cameras belonging to a project."""
        rows = self._execute(
            "SELECT * FROM camera WHERE project_id = ? ORDER BY camera_name, camera_id",
            (project_id,),
        ).fetchall()
        return [self._row_to_camera(r) for r in rows]

    def update_camera(self, camera: Camera) -> Camera:
        """Update an existing camera."""
        with self.transaction():
            cur = self._execute(
                """
                UPDATE camera
                SET project_id = ?, camera_name = ?, location = ?, coverage_info = ?
                WHERE camera_id = ?
                """,
                (
                    camera.project_id,
                    camera.camera_name,
                    camera.location,
                    camera.coverage_info,
                    camera.camera_id,
                ),
            )
            if cur.rowcount == 0:
                raise NotFoundError(f"Camera not found: {camera.camera_id}")
        return camera

    def delete_camera(self, camera_id: str) -> None:
        """Delete an unreferenced camera (raises IntegrityViolationError if referenced)."""
        with self.transaction():
            cur = self._execute(
                "DELETE FROM camera WHERE camera_id = ?", (camera_id,)
            )
            if cur.rowcount == 0:
                raise NotFoundError(f"Camera not found: {camera_id}")

    # ------------------------------------------------------------------
    # Synchronization Groups
    # ------------------------------------------------------------------

    def create_sync_group(
        self, sync_group: SynchronizationGroup
    ) -> SynchronizationGroup:
        """Insert a new synchronization group."""
        with self.transaction():
            self._execute(
                """
                INSERT INTO synchronization_group (
                    sync_group_id, project_id, group_name,
                    time_reference_basis, sync_source, sync_status
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    sync_group.sync_group_id,
                    sync_group.project_id,
                    sync_group.group_name,
                    sync_group.time_reference_basis,
                    sync_group.sync_source,
                    sync_group.sync_status.value,
                ),
            )
        return sync_group

    def get_sync_group(self, sync_group_id: str) -> SynchronizationGroup:
        """Fetch a synchronization group by ID."""
        row = self._execute(
            "SELECT * FROM synchronization_group WHERE sync_group_id = ?",
            (sync_group_id,),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"SynchronizationGroup not found: {sync_group_id}")
        return self._row_to_sync_group(row)

    def list_sync_groups(self, project_id: str) -> list[SynchronizationGroup]:
        """List synchronization groups belonging to a project."""
        rows = self._execute(
            """
            SELECT * FROM synchronization_group
            WHERE project_id = ?
            ORDER BY group_name, sync_group_id
            """,
            (project_id,),
        ).fetchall()
        return [self._row_to_sync_group(r) for r in rows]

    def update_sync_group(
        self, sync_group: SynchronizationGroup
    ) -> SynchronizationGroup:
        """Update an existing synchronization group."""
        with self.transaction():
            cur = self._execute(
                """
                UPDATE synchronization_group
                SET project_id = ?, group_name = ?, time_reference_basis = ?,
                    sync_source = ?, sync_status = ?
                WHERE sync_group_id = ?
                """,
                (
                    sync_group.project_id,
                    sync_group.group_name,
                    sync_group.time_reference_basis,
                    sync_group.sync_source,
                    sync_group.sync_status.value,
                    sync_group.sync_group_id,
                ),
            )
            if cur.rowcount == 0:
                raise NotFoundError(
                    f"SynchronizationGroup not found: {sync_group.sync_group_id}"
                )
        return sync_group

    def delete_sync_group(self, sync_group_id: str) -> None:
        """Delete an unreferenced synchronization group."""
        with self.transaction():
            cur = self._execute(
                "DELETE FROM synchronization_group WHERE sync_group_id = ?",
                (sync_group_id,),
            )
            if cur.rowcount == 0:
                raise NotFoundError(
                    f"SynchronizationGroup not found: {sync_group_id}"
                )

    # ------------------------------------------------------------------
    # Video Recordings
    # ------------------------------------------------------------------

    def create_recording(self, recording: VideoRecording) -> VideoRecording:
        """Insert a new video recording metadata record."""
        if recording.recorded_at is not None:
            validate_utc_timestamp(recording.recorded_at, "recording.recorded_at")
        with self.transaction():
            self._execute(
                """
                INSERT INTO video_recording (
                    recording_id, project_id, camera_id, sync_group_id,
                    time_offset_seconds, offset_uncertainty_seconds,
                    file_path, original_filename, duration_seconds,
                    recorded_at, time_precision, file_hash
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    recording.recording_id,
                    recording.project_id,
                    recording.camera_id,
                    recording.sync_group_id,
                    recording.time_offset_seconds,
                    recording.offset_uncertainty_seconds,
                    recording.file_path,
                    recording.original_filename,
                    recording.duration_seconds,
                    recording.recorded_at,
                    recording.time_precision,
                    recording.file_hash,
                ),
            )
        return recording

    def get_recording(self, recording_id: str) -> VideoRecording:
        """Fetch a video recording by ID."""
        row = self._execute(
            "SELECT * FROM video_recording WHERE recording_id = ?",
            (recording_id,),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"VideoRecording not found: {recording_id}")
        return self._row_to_recording(row)

    def list_recordings(
        self,
        project_id: str,
        camera_id: Optional[str] = None,
        sync_group_id: Optional[str] = None,
    ) -> list[VideoRecording]:
        """List video recordings for a project with optional camera/sync_group filters."""
        clauses = ["project_id = ?"]
        params: list[Any] = [project_id]
        if camera_id is not None:
            clauses.append("camera_id = ?")
            params.append(camera_id)
        if sync_group_id is not None:
            clauses.append("sync_group_id = ?")
            params.append(sync_group_id)
        where_sql = " AND ".join(clauses)
        rows = self._execute(
            f"SELECT * FROM video_recording WHERE {where_sql} ORDER BY original_filename, recording_id",
            params,
        ).fetchall()
        return [self._row_to_recording(r) for r in rows]

    def get_recording_by_hash(
        self, project_id: str, file_hash: str
    ) -> Optional[VideoRecording]:
        """Look up a recording within a project by its file hash."""
        row = self._execute(
            "SELECT * FROM video_recording WHERE project_id = ? AND file_hash = ?",
            (project_id, file_hash),
        ).fetchone()
        return self._row_to_recording(row) if row is not None else None

    def update_recording_metadata(
        self,
        recording_id: str,
        camera_id: Optional[str] = _UNSET,
        sync_group_id: Optional[str] = _UNSET,
        time_offset_seconds: Optional[float] = _UNSET,
        offset_uncertainty_seconds: Optional[float] = _UNSET,
        recorded_at: Optional[str] = _UNSET,
        time_precision: Optional[str] = _UNSET,
    ) -> VideoRecording:
        """Update sync/camera/offset metadata for a recording (Path B) without touching video files."""
        updates: list[str] = []
        params: list[Any] = []
        field_map = {
            "camera_id": camera_id,
            "sync_group_id": sync_group_id,
            "time_offset_seconds": time_offset_seconds,
            "offset_uncertainty_seconds": offset_uncertainty_seconds,
            "recorded_at": recorded_at,
            "time_precision": time_precision,
        }
        if recorded_at is not _UNSET and recorded_at is not None:
            validate_utc_timestamp(recorded_at, "recorded_at")
        for col, val in field_map.items():
            if val is not _UNSET:
                updates.append(f"{col} = ?")
                params.append(val)

        if not updates:
            return self.get_recording(recording_id)

        params.append(recording_id)
        with self.transaction():
            cur = self._execute(
                f"UPDATE video_recording SET {', '.join(updates)} WHERE recording_id = ?",
                params,
            )
            if cur.rowcount == 0:
                raise NotFoundError(f"VideoRecording not found: {recording_id}")
        return self.get_recording(recording_id)

    # ------------------------------------------------------------------
    # Processing Runs & Run Recordings
    # ------------------------------------------------------------------

    def create_processing_run(self, run: ProcessingRun) -> ProcessingRun:
        """Insert a new processing run."""
        validate_utc_timestamp(run.started_at, "run.started_at")
        if run.completed_at is not None:
            validate_utc_timestamp(run.completed_at, "run.completed_at")
        with self.transaction():
            self._execute(
                """
                INSERT INTO processing_run (
                    processing_run_id, project_id, model_name, model_version,
                    model_settings, run_status, started_at, completed_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run.processing_run_id,
                    run.project_id,
                    run.model_name,
                    run.model_version,
                    run.model_settings,
                    run.run_status.value,
                    run.started_at,
                    run.completed_at,
                ),
            )
        return run

    def get_processing_run(self, processing_run_id: str) -> ProcessingRun:
        """Fetch a processing run by ID."""
        row = self._execute(
            "SELECT * FROM processing_run WHERE processing_run_id = ?",
            (processing_run_id,),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"ProcessingRun not found: {processing_run_id}")
        return self._row_to_processing_run(row)

    def list_processing_runs(self, project_id: str) -> list[ProcessingRun]:
        """List processing runs for a project."""
        rows = self._execute(
            """
            SELECT * FROM processing_run
            WHERE project_id = ?
            ORDER BY started_at, processing_run_id
            """,
            (project_id,),
        ).fetchall()
        return [self._row_to_processing_run(r) for r in rows]

    def update_processing_run_status(
        self,
        processing_run_id: str,
        run_status: RunStatus,
        completed_at: Optional[str] = None,
    ) -> ProcessingRun:
        """Update status and optional completion timestamp for a processing run."""
        if completed_at is not None:
            validate_utc_timestamp(completed_at, "completed_at")
        with self.transaction():
            cur = self._execute(
                """
                UPDATE processing_run
                SET run_status = ?, completed_at = ?
                WHERE processing_run_id = ?
                """,
                (run_status.value, completed_at, processing_run_id),
            )
            if cur.rowcount == 0:
                raise NotFoundError(f"ProcessingRun not found: {processing_run_id}")
        return self.get_processing_run(processing_run_id)

    def create_run_recording(
        self, run_recording: ProcessingRunRecording
    ) -> ProcessingRunRecording:
        """Insert a per-recording execution record for a processing run."""
        validate_utc_timestamp(run_recording.started_at, "run_recording.started_at")
        if run_recording.completed_at is not None:
            validate_utc_timestamp(
                run_recording.completed_at, "run_recording.completed_at"
            )
        with self.transaction():
            self._execute(
                """
                INSERT INTO processing_run_recording (
                    processing_run_recording_id, processing_run_id, recording_id,
                    processing_status, started_at, completed_at, error_message
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_recording.processing_run_recording_id,
                    run_recording.processing_run_id,
                    run_recording.recording_id,
                    run_recording.processing_status.value,
                    run_recording.started_at,
                    run_recording.completed_at,
                    run_recording.error_message,
                ),
            )
        return run_recording

    def update_run_recording_status(
        self,
        processing_run_recording_id: str,
        processing_status: RecordingProcessingStatus,
        completed_at: Optional[str] = None,
        error_message: Optional[str] = None,
    ) -> ProcessingRunRecording:
        """Update status, completion timestamp, and error message for a run recording."""
        if completed_at is not None:
            validate_utc_timestamp(completed_at, "completed_at")
        with self.transaction():
            cur = self._execute(
                """
                UPDATE processing_run_recording
                SET processing_status = ?, completed_at = ?, error_message = ?
                WHERE processing_run_recording_id = ?
                """,
                (
                    processing_status.value,
                    completed_at,
                    error_message,
                    processing_run_recording_id,
                ),
            )
            if cur.rowcount == 0:
                raise NotFoundError(
                    f"ProcessingRunRecording not found: {processing_run_recording_id}"
                )
        row = self._execute(
            "SELECT * FROM processing_run_recording WHERE processing_run_recording_id = ?",
            (processing_run_recording_id,),
        ).fetchone()
        return self._row_to_run_recording(row)

    def list_run_recordings(
        self, processing_run_id: str
    ) -> list[ProcessingRunRecording]:
        """List all recording entries for a processing run."""
        rows = self._execute(
            """
            SELECT * FROM processing_run_recording
            WHERE processing_run_id = ?
            ORDER BY started_at, processing_run_recording_id
            """,
            (processing_run_id,),
        ).fetchall()
        return [self._row_to_run_recording(r) for r in rows]

    # ------------------------------------------------------------------
    # Event Detections
    # ------------------------------------------------------------------

    def create_event_detection(
        self, detection: EventDetection
    ) -> EventDetection:
        """Insert a single EventDetection row."""
        with self.transaction():
            self._execute(
                """
                INSERT INTO event_detection (
                    detection_id, processing_run_recording_id, event_id,
                    detected_class, start_time, end_time, confidence
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    detection.detection_id,
                    detection.processing_run_recording_id,
                    detection.event_id,
                    detection.detected_class,
                    detection.start_time,
                    detection.end_time,
                    detection.confidence,
                ),
            )
        return detection

    def bulk_create_event_detections(
        self, detections: Sequence[EventDetection]
    ) -> list[EventDetection]:
        """Atomically insert multiple EventDetection rows."""
        if not detections:
            return []
        with self.transaction():
            self._executemany(
                """
                INSERT INTO event_detection (
                    detection_id, processing_run_recording_id, event_id,
                    detected_class, start_time, end_time, confidence
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        d.detection_id,
                        d.processing_run_recording_id,
                        d.event_id,
                        d.detected_class,
                        d.start_time,
                        d.end_time,
                        d.confidence,
                    )
                    for d in detections
                ],
            )
        return list(detections)

    def link_detection_to_event(
        self, detection_id: str, event_id: Optional[str]
    ) -> EventDetection:
        """Associate (or unlink with None) an EventDetection with an EventRecord."""
        with self.transaction():
            cur = self._execute(
                "UPDATE event_detection SET event_id = ? WHERE detection_id = ?",
                (event_id, detection_id),
            )
            if cur.rowcount == 0:
                raise NotFoundError(f"EventDetection not found: {detection_id}")
        row = self._execute(
            "SELECT * FROM event_detection WHERE detection_id = ?",
            (detection_id,),
        ).fetchone()
        return self._row_to_event_detection(row)

    def list_detections_by_run_recording(
        self, processing_run_recording_id: str
    ) -> list[EventDetection]:
        """List detections produced for a specific processing_run_recording."""
        rows = self._execute(
            """
            SELECT * FROM event_detection
            WHERE processing_run_recording_id = ?
            ORDER BY start_time, detection_id
            """,
            (processing_run_recording_id,),
        ).fetchall()
        return [self._row_to_event_detection(r) for r in rows]

    def list_detections_by_event(self, event_id: str) -> list[EventDetection]:
        """List detections linked to a specific EventRecord."""
        rows = self._execute(
            """
            SELECT * FROM event_detection
            WHERE event_id = ?
            ORDER BY start_time, detection_id
            """,
            (event_id,),
        ).fetchall()
        return [self._row_to_event_detection(r) for r in rows]

    # ------------------------------------------------------------------
    # Event Records
    # ------------------------------------------------------------------

    def _insert_change_record(
        self,
        *,
        event_id: Optional[str],
        relation_id: Optional[str],
        review_id: Optional[str],
        change_type: ChangeType,
        source: ChangeSource,
        old_value: Optional[str],
        new_value: str,
        reason: Optional[str],
        created_at: str,
    ) -> ChangeRecord:
        validate_utc_timestamp(created_at, "change_record.created_at")
        change = ChangeRecord(
            change_id=str(uuid.uuid4()),
            event_id=event_id,
            relation_id=relation_id,
            review_id=review_id,
            change_type=change_type,
            source=source,
            old_value=old_value,
            new_value=new_value,
            reason=reason,
            created_at=created_at,
        )
        self._execute(
            """
            INSERT INTO change_record (
                change_id, event_id, relation_id, review_id,
                change_type, source, old_value, new_value, reason, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                change.change_id,
                change.event_id,
                change.relation_id,
                change.review_id,
                change.change_type.value,
                change.source.value,
                change.old_value,
                change.new_value,
                change.reason,
                change.created_at,
            ),
        )
        return change

    def create_event_record(
        self,
        event: EventRecord,
        source: ChangeSource = ChangeSource.AUTOMATED,
        reason: Optional[str] = None,
    ) -> EventRecord:
        """Atomically insert an EventRecord and its EVENT_CREATED audit record."""
        validate_utc_timestamp(event.created_at, "event.created_at")
        with self.transaction():
            self._execute(
                """
                INSERT INTO event_record (
                    event_id, recording_id, event_type, description,
                    start_time, end_time, time_uncertainty, key_frame_number,
                    creation_method, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.event_id,
                    event.recording_id,
                    event.event_type,
                    event.description,
                    event.start_time,
                    event.end_time,
                    event.time_uncertainty,
                    event.key_frame_number,
                    event.creation_method.value,
                    event.created_at,
                ),
            )
            self._insert_change_record(
                event_id=event.event_id,
                relation_id=None,
                review_id=None,
                change_type=ChangeType.EVENT_CREATED,
                source=source,
                old_value=None,
                new_value=_serialize_event_snapshot(event),
                reason=reason,
                created_at=event.created_at,
            )
        return event

    def get_event_record(self, event_id: str) -> EventRecord:
        """Fetch an EventRecord by ID."""
        row = self._execute(
            "SELECT * FROM event_record WHERE event_id = ?", (event_id,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"EventRecord not found: {event_id}")
        return self._row_to_event_record(row)

    def list_event_records(
        self,
        project_id: Optional[str] = None,
        recording_id: Optional[str] = None,
    ) -> list[EventRecord]:
        """List EventRecords optionally filtered by project_id and/or recording_id."""
        if project_id is not None:
            clauses = ["vr.project_id = ?"]
            params: list[Any] = [project_id]
            if recording_id is not None:
                clauses.append("er.recording_id = ?")
                params.append(recording_id)
            rows = self._execute(
                f"""
                SELECT er.*
                FROM event_record er
                JOIN video_recording vr ON vr.recording_id = er.recording_id
                WHERE {' AND '.join(clauses)}
                ORDER BY er.start_time, er.event_id
                """,
                params,
            ).fetchall()
        elif recording_id is not None:
            rows = self._execute(
                """
                SELECT * FROM event_record
                WHERE recording_id = ?
                ORDER BY start_time, event_id
                """,
                (recording_id,),
            ).fetchall()
        else:
            rows = self._execute(
                "SELECT * FROM event_record ORDER BY start_time, event_id"
            ).fetchall()
        return [self._row_to_event_record(r) for r in rows]

    def update_event_record(
        self,
        event: EventRecord,
        source: ChangeSource = ChangeSource.AUTOMATED,
        reason: Optional[str] = None,
        updated_at: Optional[str] = None,
    ) -> EventRecord:
        """Atomically update an EventRecord and append an EVENT_UPDATED audit entry."""
        validate_utc_timestamp(event.created_at, "event.created_at")
        change_ts = (
            validate_utc_timestamp(updated_at, "updated_at")
            if updated_at is not None
            else utc_now_str()
        )
        with self.transaction():
            existing = self.get_event_record(event.event_id)
            self._execute(
                """
                UPDATE event_record
                SET recording_id = ?, event_type = ?, description = ?,
                    start_time = ?, end_time = ?, time_uncertainty = ?,
                    key_frame_number = ?, creation_method = ?, created_at = ?
                WHERE event_id = ?
                """,
                (
                    event.recording_id,
                    event.event_type,
                    event.description,
                    event.start_time,
                    event.end_time,
                    event.time_uncertainty,
                    event.key_frame_number,
                    event.creation_method.value,
                    event.created_at,
                    event.event_id,
                ),
            )
            self._insert_change_record(
                event_id=event.event_id,
                relation_id=None,
                review_id=None,
                change_type=ChangeType.EVENT_UPDATED,
                source=source,
                old_value=_serialize_event_snapshot(existing),
                new_value=_serialize_event_snapshot(event),
                reason=reason,
                created_at=change_ts,
            )
        return event

    def delete_event_record(self, event_id: str) -> None:
        """Delete an EventRecord (fails if protected by audit/review RESTRICT FKs)."""
        with self.transaction():
            cur = self._execute(
                "DELETE FROM event_record WHERE event_id = ?", (event_id,)
            )
            if cur.rowcount == 0:
                raise NotFoundError(f"EventRecord not found: {event_id}")

    # ------------------------------------------------------------------
    # Event Relations & Relation Evidence
    # ------------------------------------------------------------------

    def create_relation_with_evidence(
        self,
        relation: EventRelation,
        evidence_list: Sequence[RelationEvidence],
        source: ChangeSource = ChangeSource.AUTOMATED,
        reason: Optional[str] = None,
    ) -> EventRelation:
        """Atomically insert an EventRelation, its RelationEvidence rows, and RELATION_CREATED audit."""
        validate_utc_timestamp(relation.created_at, "relation.created_at")
        validate_utc_timestamp(relation.updated_at, "relation.updated_at")
        src_id, tgt_id = _canonicalize_endpoints(
            relation.source_event_id, relation.target_event_id, relation.relation_type
        )
        canonical_relation = EventRelation(
            relation_id=relation.relation_id,
            source_event_id=src_id,
            target_event_id=tgt_id,
            relation_type=relation.relation_type,
            relation_status=relation.relation_status,
            evaluation_reason=relation.evaluation_reason,
            created_at=relation.created_at,
            updated_at=relation.updated_at,
        )
        with self.transaction():
            self._execute(
                """
                INSERT INTO event_relation (
                    relation_id, source_event_id, target_event_id,
                    relation_type, relation_status, evaluation_reason,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    canonical_relation.relation_id,
                    canonical_relation.source_event_id,
                    canonical_relation.target_event_id,
                    canonical_relation.relation_type.value,
                    canonical_relation.relation_status.value,
                    canonical_relation.evaluation_reason,
                    canonical_relation.created_at,
                    canonical_relation.updated_at,
                ),
            )
            self._insert_evidence_rows(canonical_relation.relation_id, evidence_list)
            self._insert_change_record(
                event_id=None,
                relation_id=canonical_relation.relation_id,
                review_id=None,
                change_type=ChangeType.RELATION_CREATED,
                source=source,
                old_value=None,
                new_value=canonical_relation.relation_status.value,
                reason=reason,
                created_at=canonical_relation.created_at,
            )
        return canonical_relation

    def _insert_evidence_rows(
        self, relation_id: str, evidence_list: Sequence[RelationEvidence]
    ) -> None:
        if not evidence_list:
            return
        self._executemany(
            """
            INSERT INTO relation_evidence (
                evidence_id, relation_id, evidence_type, evidence_role,
                source_recording_id, ref_start_time, ref_end_time, ref_frame_number,
                competing_event_id, metric_name, metric_value, categorical_value
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    ev.evidence_id,
                    relation_id,
                    ev.evidence_type.value,
                    ev.evidence_role.value,
                    ev.source_recording_id,
                    ev.ref_start_time,
                    ev.ref_end_time,
                    ev.ref_frame_number,
                    ev.competing_event_id,
                    ev.metric_name,
                    ev.metric_value,
                    ev.categorical_value,
                )
                for ev in evidence_list
            ],
        )

    def update_relation_in_place(
        self,
        relation_id: str,
        new_status: RelationStatus,
        new_reason: str,
        new_evidence_list: Sequence[RelationEvidence],
        source: ChangeSource = ChangeSource.AUTOMATED,
        change_reason: Optional[str] = None,
        updated_at: Optional[str] = None,
    ) -> EventRelation:
        """Atomically update an EventRelation in-place, replace its evidence, and log changed fields."""
        change_ts = (
            validate_utc_timestamp(updated_at, "updated_at")
            if updated_at is not None
            else utc_now_str()
        )
        with self.transaction():
            existing = self.get_relation(relation_id)
            old_evidence = self.get_relation_evidence(relation_id)

            self._execute(
                """
                UPDATE event_relation
                SET relation_status = ?, evaluation_reason = ?, updated_at = ?
                WHERE relation_id = ?
                """,
                (new_status.value, new_reason, change_ts, relation_id),
            )
            self._execute(
                "DELETE FROM relation_evidence WHERE relation_id = ?",
                (relation_id,),
            )
            self._insert_evidence_rows(relation_id, new_evidence_list)

            if existing.relation_status != new_status:
                self._insert_change_record(
                    event_id=None,
                    relation_id=relation_id,
                    review_id=None,
                    change_type=ChangeType.RELATION_STATUS_CHANGED,
                    source=source,
                    old_value=existing.relation_status.value,
                    new_value=new_status.value,
                    reason=change_reason,
                    created_at=change_ts,
                )
            if existing.evaluation_reason != new_reason:
                self._insert_change_record(
                    event_id=None,
                    relation_id=relation_id,
                    review_id=None,
                    change_type=ChangeType.RELATION_REASON_UPDATED,
                    source=source,
                    old_value=existing.evaluation_reason,
                    new_value=new_reason,
                    reason=change_reason,
                    created_at=change_ts,
                )
            old_ev_serialized = _serialize_evidence_list(old_evidence)
            new_ev_serialized = _serialize_evidence_list(new_evidence_list)
            if old_ev_serialized != new_ev_serialized:
                self._insert_change_record(
                    event_id=None,
                    relation_id=relation_id,
                    review_id=None,
                    change_type=ChangeType.RELATION_EVIDENCE_UPDATED,
                    source=source,
                    old_value=old_ev_serialized,
                    new_value=new_ev_serialized,
                    reason=change_reason,
                    created_at=change_ts,
                )
        return self.get_relation(relation_id)

    def get_relation(self, relation_id: str) -> EventRelation:
        """Fetch an EventRelation by ID."""
        row = self._execute(
            "SELECT * FROM event_relation WHERE relation_id = ?", (relation_id,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"EventRelation not found: {relation_id}")
        return self._row_to_event_relation(row)

    def get_relation_evidence(self, relation_id: str) -> list[RelationEvidence]:
        """Fetch all RelationEvidence items for a relation."""
        rows = self._execute(
            """
            SELECT * FROM relation_evidence
            WHERE relation_id = ?
            ORDER BY evidence_type, evidence_id
            """,
            (relation_id,),
        ).fetchall()
        return [self._row_to_relation_evidence(r) for r in rows]

    def find_relation(
        self,
        source_event_id: str,
        target_event_id: str,
        relation_type: RelationType,
    ) -> Optional[EventRelation]:
        """Look up a relation by endpoints and type (canonicalizing symmetric types)."""
        src_id, tgt_id = _canonicalize_endpoints(
            source_event_id, target_event_id, relation_type
        )
        row = self._execute(
            """
            SELECT * FROM event_relation
            WHERE source_event_id = ? AND target_event_id = ? AND relation_type = ?
            """,
            (src_id, tgt_id, relation_type.value),
        ).fetchone()
        return self._row_to_event_relation(row) if row is not None else None

    def list_relations(
        self,
        project_id: str,
        event_id: Optional[str] = None,
        status: Optional[RelationStatus] = None,
    ) -> list[EventRelation]:
        """List EventRelations within a project, optionally filtered by event_id or status."""
        clauses = ["vr.project_id = ?"]
        params: list[Any] = [project_id]
        if event_id is not None:
            clauses.append("(rel.source_event_id = ? OR rel.target_event_id = ?)")
            params.extend([event_id, event_id])
        if status is not None:
            clauses.append("rel.relation_status = ?")
            params.append(status.value)
        rows = self._execute(
            f"""
            SELECT rel.*
            FROM event_relation rel
            JOIN event_record src ON src.event_id = rel.source_event_id
            JOIN video_recording vr ON vr.recording_id = src.recording_id
            WHERE {' AND '.join(clauses)}
            ORDER BY rel.created_at, rel.relation_id
            """,
            params,
        ).fetchall()
        return [self._row_to_event_relation(r) for r in rows]

    def get_connected_events(self, event_id: str) -> list[EventRecord]:
        """Derive connected EventRecords on-the-fly via event_relation (no cluster table)."""
        # Verify starting event exists.
        self.get_event_record(event_id)

        visited: set[str] = {event_id}
        queue: deque[str] = deque([event_id])
        connected_ids: list[str] = []

        while queue:
            current_id = queue.popleft()
            rows = self._execute(
                """
                SELECT source_event_id, target_event_id
                FROM event_relation
                WHERE source_event_id = ? OR target_event_id = ?
                """,
                (current_id, current_id),
            ).fetchall()
            for row in rows:
                neighbor = (
                    row["target_event_id"]
                    if row["source_event_id"] == current_id
                    else row["source_event_id"]
                )
                if neighbor not in visited:
                    visited.add(neighbor)
                    queue.append(neighbor)
                    connected_ids.append(neighbor)

        if not connected_ids:
            return []

        placeholders = ", ".join("?" for _ in connected_ids)
        rows = self._execute(
            f"""
            SELECT * FROM event_record
            WHERE event_id IN ({placeholders})
            ORDER BY start_time, event_id
            """,
            connected_ids,
        ).fetchall()
        return [self._row_to_event_record(r) for r in rows]

    # ------------------------------------------------------------------
    # Reviews & Audit Trail (Append-Only)
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_target_exclusivity(
        event_id: Optional[str], relation_id: Optional[str]
    ) -> None:
        if (event_id is None) == (relation_id is None):
            raise IntegrityViolationError(
                "Target exclusivity violation: exactly one of event_id or relation_id must be set."
            )

    def record_review(self, review: ReviewDecision) -> ReviewDecision:
        """Validate and atomically persist an append-only ReviewDecision + REVIEW_RECORDED audit row."""
        validate_utc_timestamp(review.reviewed_at, "review.reviewed_at")
        self._validate_target_exclusivity(review.event_id, review.relation_id)

        if review.event_id is not None:
            target_event = self.get_event_record(review.event_id)
            current_value = target_event.event_type
        else:
            assert review.relation_id is not None
            target_relation = self.get_relation(review.relation_id)
            current_value = target_relation.relation_status.value

        if review.decision in (
            ReviewDecisionType.CONFIRMED,
            ReviewDecisionType.REJECTED,
        ):
            if review.amended_value is not None:
                raise IntegrityViolationError(
                    f"amended_value must be None for {review.decision.value} review decisions."
                )
        elif review.decision == ReviewDecisionType.AMENDED:
            if review.amended_value is None or not review.amended_value.strip():
                raise IntegrityViolationError(
                    "amended_value must be non-empty for AMENDED review decisions."
                )
            if review.amended_value.strip() == current_value:
                raise IntegrityViolationError(
                    f"amended_value ({review.amended_value!r}) must differ from "
                    f"current target value ({current_value!r})."
                )

        new_audit_value = (
            review.amended_value
            if review.decision == ReviewDecisionType.AMENDED and review.amended_value is not None
            else review.decision.value
        )

        with self.transaction():
            self._execute(
                """
                INSERT INTO review_decision (
                    review_id, event_id, relation_id, decision,
                    amended_value, reason, reviewed_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    review.review_id,
                    review.event_id,
                    review.relation_id,
                    review.decision.value,
                    review.amended_value,
                    review.reason,
                    review.reviewed_at,
                ),
            )
            self._insert_change_record(
                event_id=review.event_id,
                relation_id=review.relation_id,
                review_id=review.review_id,
                change_type=ChangeType.REVIEW_RECORDED,
                source=ChangeSource.HUMAN_REVIEW,
                old_value=current_value,
                new_value=new_audit_value,
                reason=review.reason,
                created_at=review.reviewed_at,
            )
        return review

    def list_reviews(
        self,
        event_id: Optional[str] = None,
        relation_id: Optional[str] = None,
        project_id: Optional[str] = None,
    ) -> list[ReviewDecision]:
        """List review decisions filtered by event_id, relation_id, and/or project_id."""
        if project_id is not None:
            clauses = ["COALESCE(ev_vr.project_id, rel_vr.project_id) = ?"]
            params: list[Any] = [project_id]
            if event_id is not None:
                clauses.append("rd.event_id = ?")
                params.append(event_id)
            if relation_id is not None:
                clauses.append("rd.relation_id = ?")
                params.append(relation_id)
            rows = self._execute(
                f"""
                SELECT rd.*
                FROM review_decision rd
                LEFT JOIN event_record ev ON ev.event_id = rd.event_id
                LEFT JOIN video_recording ev_vr ON ev_vr.recording_id = ev.recording_id
                LEFT JOIN event_relation rel ON rel.relation_id = rd.relation_id
                LEFT JOIN event_record rel_src ON rel_src.event_id = rel.source_event_id
                LEFT JOIN video_recording rel_vr ON rel_vr.recording_id = rel_src.recording_id
                WHERE {' AND '.join(clauses)}
                ORDER BY rd.reviewed_at, rd.review_id
                """,
                params,
            ).fetchall()
        else:
            clauses = []
            params = []
            if event_id is not None:
                clauses.append("event_id = ?")
                params.append(event_id)
            if relation_id is not None:
                clauses.append("relation_id = ?")
                params.append(relation_id)
            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            rows = self._execute(
                f"SELECT * FROM review_decision {where_sql} ORDER BY reviewed_at, review_id",
                params,
            ).fetchall()
        return [self._row_to_review_decision(r) for r in rows]

    def list_change_records(
        self,
        event_id: Optional[str] = None,
        relation_id: Optional[str] = None,
        project_id: Optional[str] = None,
    ) -> list[ChangeRecord]:
        """List audit change records filtered by event_id, relation_id, and/or project_id."""
        if project_id is not None:
            clauses = ["COALESCE(ev_vr.project_id, rel_vr.project_id) = ?"]
            params: list[Any] = [project_id]
            if event_id is not None:
                clauses.append("cr.event_id = ?")
                params.append(event_id)
            if relation_id is not None:
                clauses.append("cr.relation_id = ?")
                params.append(relation_id)
            rows = self._execute(
                f"""
                SELECT cr.*
                FROM change_record cr
                LEFT JOIN event_record ev ON ev.event_id = cr.event_id
                LEFT JOIN video_recording ev_vr ON ev_vr.recording_id = ev.recording_id
                LEFT JOIN event_relation rel ON rel.relation_id = cr.relation_id
                LEFT JOIN event_record rel_src ON rel_src.event_id = rel.source_event_id
                LEFT JOIN video_recording rel_vr ON rel_vr.recording_id = rel_src.recording_id
                WHERE {' AND '.join(clauses)}
                ORDER BY cr.created_at, cr.rowid
                """,
                params,
            ).fetchall()
        else:
            clauses = []
            params = []
            if event_id is not None:
                clauses.append("event_id = ?")
                params.append(event_id)
            if relation_id is not None:
                clauses.append("relation_id = ?")
                params.append(relation_id)
            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            rows = self._execute(
                f"SELECT * FROM change_record {where_sql} ORDER BY created_at, rowid",
                params,
            ).fetchall()
        return [self._row_to_change_record(r) for r in rows]

    def get_review_display_state(
        self,
        event_id: Optional[str] = None,
        relation_id: Optional[str] = None,
    ) -> ReviewDisplayState:
        """Derive dynamic UI review state for an event or relation."""
        self._validate_target_exclusivity(event_id, relation_id)

        if event_id is not None:
            target_col = "event_id"
            target_val = event_id
        else:
            target_col = "relation_id"
            target_val = relation_id  # type: ignore[assignment]

        latest_review = self._execute(
            f"""
            SELECT reviewed_at FROM review_decision
            WHERE {target_col} = ?
            ORDER BY reviewed_at DESC, rowid DESC
            LIMIT 1
            """,
            (target_val,),
        ).fetchone()
        if latest_review is None:
            return ReviewDisplayState.NOT_REVIEWED

        material_auto_change = self._execute(
            f"""
            SELECT 1 FROM change_record
            WHERE {target_col} = ?
              AND source = ?
              AND change_type != ?
              AND created_at >= ?
            LIMIT 1
            """,
            (
                target_val,
                ChangeSource.AUTOMATED.value,
                ChangeType.REVIEW_RECORDED.value,
                latest_review["reviewed_at"],
            ),
        ).fetchone()
        if material_auto_change is not None:
            return ReviewDisplayState.NEEDS_REREVIEW
        return ReviewDisplayState.REVIEWED_STABLE
