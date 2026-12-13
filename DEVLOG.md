# RAVEL Development Log

## Phase 0 — Project Scaffolding & Domain Layer
- **Date:** 2026-12-07
- **Status:** Completed
- **Summary:**
  - Created layered package structure (`src/domain`, `src/data`, `src/analysis`, `src/association`, `src/services`, `src/ui`, `tests`) with `__init__.py` modules.
  - Added `pyproject.toml` targeting Python 3.11+ with `pytest` configured (`pythonpath = ["."]`).
  - Implemented all 11 canonical `str, Enum` classes plus `ReviewDisplayState` in `src/domain/enums.py`.
  - Implemented typed `@dataclass` domain models for all 12 tables in `src/domain/models.py`, preserving nullable field semantics (`Optional[...]` defaulting to `None`, keeping `time_uncertainty=None` distinct from `0.0`).
  - Added unit tests in `tests/test_domain.py` and verified all tests pass with `pytest`.

## Phase 1 — Data Persistence Layer
- **Date:** 2026-12-07
- **Status:** Completed
- **Summary:**
  - Audited `src/data/schema.sql` against `SPEC.md` and `src/domain/models.py` (verified 12 `STRICT` tables, 21 foreign keys, append-only triggers, `SAME_INCIDENT` trigger, and project-isolation triggers).
  - Implemented custom persistence exceptions in `src/data/exceptions.py` (`RepositoryError`, `NotFoundError`, `IntegrityViolationError`, `ProjectIsolationError`, `AppendOnlyViolationError`).
  - Implemented `ContextualMemoryRepository` in `src/data/repository.py` (exported via `src/data/__init__.py`) with `PRAGMA foreign_keys = ON`, WAL mode for file-backed DBs, nested `SAVEPOINT`-aware `transaction()`, strict ISO-8601 UTC timestamp validation, symmetric relation canonicalization, atomic audit logging, and dynamic `ReviewDisplayState` derivation.
  - Added comprehensive repository tests in `tests/test_repository.py` and verified all 17 Phase 0 + Phase 1 tests pass with `pytest`.

## Phase 2A — In-Memory Video Analysis Layer
- **Date:** 2026-12-07
- **Status:** Completed
- **Summary:**
  - Implemented `RawDetection`, `EventDetector` (ABC), and deterministic `MockEventDetector` in `src/analysis/detector.py` with interval/confidence validation and configurable duration clamping.
  - Implemented `VideoAnalysisService` and typed dataclasses (`VideoMetadata`, `VideoValidationResult`, `AggregationConfig`, `AggregatedEvent`, `RecordingAnalysisResult`) in `src/analysis/video_service.py` with read-only SHA-256 hashing, OpenCV `VideoCapture` metadata extraction, corrupt/missing file isolation, confidence filtering, class-grouped gap-based merging, `key_frame_number` calculation, and `time_uncertainty=None` vs `0.0` preservation.
  - Exported public analysis symbols from `src/analysis/__init__.py`.
  - Added comprehensive unit and synthetic-video tests in `tests/test_analysis.py`, including AST import checks confirming `src/analysis/` has zero `sqlite3`, `src.data`, or `torch` dependencies.

## Phase 2B — Contextual Association Engine & Baseline Matcher
- **Date:** 2026-12-07
- **Status:** Completed
- **Summary:**
  - Implemented `AssociationConfig` and `BaselineConfig` in `src/association/config.py`, and in-memory `AssociationContext`, `EvaluatedRelation`, and `BaselineLink` in `src/association/models.py`.
  - Implemented `EventAssociationService` in `src/association/service.py` with reference-time alignment, $U_{total} = \varepsilon_a + \varepsilon_b + u_{sync}$ propagation (preserving `None` vs `0.0`), JSON/zone `coverage_info` classification (`OVERLAPPING`, `DISJOINT`, `UNKNOWN`), candidate-scope filtering, pairwise-only evaluation (no automatic transitivity), `COMPETING_CANDIDATE` detection, and incremental parity (`evaluate_for_events` vs `evaluate_all`).
  - Implemented `BaselineMatcher` in `src/association/baseline_matcher.py` per `SPEC.md` Section 8 (binary temporal window matching only, no `UNRESOLVED` or evidence).
  - Exported public symbols via `src/association/__init__.py` and added comprehensive tests in `tests/test_association.py` (including AST import isolation checks).

## Phase 3 — Application Service Layer
- **Date:** 2026-12-14
- **Status:** Completed
- **Summary:**
  - Implemented typed service DTOs (`PlaybackReference`, `NewRecordingSpec`, `BatchProcessingSummary`, `IncrementalUpdateSummary`, `RelationDetail`, `EventDetail`) in `src/services/models.py` and service exceptions (`ServiceError`, `ServiceValidationError`, `VideoValidationError`) in `src/services/exceptions.py`.
  - Implemented shared orchestration helpers in `src/services/_shared.py` for project `AssociationContext` assembly, per-recording fault-isolated analysis persistence, candidate/competing-candidate neighborhood expansion, and in-place relation reconciliation respecting `ON DELETE RESTRICT` and append-only audit logs.
  - Implemented `ProjectRecordingService`, `BatchProcessingService`, `IncrementalUpdateService` (Path A new recordings & Path B metadata updates with zero detector invocations), and `ReviewService` (append-only review/audit queries with dynamic `NEEDS_REREVIEW` consistency), exported via `src/services/__init__.py`.
  - Added integration tests in `tests/test_services.py` verifying batch fault isolation, Path A competing-candidate re-evaluation, Path B zero-detector updates, incremental-vs-full parity, review independence and `NEEDS_REREVIEW` lifecycle, baseline matching, UI query DTOs, and AST architectural import guardrails. All 39 tests across Phases 0–3 pass cleanly with `pytest`.
