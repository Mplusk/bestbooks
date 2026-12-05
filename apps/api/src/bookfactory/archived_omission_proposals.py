"""Read-only original-ID omission evidence restored from a portable archive."""

from sqlalchemy import JSON, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base
from .literature import uid


class ArchivedOmissionProposal(Base):
    __tablename__ = "archived_omission_proposals"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey("literature_scenes.id"), index=True)
    revision_id: Mapped[str] = mapped_column(ForeignKey("literature_revisions.id"), index=True)
    validation_id: Mapped[str] = mapped_column(ForeignKey("literature_validations.id"), index=True)
    entity_id: Mapped[str] = mapped_column(ForeignKey("world_entities.id"), index=True)
    object_entity_id: Mapped[str | None] = mapped_column(ForeignKey("world_entities.id"), nullable=True)
    recipient_entity_id: Mapped[str | None] = mapped_column(ForeignKey("world_entities.id"), nullable=True)
    canonical_refs: Mapped[list[dict]] = mapped_column(JSON, nullable=False, default=list, server_default="[]")
    original: Mapped[dict] = mapped_column(JSON)
