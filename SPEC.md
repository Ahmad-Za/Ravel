# RAVEL — Technical Specification & Architecture Contract

## 1. Project Overview
RAVEL is a local offline-first desktop application (Batch Processing) that analyzes pre-recorded multi-camera surveillance videos (initial domain: fights/physical assaults), extracts structured `EventRecord` entries, and organizes them into a **Contextual Memory** (SQLite). It evaluates pairwise relations (`SUPPORTED`, `UNRESOLVED`, `UNSUPPORTED`) with structured evidence, supports incremental updates without overwriting human reviews, and maintains a permanent audit trail.

## 2. Adopted Tech Stack
- **Language:** Python 3.11+
- **Database:** SQLite (`STRICT` tables, `PRAGMA foreign_keys = ON`, `PRAGMA journal_mode = WAL`)
- **Video Processing:** FFmpeg + OpenCV (Read-Only on source video files)
- **Event Detector:** `X3D-S` via PyTorch (abstracted behind `EventDetector` interface; use `MockEventDetector` in Phases 0–2)
- **Desktop UI:** PySide6 (Qt) with `QMediaPlayer` for local clip playback/seeking
- **Testing:** `pytest`

## 3. Layered Architecture & Dependency Rules
```text
ravel/
├── SPEC.md
├── DEVLOG.md
├── requirements.txt
├── pyproject.toml
├── src/
│   ├── domain/        # Dataclasses & Enums (zero external dependencies)
│   ├── data/          # schema.sql + ContextualMemoryRepository (SQLite only)
│   ├── analysis/      # EventDetector (ABC), MockEventDetector, X3DDetector, VideoAnalysisService
│   ├── association/   # EventAssociationService, BaselineMatcher
│   ├── services/      # ProjectRecordingService, BatchProcessingService, IncrementalUpdateService, ReviewService
│   └── ui/            # PySide6 MainWindow, 4 Workspaces, QMediaPlayer widget, styles.qss
└── tests/
Strict Dependency Rules:

ui/ calls ONLY services/. Never import sqlite3 or data/ in ui/.

Isolated Media Exception: The QMediaPlayer UI component may open local video file paths directly in Read-Only mode for visual playback/seeking using paths and timestamps retrieved via services/.

analysis/ and association/ operate purely in memory and have NO direct database access.

data/ContextualMemoryRepository is the single persistence entry point.

Source video files must NEVER be modified.

4. Canonical Enums
SyncStatus: SYNCHRONIZED, ESTIMATED_OFFSET

RunStatus: RUNNING, COMPLETED, COMPLETED_WITH_ERRORS, FAILED

RecordingProcessingStatus: PENDING, RUNNING, COMPLETED, FAILED

CreationMethod: AUTOMATED, MANUAL_REFERENCE

RelationType: SAME_INCIDENT, CONTEXT_RELATED, TEMP_BEFORE, TEMP_OVERLAP

RelationStatus: SUPPORTED, UNRESOLVED, UNSUPPORTED

EvidenceType: VISUAL, TEMPORAL, SYNC_STATE, SPATIAL_COVERAGE, COMPETING_CANDIDATE

EvidenceRole: SUPPORTING, CONTRADICTING, NEUTRAL

ReviewDecisionType: CONFIRMED, REJECTED, AMENDED

ChangeSource: AUTOMATED, HUMAN_REVIEW

ChangeType: EVENT_CREATED, EVENT_UPDATED, RELATION_CREATED, RELATION_STATUS_CHANGED, RELATION_EVIDENCE_UPDATED, RELATION_REASON_UPDATED, REVIEW_RECORDED

5. Relational Data Model (12 Tables, 21 Foreign Keys)
project (project_id PK, name, settings, created_at)

camera (camera_id PK, project_id FK, camera_name, location, coverage_info)

synchronization_group (sync_group_id PK, project_id FK, group_name, time_reference_basis, sync_source, sync_status)

video_recording (recording_id PK, project_id FK, camera_id FK NULL, sync_group_id FK NULL, time_offset_seconds REAL NULL, offset_uncertainty_seconds REAL NULL, file_path, original_filename, duration_seconds REAL, recorded_at NULL, time_precision NULL, file_hash NULL)

processing_run (processing_run_id PK, project_id FK, model_name NULL, model_version NULL, model_settings NULL, run_status, started_at, completed_at NULL)

processing_run_recording (processing_run_recording_id PK, processing_run_id FK, recording_id FK, processing_status, started_at, completed_at NULL, error_message NULL)

event_detection (detection_id PK, processing_run_recording_id FK, event_id FK NULL, detected_class, start_time REAL, end_time REAL, confidence REAL)

event_record (event_id PK, recording_id FK, event_type, description NULL, start_time REAL, end_time REAL, time_uncertainty REAL NULL, key_frame_number INT NULL, creation_method, created_at)

event_relation (relation_id PK, source_event_id FK, target_event_id FK, relation_type, relation_status, evaluation_reason, created_at, updated_at)

relation_evidence (evidence_id PK, relation_id FK, evidence_type, evidence_role, source_recording_id FK NULL, ref_start_time REAL NULL, ref_end_time REAL NULL, ref_frame_number INT NULL, competing_event_id FK NULL, metric_name NULL, metric_value REAL NULL, categorical_value NULL)

review_decision (review_id PK, event_id FK NULL, relation_id FK NULL, decision, amended_value NULL, reason NULL, reviewed_at)

change_record (change_id PK, event_id FK NULL, relation_id FK NULL, review_id FK NULL UNIQUE, change_type, source, old_value NULL, new_value, reason NULL, created_at)

6. Critical Data Integrity & Domain Rules
Timestamps: Store all timestamps as ISO-8601 UTC strings (YYYY-MM-DDTHH:MM:SSZ).

Project Isolation: No relation or foreign key may link records across different projects.

Delete Policy: ON DELETE RESTRICT for camera and synchronization_group while referenced by recordings. ON DELETE SET NULL for event_detection.event_id.

Append-Only Audit & Reviews: review_decision and change_record are append-only (no UPDATE/DELETE). Both enforce target exclusivity: exactly ONE of (event_id, relation_id) must be non-NULL.

Atomic Review Commit: Saving a review_decision MUST atomically create one corresponding REVIEW_RECORDED row in change_record linked via review_id.

Amended Values: amended_value must be NULL for CONFIRMED/REJECTED, and NOT NULL (valid and different from original) for AMENDED.

Relation Uniqueness & Symmetry:

source_event_id != target_event_id.

UNIQUE(source_event_id, target_event_id, relation_type).

For symmetric types (SAME_INCIDENT, CONTEXT_RELATED, TEMP_OVERLAP), enforce source_event_id < target_event_id.

SAME_INCIDENT requires source.recording_id != target.recording_id.

No automatic transitivity: never auto-merge (E1, E2) and (E2, E3) into an incident cluster table; connected events are derived on-the-fly for UI exploration only.

7. Association, Uncertainty & Incremental Update Logic
Time Uncertainty Semantics: 0.0 = known exact bound, > 0.0 = known uncertainty margin, NULL = unknown (NEVER coerce NULL to 0.0).

Reference Time Alignment: Within a documented synchronization_group: t_ref = t_local + time_offset_seconds.

Unified Uncertainty Margin: U_total = eps_src + eps_tgt + u_sync, where u_sync = 0 for same recording, and u_sync = u_off_src + u_off_tgt for two recordings in the same synchronization_group.

Candidate Scope vs. UNSUPPORTED: Pairs outside the candidate scope produce NO row in event_relation. Absence of a row MUST NEVER be interpreted as UNSUPPORTED.

Three-State Decision:

SUPPORTED: Valid comparison basis + required uncertainty margins known + support criteria met outside U_total + no unresolved competing candidate or contradiction.

UNRESOLVED: Candidate pair cannot be reliably decided (missing sync/coverage/uncertainty, overlap/gap within U_total, competing candidates within competition margin, or unresolved evidence conflict).

UNSUPPORTED: Complete valid comparison basis proves support criteria are not met (e.g., clearly disjoint intervals under documented sync, or documented disjoint spatial coverage incompatible with timing).

Incremental Updates:

Path A (New Batch): Validate files (isolate corrupt files without aborting batch), run detector only on new valid files, aggregate detections into EventRecord, re-evaluate only new candidate pairs and affected existing relations in-place.

Path B (Sync/Coverage Metadata Update): Re-evaluate affected relations in-place WITHOUT re-running video detection.

Consistency Requirement: Automated final relation states after incremental updates MUST match full recalculation under identical EventRecords and settings.

Review Independence: Automated updates never overwrite review_decision. Derive UI review state dynamically: NOT_REVIEWED, REVIEWED_STABLE, or NEEDS_REREVIEW (when a material automated change occurs at or after the latest reviewed_at).

8. Baseline Matcher (For Chapter 4 Comparison)
Accepts the same EventRecord set and documented sync offsets.

Binary temporal rule only (same event_type within configurable temporal window -> linked / not linked).

No UNRESOLVED state, no competing-candidate check, no RelationEvidence, no ChangeRecord.


---

## 3. البرومبت الأول لإعطائه مباشرةً لـ Antigravity (Hydrogen)

بعد حفظ `SPEC.md` و`requirements.txt` في مجلد `ravel`، افتح المجلد في **Antigravity** وأعطه هذا البرومبت كما هو لتنفيذ **المرحلة 0** فقط بدقة ودون تشعّب:

```text
Read SPEC.md thoroughly first. We are starting Phase 0 (Project Scaffolding & Domain Layer ONLY).

Your tasks for this step:
1. Create the exact folder structure defined in SPEC.md (`src/domain`, `src/data`, `src/analysis`, `src/association`, `src/services`, `src/ui`, `tests`) with proper `__init__.py` files.
2. Create `pyproject.toml` configured for Python 3.11+ and `pytest` (so `src` imports work cleanly).
3. Create `DEVLOG.md` with a concise Phase 0 entry template.
4. Implement `src/domain/enums.py` with all 11 canonical Enums defined in Section 4 of `SPEC.md` (using `str, Enum` for clean SQLite/JSON serialization).
5. Implement `src/domain/models.py` with typed `@dataclass` definitions for all 12 domain entities defined in Section 5 of `SPEC.md`, plus a `ReviewDisplayState` enum (`NOT_REVIEWED`, `REVIEWED_STABLE`, `NEEDS_REREVIEW`).
6. Implement `tests/test_domain.py` to verify all enums, dataclass instantiations, and default/nullable field semantics (especially distinguishing `time_uncertainty=0.0` vs `None`).

Strict boundaries for Phase 0:
- Do NOT write SQLite/SQL code, video/OpenCV/PyTorch code, or PySide6 UI code yet.
- Keep everything strictly aligned with `SPEC.md` naming.
- Run `pytest` at the end and confirm all tests pass.