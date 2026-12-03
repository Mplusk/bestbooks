"""Immutable, scope-labelled book release manifests."""

from __future__ import annotations

from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import JSON, DateTime, ForeignKey, String, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from .db import Base, get_db
from .literature import book, manifest_hash, now, project, uid
from .branches import main_branch

router = APIRouter(tags=["releases"])


class BookRelease(Base):
    __tablename__ = "literature_book_releases"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    book_id: Mapped[str] = mapped_column(ForeignKey("literature_books.id"), index=True)
    canon_commit_id: Mapped[str] = mapped_column(ForeignKey("literature_canon_commits.id"))
    manifest: Mapped[dict] = mapped_column(JSON)
    manifest_sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class PublicationEvidence(Base):
    __tablename__ = "publication_evidence"
    release_id: Mapped[str] = mapped_column(ForeignKey("literature_book_releases.id"), primary_key=True)
    evidence: Mapped[dict] = mapped_column(JSON)
    sha256: Mapped[str] = mapped_column(String(64))


def encoded(obj):
    return {
        "id": obj.id,
        "project_id": obj.project_id,
        "book_id": obj.book_id,
        "canon_commit_id": obj.canon_commit_id,
        "manifest": obj.manifest,
        "manifest_sha256": obj.manifest_sha256,
        "created_at": obj.created_at,
    }


class ReleaseRequest(BaseModel):
    audit_id: str


@router.get("/projects/{project_id}/books/{book_id}/releases")
def list_releases(project_id: str, book_id: str, db: Session = Depends(get_db)):
    project(db, project_id)
    book(db, project_id, book_id)
    return [
        {**encoded(x), "publication": proof.evidence if proof and
         manifest_hash(proof.evidence) == proof.sha256 and
         proof.evidence.get("release_id") == x.id and
         proof.evidence.get("release_sha256") == x.manifest_sha256 and
         manifest_hash(x.manifest) == x.manifest_sha256 else None}
        for x, proof in db.execute(
            select(BookRelease, PublicationEvidence).outerjoin(PublicationEvidence)
            .where(BookRelease.project_id == project_id, BookRelease.book_id == book_id)
            .order_by(BookRelease.created_at.desc())
        ).all()
    ]


@router.post("/projects/{project_id}/books/{book_id}/releases", status_code=201)
def create_release(
    project_id: str, book_id: str, body: ReleaseRequest, db: Session = Depends(get_db)
):
    release = stage_release(project_id, book_id, body, db)
    db.commit()
    db.refresh(release)
    return encoded(release)


def stage_release(project_id: str, book_id: str, body: ReleaseRequest, db: Session):
    """Build the immutable release in the caller's transaction."""
    from .book_audits import BookAudit, build_book_manifest
    from .release_anchors import require_coverage

    p = project(db, project_id, True)
    b = book(db, project_id, book_id)
    if p.restored_unverified:
        raise HTTPException(409, "Восстановленный проект требует повторной проверки")
    audit = db.get(BookAudit, body.audit_id)
    if not audit or audit.project_id != project_id or audit.book_id != book_id:
        raise HTTPException(404, "Аудит не найден")
    if not isinstance(audit.manifest, dict) or manifest_hash(audit.manifest) != audit.manifest_sha256:
        raise HTTPException(409, "Сохранённый снимок аудита повреждён")
    from .book_audits import verified_book_audit
    if not verified_book_audit(db, audit):
        raise HTTPException(409, "Нужны две актуальные независимые проверки книги разными моделями")
    from .providers import effective
    from .lqe_publication import _route_current
    profile = effective(db, project_id, book_id)
    if (audit.binding.get("routing_version") != profile.get("version") or
        audit.binding.get("preset") != profile.get("preset") or
        not _route_current(db, audit.binding, profile["bindings"].get("series_auditor"))):
        raise HTTPException(409, "Настройки аудитора книги изменились")
    from .lqe_chapters import publication_blockers
    chapter_blockers = publication_blockers(db, project_id, book_id)
    if chapter_blockers:
        raise HTTPException(409, "; ".join(chapter_blockers))
    if (
        audit.status != "PASS"
        or not audit.report
        or audit.report.get("problems")
        or audit.report.get("manifest_sha256") != audit.manifest_sha256
    ):
        raise HTTPException(409, "Аудит книги не пройден")
    try:
        require_coverage(audit.manifest, audit.report)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    current = build_book_manifest(db, project_id, book_id, audit.manifest)
    if manifest_hash(current) != audit.manifest_sha256:
        raise HTTPException(409, "После аудита изменился снимок книги")
    branch = main_branch(db, project_id)
    if not branch.canon_head_id:
        raise HTTPException(409, "Отсутствует канон")
    manifest = {
        "format": 2,
        "title": b.title,
        "book_id": b.id,
        "canon_commit_id": branch.canon_head_id,
        "scenes": [
            {
                key: scene[key]
                for key in (
                    "scene_id",
                    "title",
                    "revision_id",
                    "sha256",
                    "text",
                    "document",
                    "document_sha256",
                )
            }
            for scene in audit.manifest["scenes"]
        ],
        "chapters": audit.manifest["chapters"],
        **({"assertion_time_anchors": audit.manifest["assertion_time_anchors"]}
           if audit.manifest.get("assertion_time_anchors") else {}),
        "previous_releases": [
            {
                key: previous[key]
                for key in ("book_id", "release_id", "sha256", "historical_source_id", "quality")
                if key in previous
            }
            for previous in audit.manifest["previous_releases"]
        ],
        "report_ids": [scene["report_id"] for scene in audit.manifest["scenes"]],
        "book_audit_id": audit.id,
        "audit_manifest_sha256": audit.manifest_sha256,
        "audit_report": audit.report,
        "independent_audit": {"binding": {k: v for k, v in audit.verification_binding.items() if k in ("provider", "model", "family", "routing_version")},
                              "report": audit.verification_report},
        "scope": "book_and_prior_releases",
        "limitations": [
            "Проверки относятся к зарегистрированным данным и выполненным AI-стадиям; они не гарантируют отсутствие смысловых ошибок."
        ],
    }
    if any(item.get("historical_source_id") for item in audit.manifest["previous_releases"]):
        manifest["limitations"].append(
            "Предыдущая книга признана автором как исторический источник и не имеет подтверждённого AI-аудита."
        )
    release = BookRelease(
        id=uid(),
        project_id=project_id,
        book_id=book_id,
        canon_commit_id=branch.canon_head_id,
        manifest=manifest,
        manifest_sha256=manifest_hash(manifest),
    )
    db.add(release)
    db.flush()
    return release


@router.get("/projects/{project_id}/books/{book_id}/releases/{release_id}/export")
def export_release(
    project_id: str,
    book_id: str,
    release_id: str,
    format: str = "txt",
    db: Session = Depends(get_db),
):
    from .transfers import render_book

    p = project(db, project_id)
    book(db, project_id, book_id)
    release = db.get(BookRelease, release_id)
    if not release or release.project_id != project_id or release.book_id != book_id:
        raise HTTPException(404, "Релиз не найден")
    if manifest_hash(release.manifest) != release.manifest_sha256:
        raise HTTPException(409, "Контрольная сумма релиза не совпадает")
    chapter_starts = {
        chapter["scene_ids"][0]: chapter["title"]
        for chapter in release.manifest.get("chapters", [])
        if chapter.get("scene_ids")
    }
    response = render_book(
        release.manifest["title"],
        [(x["title"], x["text"]) for x in release.manifest["scenes"]],
        format,
        [x.get("document") for x in release.manifest["scenes"]],
        [chapter_starts.get(x["scene_id"]) for x in release.manifest["scenes"]],
    )
    has_historical = any(
        item.get("historical_source_id") for item in release.manifest.get("previous_releases", [])
    )
    response.headers["X-BookFactory-Quality"] = (
        "restored-unverified"
        if p.restored_unverified
        else "validated-book-with-unverified-predecessor"
        if has_historical
        else "validated-book-and-series-snapshot"
    )
    response.headers["Content-Disposition"] = f'attachment; filename="bookfactory-release.{format}"'
    return response
