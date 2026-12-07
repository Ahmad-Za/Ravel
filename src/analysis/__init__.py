"""Video analysis layer (event detectors and video analysis service)."""

from src.analysis.detector import EventDetector, MockEventDetector, RawDetection
from src.analysis.video_service import (
    AggregatedEvent,
    AggregationConfig,
    RecordingAnalysisResult,
    VideoAnalysisService,
    VideoMetadata,
    VideoValidationResult,
)

__all__ = [
    "AggregatedEvent",
    "AggregationConfig",
    "EventDetector",
    "MockEventDetector",
    "RawDetection",
    "RecordingAnalysisResult",
    "VideoAnalysisService",
    "VideoMetadata",
    "VideoValidationResult",
]
