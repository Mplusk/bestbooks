"""Read-only, unverified provenance imported from project archives."""

from sqlalchemy import JSON, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base
from .literature import uid


class ArchivedDecision(Base):
    __tablename__ = "archived_extraction_decisions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey("literature_scenes.id"), index=True)
    revision_id: Mapped[str] = mapped_column(ForeignKey("literature_revisions.id"), index=True)
    fact_id: Mapped[str] = mapped_column(ForeignKey("literature_facts.id"), index=True)
    # Opaque historical IDs and hashes remain unchanged on import. This payload
    # is never interpreted as an executable run or an active author decision.
    provenance: Mapped[dict] = mapped_column(JSON)


class ArchivedDecisionCanon(Base):
    __tablename__ = "archived_decision_canon"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey("literature_scenes.id"))
    revision_id: Mapped[str] = mapped_column(ForeignKey("literature_revisions.id"))
    commit_id: Mapped[str] = mapped_column(ForeignKey("literature_canon_commits.id"))
    original_fact_id: Mapped[str] = mapped_column(ForeignKey("literature_facts.id"))
    decision_id: Mapped[str] = mapped_column(ForeignKey("archived_extraction_decisions.id"))
    validation_id: Mapped[str] = mapped_column(ForeignKey("literature_validations.id"))
    accepted_fact_id: Mapped[str] = mapped_column(ForeignKey("literature_facts.id"))
    evidence: Mapped[dict] = mapped_column(JSON)
    evidence_hash: Mapped[str] = mapped_column(String(64))
    identity_bindings: Mapped[dict] = mapped_column(JSON)


class ArchivedDecisionEvent(Base):
    __tablename__ = "archived_decision_events"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey("literature_scenes.id"))
    revision_id: Mapped[str] = mapped_column(ForeignKey("literature_revisions.id"))
    commit_id: Mapped[str] = mapped_column(ForeignKey("literature_canon_commits.id"))
    original_fact_id: Mapped[str] = mapped_column(ForeignKey("literature_facts.id"))
    decision_id: Mapped[str] = mapped_column(ForeignKey("archived_extraction_decisions.id"))
    validation_id: Mapped[str] = mapped_column(ForeignKey("literature_validations.id"))
    actor_entity_id: Mapped[str] = mapped_column(ForeignKey("world_entities.id"))
    original: Mapped[dict] = mapped_column(JSON)
    actor_snapshot: Mapped[dict] = mapped_column(JSON)
