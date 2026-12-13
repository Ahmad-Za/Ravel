"""Event association layer (uncertainty-aware matching and baseline matcher)."""

from src.association.baseline_matcher import BaselineMatcher
from src.association.config import AssociationConfig, BaselineConfig
from src.association.models import AssociationContext, BaselineLink, EvaluatedRelation
from src.association.service import EventAssociationService, SpatialCoverageClass

__all__ = [
    "AssociationConfig",
    "AssociationContext",
    "BaselineConfig",
    "BaselineLink",
    "BaselineMatcher",
    "EvaluatedRelation",
    "EventAssociationService",
    "SpatialCoverageClass",
]
