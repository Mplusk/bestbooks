"""Append-only archive of the removed anchor_disclosure contour history.

The deprecated delegated-disclosure tables were dropped in migration 0055, but
their rows are preserved here verbatim (one JSON payload per original row) so
the operator never loses the evidence history. This table is never read by the
application; it exists so migration 0055 is reversible and auditable.
"""

from sqlalchemy import JSON, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class AnchorDisclosureArchive(Base):
    __tablename__ = "anchor_disclosure_archive"
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_table: Mapped[str] = mapped_column(String(64), index=True)
    payload: Mapped[dict] = mapped_column(JSON)
    archived_at: Mapped[int] = mapped_column(Integer)
