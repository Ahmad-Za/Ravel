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
