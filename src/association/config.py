"""Configuration dataclasses for contextual association and baseline matching.

This module operates purely in memory and never imports sqlite3 or src.data.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AssociationConfig:
    """Thresholds and margins for uncertainty-aware pairwise event association."""

    same_incident_candidate_window_seconds: float = 30.0
    temp_overlap_candidate_window_seconds: float = 10.0
    temp_before_max_gap_seconds: float = 60.0
    context_related_max_gap_seconds: float = 120.0
    competition_margin_seconds: float = 3.0
    max_cross_zone_travel_seconds: float = 5.0

    def __post_init__(self) -> None:
        fields_to_check = (
            ("same_incident_candidate_window_seconds", self.same_incident_candidate_window_seconds),
            ("temp_overlap_candidate_window_seconds", self.temp_overlap_candidate_window_seconds),
            ("temp_before_max_gap_seconds", self.temp_before_max_gap_seconds),
            ("context_related_max_gap_seconds", self.context_related_max_gap_seconds),
            ("competition_margin_seconds", self.competition_margin_seconds),
            ("max_cross_zone_travel_seconds", self.max_cross_zone_travel_seconds),
        )
        for name, value in fields_to_check:
            if value < 0.0:
                raise ValueError(f"{name} must be >= 0.0, got {value}")


@dataclass(frozen=True)
class BaselineConfig:
    """Configuration for the binary temporal BaselineMatcher (SPEC Section 8)."""

    temporal_window_seconds: float = 10.0
    cross_recording_only: bool = True

    def __post_init__(self) -> None:
        if self.temporal_window_seconds < 0.0:
            raise ValueError(
                f"temporal_window_seconds must be >= 0.0, got {self.temporal_window_seconds}"
            )
