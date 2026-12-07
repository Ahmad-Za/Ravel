"""Custom persistence exceptions for RAVEL's SQLite repository layer."""


class RepositoryError(Exception):
    """Base exception for all data persistence errors."""


class NotFoundError(RepositoryError):
    """Raised when a requested entity does not exist."""


class IntegrityViolationError(RepositoryError):
    """Raised when a database constraint, validation rule, or FK policy fails."""


class ProjectIsolationError(IntegrityViolationError):
    """Raised when an operation attempts to link records across different projects."""


class AppendOnlyViolationError(IntegrityViolationError):
    """Raised when an UPDATE or DELETE is attempted on an append-only table."""
