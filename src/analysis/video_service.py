"""In-memory video validation, metadata extraction, and detection aggregation.

This module operates purely in memory, opens source videos strictly in read-only
mode, and never imports sqlite3 or src.data.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import math
from pathlib import Path
from typing import Any, Callable, Mapping
from uuid import uuid4

from src.analysis.detector import EventDetector, RawDetection
from src.domain.enums import CreationMethod
from src.domain.models import EventDetection, EventRecord


@dataclass(frozen=True)
class VideoMetadata:
    """Read-only technical metadata and content hash for a video file."""

    file_path: str
    original_filename: str
    duration_seconds: float
    fps: float | None
    frame_count: int | None
    width: int | None
    height: int | None
    file_hash: str


@dataclass(frozen=True)
class VideoValidationResult:
    """Outcome of validating and inspecting a local video file."""

    is_valid: bool
    metadata: VideoMetadata | None
    error_message: str | None


@dataclass(frozen=True)
class AggregationConfig:
    """Configuration for aggregating RawDetections into EventRecords."""

    min_confidence: float = 0.5
    merge_gap_seconds: float = 2.0
    default_time_uncertainty: float | None = None

    @classmethod
    def from_window_grid(cls, window_seconds: float, stride_seconds: float, *,
                         min_confidence: float = 0.5, merge_gap_seconds: float = 2.0):
        """Opt-in resolution estimate for windows, not calibrated detection error.

        Allow one window for within-clip ambiguity plus one sampling step.
        Validate against hand-labelled boundaries before using in experiments.
        """
        if not all(math.isfinite(x) and x > 0 for x in (window_seconds, stride_seconds)):
            raise ValueError("Window and stride must be finite and positive")
        return cls(min_confidence=min_confidence, merge_gap_seconds=merge_gap_seconds,
                   default_time_uncertainty=window_seconds + stride_seconds)

    def __post_init__(self) -> None:
        if not (0.0 <= self.min_confidence <= 1.0):
            raise ValueError(
                f"min_confidence must be between 0.0 and 1.0, got {self.min_confidence}"
            )
        if self.merge_gap_seconds < 0.0:
            raise ValueError(
                f"merge_gap_seconds must be >= 0.0, got {self.merge_gap_seconds}"
            )
        if (
            self.default_time_uncertainty is not None
            and not (0 <= self.default_time_uncertainty < math.inf)
        ):
            raise ValueError(
                "default_time_uncertainty must be >= 0.0 when provided, "
                f"got {self.default_time_uncertainty}"
            )


@dataclass
class AggregatedEvent:
    """In-memory link between an EventRecord and its contributing EventDetections."""

    event_record: EventRecord
    detections: list[EventDetection]


@dataclass
class RecordingAnalysisResult:
    """Complete in-memory analysis output for a single video recording."""

    recording_id: str
    is_valid: bool
    metadata: VideoMetadata | None
    detections: list[EventDetection]
    aggregated_events: list[AggregatedEvent]
    error_message: str | None


MetadataExtractor = Callable[[Path], Mapping[str, Any]]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _compute_sha256_readonly(file_path: Path, chunk_size: int = 65536) -> str:
    digest = hashlib.sha256()
    with file_path.open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _extract_metadata_with_opencv(file_path: Path) -> dict[str, Any]:
    """Inspect a video file in read-only mode using OpenCV VideoCapture."""
    import cv2  # Imported lazily so pure-unit callers with mock extractors stay light

    cap = cv2.VideoCapture(str(file_path))
    try:
        if not cap.isOpened():
            raise ValueError(f"Unable to open video stream: {file_path}")

        raw_fps = cap.get(cv2.CAP_PROP_FPS)
        raw_frames = cap.get(cv2.CAP_PROP_FRAME_COUNT)
        raw_width = cap.get(cv2.CAP_PROP_FRAME_WIDTH)
        raw_height = cap.get(cv2.CAP_PROP_FRAME_HEIGHT)

        fps = (
            float(raw_fps)
            if raw_fps is not None and math.isfinite(raw_fps) and raw_fps > 0.0
            else None
        )
        frame_count = (
            int(round(raw_frames))
            if raw_frames is not None
            and math.isfinite(raw_frames)
            and raw_frames > 0.0
            else None
        )
        width = (
            int(round(raw_width))
            if raw_width is not None and math.isfinite(raw_width) and raw_width > 0.0
            else None
        )
        height = (
            int(round(raw_height))
            if raw_height is not None
            and math.isfinite(raw_height)
            and raw_height > 0.0
            else None
        )

        # Verify at least one frame can be decoded so corrupt payloads fail cleanly.
        has_frame, _ = cap.read()
        if not has_frame:
            raise ValueError(f"Video contains no decodable frames: {file_path}")

        if fps is None or frame_count is None:
            raise ValueError(
                f"Video metadata missing valid fps ({fps}) or frame_count ({frame_count})"
            )

        duration_seconds = float(frame_count) / fps
        if not math.isfinite(duration_seconds) or duration_seconds <= 0.0:
            raise ValueError(
                f"Computed invalid video duration ({duration_seconds}) for {file_path}"
            )

        return {
            "duration_seconds": duration_seconds,
            "fps": fps,
            "frame_count": frame_count,
            "width": width,
            "height": height,
        }
    finally:
        cap.release()


class VideoAnalysisService:
    """Coordinates read-only video validation, event detection, and aggregation."""

    def __init__(
        self,
        detector: EventDetector,
        aggregation_config: AggregationConfig | None = None,
        metadata_extractor: MetadataExtractor | None = None,
    ) -> None:
        self._detector = detector
        self._config = aggregation_config or AggregationConfig()
        self._metadata_extractor = metadata_extractor or _extract_metadata_with_opencv

    @property
    def detector(self) -> EventDetector:
        return self._detector

    @property
    def aggregation_config(self) -> AggregationConfig:
        return self._config

    def validate_and_inspect(self, video_path: str | Path) -> VideoValidationResult:
        """Validate file readability, compute SHA-256 hash, and extract metadata."""
        path = Path(video_path)
        try:
            if not path.exists():
                return VideoValidationResult(
                    is_valid=False,
                    metadata=None,
                    error_message=f"Video file does not exist: {path}",
                )
            if not path.is_file():
                return VideoValidationResult(
                    is_valid=False,
                    metadata=None,
                    error_message=f"Video path is not a regular file: {path}",
                )
            if path.stat().st_size == 0:
                return VideoValidationResult(
                    is_valid=False,
                    metadata=None,
                    error_message=f"Video file is empty: {path}",
                )

            file_hash = _compute_sha256_readonly(path)
            raw_meta = self._metadata_extractor(path)

            duration_seconds = float(raw_meta["duration_seconds"])
            if not math.isfinite(duration_seconds) or duration_seconds <= 0.0:
                return VideoValidationResult(
                    is_valid=False,
                    metadata=None,
                    error_message=(
                        f"Invalid video duration ({duration_seconds}) for: {path}"
                    ),
                )

            fps_val = raw_meta.get("fps")
            fps = float(fps_val) if fps_val is not None else None
            frame_count_val = raw_meta.get("frame_count")
            frame_count = int(frame_count_val) if frame_count_val is not None else None
            width_val = raw_meta.get("width")
            width = int(width_val) if width_val is not None else None
            height_val = raw_meta.get("height")
            height = int(height_val) if height_val is not None else None

            metadata = VideoMetadata(
                file_path=str(path),
                original_filename=path.name,
                duration_seconds=duration_seconds,
                fps=fps,
                frame_count=frame_count,
                width=width,
                height=height,
                file_hash=file_hash,
            )
            return VideoValidationResult(
                is_valid=True,
                metadata=metadata,
                error_message=None,
            )
        except Exception as exc:  # noqa: BLE001 — isolate corrupt/unreadable files
            return VideoValidationResult(
                is_valid=False,
                metadata=None,
                error_message=f"Failed to inspect video '{path}': {exc}",
            )

    def aggregate_detections(
        self,
        recording_id: str,
        processing_run_recording_id: str,
        raw_detections: list[RawDetection],
        fps: float | None = None,
        created_at: str | None = None,
    ) -> tuple[list[EventDetection], list[AggregatedEvent]]:
        """Convert raw detections to EventDetections and merge qualifying segments.

        All raw detections are preserved as EventDetection instances. Only detections
        with ``confidence >= config.min_confidence`` participate in EventRecord
        aggregation; below-threshold detections remain unlinked (``event_id=None``).
        """
        resolved_created_at = created_at or _utc_now_iso()

        all_detections: list[EventDetection] = [
            EventDetection(
                detection_id=str(uuid4()),
                processing_run_recording_id=processing_run_recording_id,
                detected_class=raw.detected_class,
                start_time=raw.start_time,
                end_time=raw.end_time,
                confidence=raw.confidence,
                event_id=None,
            )
            for raw in raw_detections
        ]

        qualifying = [
            det
            for det in all_detections
            if det.confidence >= self._config.min_confidence
        ]

        by_class: dict[str, list[EventDetection]] = {}
        for det in qualifying:
            by_class.setdefault(det.detected_class, []).append(det)

        aggregated_events: list[AggregatedEvent] = []
        valid_fps = (
            fps is not None and math.isfinite(fps) and fps > 0.0
        )

        for detected_class in sorted(by_class):
            class_detections = sorted(
                by_class[detected_class],
                key=lambda d: (d.start_time, d.end_time),
            )

            groups: list[list[EventDetection]] = []
            current_group: list[EventDetection] = [class_detections[0]]
            current_end = class_detections[0].end_time

            for det in class_detections[1:]:
                if det.start_time - current_end <= self._config.merge_gap_seconds:
                    current_group.append(det)
                    current_end = max(current_end, det.end_time)
                else:
                    groups.append(current_group)
                    current_group = [det]
                    current_end = det.end_time
            groups.append(current_group)

            for group in groups:
                event_id = str(uuid4())
                for det in group:
                    det.event_id = event_id

                start_time = min(d.start_time for d in group)
                end_time = max(d.end_time for d in group)
                best_det = max(group, key=lambda d: d.confidence)

                if valid_fps:
                    assert fps is not None
                    midpoint = (best_det.start_time + best_det.end_time) / 2.0
                    key_frame_number: int | None = max(0, int(round(midpoint * fps)))
                else:
                    key_frame_number = None

                event_record = EventRecord(
                    event_id=event_id,
                    recording_id=recording_id,
                    event_type=detected_class,
                    description=None,
                    start_time=start_time,
                    end_time=end_time,
                    time_uncertainty=self._config.default_time_uncertainty,
                    key_frame_number=key_frame_number,
                    creation_method=CreationMethod.AUTOMATED,
                    created_at=resolved_created_at,
                )
                aggregated_events.append(
                    AggregatedEvent(event_record=event_record, detections=group)
                )

        return all_detections, aggregated_events

    def analyze_recording(
        self,
        recording_id: str,
        video_path: str | Path,
        processing_run_recording_id: str,
        created_at: str | None = None,
    ) -> RecordingAnalysisResult:
        """Validate a recording, run detection if valid, and aggregate events."""
        validation = self.validate_and_inspect(video_path)
        if not validation.is_valid or validation.metadata is None:
            return RecordingAnalysisResult(
                recording_id=recording_id,
                is_valid=False,
                metadata=None,
                detections=[],
                aggregated_events=[],
                error_message=validation.error_message,
            )

        raw_detections = self._detector.detect(
            video_path=Path(validation.metadata.file_path),
            recording_id=recording_id,
            duration_seconds=validation.metadata.duration_seconds,
            fps=validation.metadata.fps,
        )
        detections, aggregated_events = self.aggregate_detections(
            recording_id=recording_id,
            processing_run_recording_id=processing_run_recording_id,
            raw_detections=raw_detections,
            fps=validation.metadata.fps,
            created_at=created_at,
        )
        return RecordingAnalysisResult(
            recording_id=recording_id,
            is_valid=True,
            metadata=validation.metadata,
            detections=detections,
            aggregated_events=aggregated_events,
            error_message=None,
        )
