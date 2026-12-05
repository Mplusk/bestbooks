"""Read-only disclosure records imported from project archives.

Restored rows retain the original evidence payload. The worker uses separate
tables for active tasks and certificates.
"""

from sqlalchemy import JSON, Integer, String, false
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class AnchorDisclosureArchive(Base):
    __tablename__ = "anchor_disclosure_archive"
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_table: Mapped[str] = mapped_column(String(64), index=True)
    payload: Mapped[dict] = mapped_column(JSON)
    archived_at: Mapped[int] = mapped_column(Integer)
    imported: Mapped[bool] = mapped_column(server_default=false())
