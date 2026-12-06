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
