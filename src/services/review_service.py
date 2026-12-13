"""Append-only human review and audit trail service."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional
from uuid import uuid4

from src.data.repository import ContextualMemoryRepository
from src.domain.enums import (
    ChangeSource,
    ChangeType,
    RelationStatus,
    ReviewDecisionType,
    ReviewDisplayState,
)
from src.domain.models import ChangeRecord, ReviewDecision
from src.services._shared import utc_now_str


class ReviewService:
    """Orchestrates append-only human reviews and read-only audit trail queries.

    Exposes NO update or delete operations for reviews or change records.
    """

    def __init__(self, repository: ContextualMemoryRepository) -> None:
        self._repo = repository

    def _resolve_review_timestamp(
        self,
        *,
        event_id: Optional[str] = None,
        relation_id: Optional[str] = None,
        explicit_ts: Optional[str] = None,
    ) -> str:
        if explicit_ts is not None:
            return explicit_ts

        now_str = utc_now_str()
        changes = self._repo.list_change_records(
            event_id=event_id, relation_id=relation_id
        )
        auto_timestamps = [
            ch.created_at
            for ch in changes
            if ch.source == ChangeSource.AUTOMATED
            and ch.change_type != ChangeType.REVIEW_RECORDED
        ]
        if not auto_timestamps:
            return now_str

        latest_auto = max(auto_timestamps)
        if now_str <= latest_auto:
            dt = datetime.strptime(latest_auto, "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=timezone.utc
            ) + timedelta(seconds=1)
            return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        return now_str

    def submit_event_review(
        self,
        event_id: str,
        decision: ReviewDecisionType,
        amended_value: Optional[str] = None,
        reason: Optional[str] = None,
        reviewed_at: Optional[str] = None,
    ) -> ReviewDecision:
        """Atomically record an append-only human review for an EventRecord."""
        resolved_ts = self._resolve_review_timestamp(
            event_id=event_id, explicit_ts=reviewed_at
        )
        review = ReviewDecision(
            review_id=str(uuid4()),
            event_id=event_id,
            relation_id=None,
            decision=decision,
            amended_value=amended_value,
            reason=reason,
            reviewed_at=resolved_ts,
        )
        return self._repo.record_review(review)

    def submit_relation_review(
        self,
        relation_id: str,
        decision: ReviewDecisionType,
        amended_value: Optional[str | RelationStatus] = None,
        reason: Optional[str] = None,
        reviewed_at: Optional[str] = None,
    ) -> ReviewDecision:
        """Atomically record an append-only human review for an EventRelation."""
        normalized_amended = (
            amended_value.value
            if isinstance(amended_value, RelationStatus)
            else amended_value
        )
        resolved_ts = self._resolve_review_timestamp(
            relation_id=relation_id, explicit_ts=reviewed_at
        )
        review = ReviewDecision(
            review_id=str(uuid4()),
            event_id=None,
            relation_id=relation_id,
            decision=decision,
            amended_value=normalized_amended,
            reason=reason,
            reviewed_at=resolved_ts,
        )
        return self._repo.record_review(review)

    def get_event_review_state(self, event_id: str) -> ReviewDisplayState:
        """Derive dynamic UI review display state for an EventRecord."""
        self._repo.get_event_record(event_id)
        return self._repo.get_review_display_state(event_id=event_id)

    def get_relation_review_state(self, relation_id: str) -> ReviewDisplayState:
        """Derive dynamic UI review display state for an EventRelation."""
        self._repo.get_relation(relation_id)
        return self._repo.get_review_display_state(relation_id=relation_id)

    def list_reviews(
        self,
        project_id: Optional[str] = None,
        event_id: Optional[str] = None,
        relation_id: Optional[str] = None,
    ) -> list[ReviewDecision]:
        """List append-only review decisions filtered by project, event, or relation."""
        return self._repo.list_reviews(
            event_id=event_id, relation_id=relation_id, project_id=project_id
        )

    def list_change_records(
        self,
        project_id: Optional[str] = None,
        event_id: Optional[str] = None,
        relation_id: Optional[str] = None,
    ) -> list[ChangeRecord]:
        """List append-only audit change records filtered by project, event, or relation."""
        return self._repo.list_change_records(
            event_id=event_id, relation_id=relation_id, project_id=project_id
        )
