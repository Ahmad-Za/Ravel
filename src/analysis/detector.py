"""Event detector interfaces and deterministic mock implementation.

This module operates purely in memory and never imports sqlite3 or src.data.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence


@dataclass(frozen=True)
class RawDetection:
    """Raw temporal detection segment emitted by an EventDetector."""

    detected_class: str
    start_time: float
    end_time: float
    confidence: float

    def __post_init__(self) -> None:
        if not self.detected_class or not self.detected_class.strip():
            raise ValueError("detected_class must be a non-empty string")
        if self.start_time < 0.0:
            raise ValueError(
                f"start_time must be >= 0.0, got {self.start_time}"
            )
        if self.end_time < self.start_time:
            raise ValueError(
                f"end_time ({self.end_time}) must be >= start_time ({self.start_time})"
            )
        if not (0.0 <= self.confidence <= 1.0):
            raise ValueError(
                f"confidence must be between 0.0 and 1.0, got {self.confidence}"
            )


class EventDetector(ABC):
    """Abstract base class for video event detectors."""

    @property
    @abstractmethod
    def model_name(self) -> str:
        """Human-readable detector model name."""

    @property
    @abstractmethod
    def model_version(self) -> str:
        """Detector model version string."""

    @property
    @abstractmethod
    def model_settings(self) -> dict[str, Any]:
        """Serializable dictionary of detector configuration settings."""

    @abstractmethod
    def detect(
        self,
        video_path: Path,
        recording_id: str,
        duration_seconds: float,
        fps: float | None = None,
    ) -> list[RawDetection]:
        """Run event detection on a read-only video file and return raw detections."""


FallbackSource = (
    Sequence[RawDetection]
    | Callable[[Path, str, float, float | None], Sequence[RawDetection]]
)


class MockEventDetector(EventDetector):
    """Deterministic, configurable EventDetector for Phases 0-2 testing."""

    def __init__(
        self,
        detections_by_key: Mapping[str, Sequence[RawDetection]] | None = None,
        fallback: FallbackSource | None = None,
        *,
        clamp_to_duration: bool = True,
        model_name: str = "MockEventDetector",
        model_version: str = "1.0.0",
        model_settings: dict[str, Any] | None = None,
    ) -> None:
        self._detections_by_key: dict[str, list[RawDetection]] = {
            key: list(value) for key, value in (detections_by_key or {}).items()
        }
        self._fallback = fallback
        self._clamp_to_duration = clamp_to_duration
        self._model_name = model_name
        self._model_version = model_version
        self._model_settings = (
            dict(model_settings)
            if model_settings is not None
            else {
                "mode": "deterministic_mock",
                "clamp_to_duration": clamp_to_duration,
            }
        )

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def model_version(self) -> str:
        return self._model_version

    @property
    def model_settings(self) -> dict[str, Any]:
        return dict(self._model_settings)

    def detect(
        self,
        video_path: Path,
        recording_id: str,
        duration_seconds: float,
        fps: float | None = None,
    ) -> list[RawDetection]:
        if duration_seconds < 0.0:
            raise ValueError(
                f"duration_seconds must be >= 0.0, got {duration_seconds}"
            )

        path_obj = Path(video_path)
        raw_items = self._resolve_raw_detections(
            path_obj, recording_id, duration_seconds, fps
        )
        return self._validate_and_normalize(raw_items, duration_seconds)

    def _resolve_raw_detections(
        self,
        video_path: Path,
        recording_id: str,
        duration_seconds: float,
        fps: float | None,
    ) -> Sequence[RawDetection]:
        candidate_keys = [
            recording_id,
            str(video_path),
            str(video_path.resolve()),
            video_path.name,
        ]
        for key in candidate_keys:
            if key in self._detections_by_key:
                return self._detections_by_key[key]

        if self._fallback is None:
            return []
        if callable(self._fallback):
            return self._fallback(video_path, recording_id, duration_seconds, fps)
        return self._fallback

    def _validate_and_normalize(
        self,
        detections: Sequence[RawDetection],
        duration_seconds: float,
    ) -> list[RawDetection]:
        validated: list[RawDetection] = []
        for det in detections:
            if det.end_time <= duration_seconds:
                validated.append(det)
                continue

            if not self._clamp_to_duration:
                raise ValueError(
                    f"Detection interval [{det.start_time}, {det.end_time}] exceeds "
                    f"recording duration {duration_seconds}s"
                )

            if det.start_time > duration_seconds:
                # Detection lies completely beyond recording duration; drop when clamping.
                continue

            validated.append(
                RawDetection(
                    detected_class=det.detected_class,
                    start_time=det.start_time,
                    end_time=duration_seconds,
                    confidence=det.confidence,
                )
            )
        return validated
