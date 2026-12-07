"""Tests for Phase 2A in-memory video analysis layer (src/analysis/)."""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path

import cv2
import numpy as np
import pytest

from src.analysis import (
    AggregatedEvent,
    AggregationConfig,
    EventDetector,
    MockEventDetector,
    RawDetection,
    RecordingAnalysisResult,
    VideoAnalysisService,
    VideoMetadata,
    VideoValidationResult,
)
from src.domain.enums import CreationMethod


def _create_synthetic_video(
    path: Path,
    *,
    fps: float = 10.0,
    frame_count: int = 30,
    width: int = 64,
    height: int = 48,
) -> Path:
    """Create a tiny synthetic AVI video using OpenCV MJPG codec."""
    fourcc = cv2.VideoWriter_fourcc(*"MJPG")
    writer = cv2.VideoWriter(str(path), fourcc, fps, (width, height))
    assert writer.isOpened(), "OpenCV VideoWriter failed to open"
    try:
        for idx in range(frame_count):
            frame = np.full((height, width, 3), fill_value=(idx * 7) % 255, dtype=np.uint8)
            writer.write(frame)
    finally:
        writer.release()
    return path


def test_raw_detection_validation() -> None:
    valid = RawDetection(
        detected_class="fight",
        start_time=1.0,
        end_time=3.5,
        confidence=0.85,
    )
    assert valid.detected_class == "fight"

    with pytest.raises(ValueError):
        RawDetection(detected_class="   ", start_time=0.0, end_time=1.0, confidence=0.5)
    with pytest.raises(ValueError):
        RawDetection(detected_class="fight", start_time=-0.1, end_time=1.0, confidence=0.5)
    with pytest.raises(ValueError):
        RawDetection(detected_class="fight", start_time=2.0, end_time=1.0, confidence=0.5)
    with pytest.raises(ValueError):
        RawDetection(detected_class="fight", start_time=0.0, end_time=1.0, confidence=1.01)
    with pytest.raises(ValueError):
        RawDetection(detected_class="fight", start_time=0.0, end_time=1.0, confidence=-0.01)


def test_validate_and_inspect_real_synthetic_video_is_readonly(tmp_path: Path) -> None:
    video_path = _create_synthetic_video(
        tmp_path / "cam01_sample.avi",
        fps=10.0,
        frame_count=30,
        width=64,
        height=48,
    )
    original_bytes = video_path.read_bytes()
    expected_hash = hashlib.sha256(original_bytes).hexdigest()

    service = VideoAnalysisService(detector=MockEventDetector())
    result = service.validate_and_inspect(video_path)

    assert isinstance(result, VideoValidationResult)
    assert result.is_valid is True
    assert result.error_message is None
    assert isinstance(result.metadata, VideoMetadata)
    assert result.metadata.original_filename == "cam01_sample.avi"
    assert result.metadata.fps == pytest.approx(10.0, rel=1e-3)
    assert result.metadata.frame_count == 30
    assert result.metadata.duration_seconds == pytest.approx(3.0, rel=1e-3)
    assert result.metadata.width == 64
    assert result.metadata.height == 48
    assert result.metadata.file_hash == expected_hash

    # Verify source video bytes and hash are untouched
    after_bytes = video_path.read_bytes()
    assert after_bytes == original_bytes
    assert hashlib.sha256(after_bytes).hexdigest() == expected_hash


def test_validate_and_inspect_isolates_corrupt_empty_and_missing_files(
    tmp_path: Path,
) -> None:
    service = VideoAnalysisService(detector=MockEventDetector())

    missing_path = tmp_path / "does_not_exist.avi"
    missing_res = service.validate_and_inspect(missing_path)
    assert missing_res.is_valid is False
    assert missing_res.metadata is None
    assert missing_res.error_message is not None
    assert "does not exist" in missing_res.error_message

    empty_path = tmp_path / "empty.avi"
    empty_path.write_bytes(b"")
    empty_res = service.validate_and_inspect(empty_path)
    assert empty_res.is_valid is False
    assert empty_res.metadata is None
    assert empty_res.error_message is not None
    assert "empty" in empty_res.error_message.lower()

    corrupt_path = tmp_path / "corrupt.avi"
    corrupt_path.write_bytes(b"\x00\xff\x13\x37not-a-valid-video-stream" * 32)
    corrupt_res = service.validate_and_inspect(corrupt_path)
    assert corrupt_res.is_valid is False
    assert corrupt_res.metadata is None
    assert corrupt_res.error_message is not None

    # analyze_recording must also isolate corrupt files without raising
    analysis_res = service.analyze_recording(
        recording_id="rec-corrupt",
        video_path=corrupt_path,
        processing_run_recording_id="prr-corrupt",
    )
    assert isinstance(analysis_res, RecordingAnalysisResult)
    assert analysis_res.is_valid is False
    assert analysis_res.metadata is None
    assert analysis_res.detections == []
    assert analysis_res.aggregated_events == []
    assert analysis_res.error_message == corrupt_res.error_message


def test_mock_event_detector_deterministic_lookup_and_duration_validation(
    tmp_path: Path,
) -> None:
    det_by_id = [RawDetection("fight", 1.0, 2.5, 0.9)]
    det_by_name = [RawDetection("assault", 0.5, 4.5, 0.8)]
    det_by_path = [RawDetection("fight", 0.0, 1.0, 0.7)]
    full_path = tmp_path / "by_full_path.avi"

    detector = MockEventDetector(
        detections_by_key={
            "rec-1": det_by_id,
            "by_name.avi": det_by_name,
            str(full_path): det_by_path,
        },
        fallback=[RawDetection("fight", 0.2, 0.8, 0.6)],
        clamp_to_duration=True,
    )
    assert isinstance(detector, EventDetector)
    assert detector.model_name == "MockEventDetector"
    assert detector.model_version == "1.0.0"
    assert detector.model_settings["mode"] == "deterministic_mock"

    # Lookup by recording_id
    assert detector.detect(tmp_path / "any.avi", "rec-1", 5.0) == det_by_id
    # Lookup by full path
    assert detector.detect(full_path, "rec-other", 5.0) == det_by_path
    # Lookup by filename + clamping to duration=3.0
    clamped = detector.detect(tmp_path / "by_name.avi", "rec-2", 3.0)
    assert clamped == [RawDetection("assault", 0.5, 3.0, 0.8)]
    # Fallback
    assert detector.detect(tmp_path / "unknown.avi", "rec-unknown", 5.0) == [
        RawDetection("fight", 0.2, 0.8, 0.6)
    ]

    # Non-clamping mode raises cleanly when detection exceeds duration
    strict_detector = MockEventDetector(
        detections_by_key={"rec-1": [RawDetection("fight", 1.0, 6.0, 0.9)]},
        clamp_to_duration=False,
    )
    with pytest.raises(ValueError, match="exceeds recording duration"):
        strict_detector.detect(tmp_path / "any.avi", "rec-1", 5.0)


def test_aggregation_merges_separates_filters_and_preserves_uncertainty() -> None:
    config = AggregationConfig(
        min_confidence=0.6,
        merge_gap_seconds=2.0,
        default_time_uncertainty=None,
    )
    service = VideoAnalysisService(
        detector=MockEventDetector(),
        aggregation_config=config,
    )

    raw_detections = [
        # Below threshold -> retained in detections with event_id=None, not aggregated
        RawDetection("fight", 0.5, 1.0, 0.4),
        # Group 1 ("fight"): [2.0, 4.0] and [5.5, 7.0] -> gap 1.5 <= 2.0 -> merged [2.0, 7.0]
        # Highest confidence is [5.5, 7.0] (0.95), midpoint=6.25, at 10 fps -> key_frame=62 or 63
        RawDetection("fight", 5.5, 7.0, 0.95),
        RawDetection("fight", 2.0, 4.0, 0.75),
        # Group 2 ("fight"): [10.0, 12.0] -> gap 3.0 > 2.0 -> separate event
        RawDetection("fight", 10.0, 12.0, 0.80),
        # Different class ("assault"): [2.5, 4.5] -> never merged with "fight"
        RawDetection("assault", 2.5, 4.5, 0.88),
    ]

    detections, aggregated_events = service.aggregate_detections(
        recording_id="rec-1",
        processing_run_recording_id="prr-1",
        raw_detections=raw_detections,
        fps=10.0,
        created_at="2026-12-07T06:00:00Z",
    )

    assert len(detections) == 5
    unlinked = [d for d in detections if d.event_id is None]
    assert len(unlinked) == 1
    assert unlinked[0].confidence == 0.4

    assert len(aggregated_events) == 3
    assert all(isinstance(ae, AggregatedEvent) for ae in aggregated_events)

    # Sorted by class: "assault" then "fight"
    assault_agg = aggregated_events[0]
    assert assault_agg.event_record.event_type == "assault"
    assert assault_agg.event_record.start_time == 2.5
    assert assault_agg.event_record.end_time == 4.5
    assert assault_agg.event_record.key_frame_number == 35  # midpoint 3.5 * 10
    assert assault_agg.event_record.time_uncertainty is None
    assert assault_agg.event_record.creation_method == CreationMethod.AUTOMATED
    assert len(assault_agg.detections) == 1
    assert assault_agg.detections[0].event_id == assault_agg.event_record.event_id

    fight_agg_1 = aggregated_events[1]
    assert fight_agg_1.event_record.event_type == "fight"
    assert fight_agg_1.event_record.start_time == 2.0
    assert fight_agg_1.event_record.end_time == 7.0
    assert fight_agg_1.event_record.key_frame_number == round(6.25 * 10.0)
    assert fight_agg_1.event_record.time_uncertainty is None
    assert len(fight_agg_1.detections) == 2
    assert all(
        d.event_id == fight_agg_1.event_record.event_id
        for d in fight_agg_1.detections
    )

    fight_agg_2 = aggregated_events[2]
    assert fight_agg_2.event_record.event_type == "fight"
    assert fight_agg_2.event_record.start_time == 10.0
    assert fight_agg_2.event_record.end_time == 12.0
    assert fight_agg_2.event_record.key_frame_number == 110


def test_aggregation_preserves_exact_zero_uncertainty_and_none_fps() -> None:
    service = VideoAnalysisService(
        detector=MockEventDetector(),
        aggregation_config=AggregationConfig(default_time_uncertainty=0.0),
    )
    detections, aggregated = service.aggregate_detections(
        recording_id="rec-zero",
        processing_run_recording_id="prr-zero",
        raw_detections=[RawDetection("fight", 1.0, 2.0, 0.9)],
        fps=None,
        created_at="2026-12-07T06:00:00Z",
    )
    assert len(detections) == 1
    assert len(aggregated) == 1
    rec = aggregated[0].event_record
    assert rec.time_uncertainty == 0.0
    assert rec.time_uncertainty is not None
    assert rec.key_frame_number is None


def test_analyze_recording_end_to_end_with_synthetic_video(tmp_path: Path) -> None:
    video_path = _create_synthetic_video(
        tmp_path / "cam02.avi",
        fps=10.0,
        frame_count=40,  # 4.0 seconds
    )
    detector = MockEventDetector(
        detections_by_key={
            "rec-cam02": [
                RawDetection("fight", 0.5, 1.5, 0.85),
                RawDetection("fight", 2.5, 3.5, 0.92),
            ]
        }
    )
    service = VideoAnalysisService(
        detector=detector,
        aggregation_config=AggregationConfig(merge_gap_seconds=1.0),
    )

    result = service.analyze_recording(
        recording_id="rec-cam02",
        video_path=video_path,
        processing_run_recording_id="prr-cam02",
        created_at="2026-12-07T06:00:00Z",
    )
    assert result.is_valid is True
    assert result.error_message is None
    assert result.metadata is not None
    assert result.metadata.duration_seconds == pytest.approx(4.0, rel=1e-3)
    assert len(result.detections) == 2
    assert len(result.aggregated_events) == 1
    assert result.aggregated_events[0].event_record.start_time == 0.5
    assert result.aggregated_events[0].event_record.end_time == 3.5


def test_analysis_layer_has_no_sqlite_or_data_imports() -> None:
    analysis_dir = Path(__file__).resolve().parents[1] / "src" / "analysis"
    py_files = sorted(analysis_dir.glob("*.py"))
    assert len(py_files) >= 3

    forbidden_roots = {"sqlite3", "torch", "torchvision"}
    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    assert top not in forbidden_roots, f"{py_file} imports {alias.name}"
                    assert not alias.name.startswith("src.data"), (
                        f"{py_file} imports {alias.name}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".")[0]
                assert top not in forbidden_roots, f"{py_file} imports {node.module}"
                assert not node.module.startswith("src.data"), (
                    f"{py_file} imports {node.module}"
                )
