"""Batch processing orchestration service for video analysis and association."""

from __future__ import annotations

import json
from typing import Optional, Sequence
from uuid import uuid4

from src.analysis.video_service import VideoAnalysisService
from src.association.service import EventAssociationService
from src.data.repository import ContextualMemoryRepository
from src.domain.enums import RunStatus
from src.domain.models import ProcessingRun, ProcessingRunRecording
from src.services._shared import (
    build_association_context,
    process_and_persist_recording,
    reconcile_evaluated_relations,
    resolve_automated_timestamp,
    resolve_project_recordings,
    utc_now_str,
)
from src.services.models import BatchProcessingSummary


class BatchProcessingService:
    """Orchestrates full/targeted batch video analysis and pairwise association."""

    def __init__(
        self,
        repository: ContextualMemoryRepository,
        video_service: VideoAnalysisService,
        association_service: EventAssociationService,
    ) -> None:
        self._repo = repository
        self._video_service = video_service
        self._association_service = association_service

    def run_batch(
        self,
        project_id: str,
        recording_ids: Optional[Sequence[str]] = None,
        run_association: bool = True,
    ) -> BatchProcessingSummary:
        """Analyze recordings in a project with per-recording fault isolation.

        Corrupt or unreadable files are recorded as ``FAILED`` without aborting
        valid recordings. When ``run_association=True`` and events exist,
        evaluates all pairwise relations and reconciles them into the repository
        without modifying any ``review_decision`` rows.
        """
        recordings = resolve_project_recordings(
            self._repo, project_id, recording_ids
        )
        detector = self._video_service.detector
        run = ProcessingRun(
            processing_run_id=str(uuid4()),
            project_id=project_id,
            model_name=detector.model_name,
            model_version=detector.model_version,
            model_settings=json.dumps(detector.model_settings, sort_keys=True),
            run_status=RunStatus.RUNNING,
            started_at=utc_now_str(),
            completed_at=None,
        )
        self._repo.create_processing_run(run)

        run_recordings: list[ProcessingRunRecording] = []
        failed_recordings: dict[str, str] = {}
        new_events_count = 0
        succeeded_count = 0

        for rec in recordings:
            prr, created_ids, err_msg, _ = process_and_persist_recording(
                repository=self._repo,
                video_service=self._video_service,
                processing_run_id=run.processing_run_id,
                recording=rec,
            )
            run_recordings.append(prr)
            if err_msg is not None:
                failed_recordings[rec.recording_id] = err_msg
            else:
                succeeded_count += 1
                new_events_count += len(created_ids)

        if not recordings or not failed_recordings:
            final_status = RunStatus.COMPLETED
        elif succeeded_count > 0:
            final_status = RunStatus.COMPLETED_WITH_ERRORS
        else:
            final_status = RunStatus.FAILED

        final_run = self._repo.update_processing_run_status(
            run.processing_run_id,
            final_status,
            completed_at=utc_now_str(),
        )

        relations_created = 0
        relations_updated = 0
        if run_association:
            context = build_association_context(self._repo, project_id)
            if context.events:
                eval_ts = resolve_automated_timestamp(self._repo, project_id)
                evaluated = self._association_service.evaluate_all(
                    context, evaluated_at=eval_ts
                )
                relations_created, relations_updated = reconcile_evaluated_relations(
                    repository=self._repo,
                    context=context,
                    evaluated_relations=evaluated,
                    evaluated_event_scope=None,
                    timestamp=eval_ts,
                    change_reason=f"Batch association evaluation for run {run.processing_run_id}",
                )

        return BatchProcessingSummary(
            processing_run=final_run,
            run_recordings=run_recordings,
            new_events_count=new_events_count,
            failed_recordings=failed_recordings,
            relations_created=relations_created,
            relations_updated=relations_updated,
        )

    def recalculate_project_relations(self, project_id: str) -> tuple[int, int]:
        """Re-evaluate all pairwise relations for a project from persisted events and metadata."""
        context = build_association_context(self._repo, project_id)
        if not context.events:
            return 0, 0
        eval_ts = resolve_automated_timestamp(self._repo, project_id)
        evaluated = self._association_service.evaluate_all(
            context, evaluated_at=eval_ts
        )
        return reconcile_evaluated_relations(
            repository=self._repo,
            context=context,
            evaluated_relations=evaluated,
            evaluated_event_scope=None,
            timestamp=eval_ts,
            change_reason="Full project relation recalculation",
        )
