"""Synthetic timeline demo. No video, model, network or existing database needed."""
import argparse
from pathlib import Path

from src.analysis import MockEventDetector, VideoAnalysisService
from src.association import EventAssociationService
from src.data import ContextualMemoryRepository
from src.domain.enums import SyncStatus
from src.domain.models import Camera, SynchronizationGroup, VideoRecording
from src.services import BatchProcessingService, ContextRetrievalService, ProjectRecordingService


def seed(repo):
    video = VideoAnalysisService(MockEventDetector())
    projects = ProjectRecordingService(repo, video)
    projects.create_project("Synthetic review", project_id="demo")
    repo.create_sync_group(SynchronizationGroup(
        "sync", "demo", "Demo clock", "seconds", "synthetic", SyncStatus.SYNCHRONIZED
    ))
    for name, offset in [("A", 0), ("B", 10), ("C", None)]:
        repo.create_camera(Camera(name, "demo", name, "Hall", '{"zone":"hall"}'))
        repo.create_recording(VideoRecording(
            name, "demo", f"synthetic/{name}.mp4", f"{name}.mp4", 300,
            camera_id=name, sync_group_id="sync" if offset is not None else None,
            time_offset_seconds=offset, offset_uncertainty_seconds=0 if offset is not None else None,
        ))
    for key, camera, start, end in [
        ("early", "A", 2, 12), ("focus", "A", 120, 140),
        ("angle", "B", 112, 128), ("late", "A", 275, 295),
        ("no-clock", "C", 120, 140),
    ]:
        projects.create_manual_event(camera, "fight", start, end,
                                     event_id=key, time_uncertainty=0.5)
    BatchProcessingService(repo, video, EventAssociationService()).recalculate_project_relations("demo")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Create a NEW SQLite file (default: memory)")
    args = parser.parse_args()
    if args.output:
        args.output.touch(exist_ok=False)
    repo = ContextualMemoryRepository(str(args.output) if args.output else ":memory:")
    try:
        repo.initialize_schema()
        seed(repo)
        service = ContextRetrievalService(repo)
        t = service.timeline("focus")
        clip = service.playback_window("focus")
        print("Synthetic metadata only | focus: A 120-140 s")
        print("Previous:", t.previous.event_id, "| Next:", t.following.event_id)
        print("Overlap:", [e.event_id for e in t.overlapping])
        print("Unresolved:", [e.event_id for e in t.unresolved])
        print("Playback:", clip.start_time, "-", clip.end_time, "s")
        print("Possible same incident (review required):", len(service.same_incident_candidates("focus")))
    finally:
        repo.close()


if __name__ == "__main__":
    main()
