"""Service-layer exceptions for RAVEL."""

from __future__ import annotations


class ServiceError(Exception):
    """Base exception for application service layer errors."""


class ServiceValidationError(ServiceError):
    """Raised when service input arguments fail domain/business validation."""


class VideoValidationError(ServiceError):
    """Raised when a local video file fails read-only validation or inspection."""

    def __init__(self, file_path: str, error_message: str) -> None:
        self.file_path = file_path
        self.error_message = error_message
        super().__init__(error_message)
