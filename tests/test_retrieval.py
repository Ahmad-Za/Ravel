import pytest

from create_demo_db import seed
from src.analysis import AggregationConfig
from src.data import ContextualMemoryRepository
from src.domain.enums import RelationStatus, RelationType
from src.domain.models import EventRelation
from src.services import ContextRetrievalService

TS = "2026-12-19T00:00:00Z"


@pytest.fixture
def db():
    repo = ContextualMemoryRepository(":memory:")
    try:
        repo.initialize_schema()
        seed(repo)
        yield repo
    finally:
        repo.close()


def test_timeline_crosses_candidate_window_and_aligns_clocks(db):
    service = ContextRetrievalService(db)
    t = service.timeline("focus")
    assert t.previous.event_id == "early"
    assert t.following.event_id == "late"
    assert [e.event_id for e in t.overlapping] == ["angle"]
    assert [e.event_id for e in t.unresolved] == ["no-clock"]
    assert service.timeline("early").previous is None
    assert service.timeline("late").following is None


def test_local_playback(db):
    service = ContextRetrievalService(db)
    assert service.playback_window("early").start_time == 0
    assert service.playback_window("late").end_time == 300
    assert service.playback_window("angle").start_time == 82
    with pytest.raises(ValueError):
        service.playback_window("focus", -1)


@pytest.mark.parametrize("status", list(RelationStatus))
def test_only_direct_supported_links(db, status):
    from dataclasses import replace
    for key in ("a", "b", "c"):
        db.create_event_record(replace(db.get_event_record("early"), event_id=key))
    db.create_relation_with_evidence(EventRelation(
        "edge", "a", "b", RelationType.TEMP_BEFORE, status, "test", TS, TS
    ), [])
    db.create_relation_with_evidence(EventRelation(
        "hop", "b", "c", RelationType.CONTEXT_RELATED,
        RelationStatus.SUPPORTED, "test", TS, TS
    ), [])
    expected = ["b"] if status == RelationStatus.SUPPORTED else []
    assert [e.event_id for e in db.get_connected_events("a")] == expected
    assert not ContextRetrievalService(db).same_incident_candidates("a")


def test_candidates_are_typed_and_symmetric(db):
    service = ContextRetrievalService(db)
    links = service.same_incident_candidates("focus")
    assert len(links) == 1
    assert links == service.same_incident_candidates("angle")
    assert not service.same_incident_candidates("no-clock")


def test_unknown_and_ambiguous_boundaries(db):
    event = db.get_event_record("early")
    for margin in (None, 108):
        event.time_uncertainty = margin
        db.update_event_record(event, reason="test margin")
        t = ContextRetrievalService(db).timeline("focus")
        assert t.previous is None
        assert event.event_id in {e.event_id for e in t.unresolved}


def test_window_estimate_requires_documented_settings():
    assert AggregationConfig().default_time_uncertainty is None
    assert AggregationConfig.from_window_grid(2, 0.5).default_time_uncertainty == 2.5
    for value in (0, -1, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            AggregationConfig.from_window_grid(2, value)
