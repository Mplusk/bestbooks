"""Durable, fenced audit of a frozen book and its preceding released books."""

from __future__ import annotations

import time
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException
from fastapi.encoders import jsonable_encoder
from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from .db import Base, get_db
from .literature import Book, Revision, Scene, Validation, book, manifest_hash, now, project, uid
from .branches import main_branch
from .releases import BookRelease
from .providers import effective, get_binding

router = APIRouter(tags=["book-audits"])


class BookAudit(Base):
    __tablename__ = "literature_book_audits"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    book_id: Mapped[str] = mapped_column(ForeignKey("literature_books.id"), index=True)
    status: Mapped[str] = mapped_column(String(40), default="queued", index=True)
    binding: Mapped[dict] = mapped_column(JSON)
    manifest: Mapped[dict] = mapped_column(JSON)
    manifest_sha256: Mapped[str] = mapped_column(String(64))
    report: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    fence: Mapped[int] = mapped_column(Integer, default=0)
    lease: Mapped[int] = mapped_column(Integer, default=0)
    due: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


def encoded(item: BookAudit, detailed=False):
    out = {
        "id": item.id,
        "project_id": item.project_id,
        "book_id": item.book_id,
        "status": item.status,
        "error": item.error,
        "created_at": item.created_at,
        "manifest_sha256": item.manifest_sha256,
    }
    if detailed:
        out.update(manifest=item.manifest, report=item.report, binding=item.binding)
    return out


def build_book_manifest(
    db: Session, project_id: str, book_id: str, frozen: dict | None = None
) -> dict:
    """Lock the project and capture every accepted scene, source, chapter and prior release."""
    from .campaigns import Chapter, ChapterScene
    from .jobs import scene_context
    from .semantic import Entity, WorldEvent
    from .editor import text_doc

    p = project(db, project_id, True)
    b = book(db, project_id, book_id)
    if p.restored_unverified:
        raise HTTPException(409, "Восстановленный проект требует проверки канона")
    branch = main_branch(db, project_id)
    if not branch.canon_head_id:
        raise HTTPException(409, "Нет принятого снимка канона")
    scenes = db.scalars(
        select(Scene)
        .where(Scene.project_id == project_id, Scene.book_id == book_id)
        .order_by(Scene.order, Scene.id)
    ).all()
    if not scenes:
        raise HTTPException(409, "В книге нет сцен")
    chapters = db.scalars(
        select(Chapter)
        .where(Chapter.project_id == project_id, Chapter.book_id == book_id)
        .order_by(Chapter.order, Chapter.id)
    ).all()
    chapter_data = []
    chapter_scene_ids = []
    for chapter in chapters:
        links = db.scalars(
            select(ChapterScene)
            .where(ChapterScene.chapter_id == chapter.id)
            .order_by(ChapterScene.order, ChapterScene.scene_id)
        ).all()
        chapter_data.append(
            {
                "id": chapter.id,
                "title": chapter.title,
                "order": chapter.order,
                "scene_ids": [link.scene_id for link in links],
            }
        )
        chapter_scene_ids.extend(link.scene_id for link in links)
    scene_set = {x.id for x in scenes}
    if chapters and (
        set(chapter_scene_ids) != scene_set or len(chapter_scene_ids) != len(scene_set)
    ):
        raise HTTPException(409, "Все сцены должны входить ровно в одну главу")
    if len(scenes) > 1 and not chapters:
        raise HTTPException(409, "Распределите сцены по главам перед аудитом")
    order_map = {s.id: s for s in scenes}
    ordered = [order_map[sid] for sid in chapter_scene_ids] if chapters else scenes
    from .storylines import check_deadlines

    storyline_checks = check_deadlines(db, project_id, book_id)
    if storyline_checks["status"] != "PASS":
        raise HTTPException(
            409,
            "Проверьте сроки сюжетных линий: "
            + "; ".join(x["reason"] for x in storyline_checks["items"] if x["status"] != "PASS"),
        )
    frozen_scenes = {s["scene_id"]: s for s in (frozen or {}).get("scenes", [])}
    items = []
    for s in ordered:
        if not s.accepted_revision_id or s.revision_id != s.accepted_revision_id:
            raise HTTPException(409, "Все сцены должны быть приняты и не изменены")
        rev = db.get(Revision, s.accepted_revision_id)
        if not rev or rev.scene_id != s.id:
            raise HTTPException(409, "Принятая ревизия отсутствует")
        source = scene_context(db, project_id, s.id)
        source_hash = manifest_hash(source)
        expected_report_id = frozen_scenes.get(s.id, {}).get("report_id")
        candidates = db.scalars(
            select(Validation)
            .where(
                Validation.project_id == project_id,
                Validation.scene_id == s.id,
                Validation.revision_id == rev.id,
                Validation.status == "PASS",
            )
            .order_by(Validation.created_at.desc())
        ).all()
        report = next(
            (
                r
                for r in candidates
                if r.coverage.get("kind") == "final_validation"
                and not r.coverage.get("not_run")
                and r.coverage.get("source_manifest_hash") == source_hash
                and (not expected_report_id or r.id == expected_report_id)
            ),
            None,
        )
        if report is None:
            raise HTTPException(409, "Нужна актуальная проверка принятой сцены на текущем снимке")
        document = rev.document or text_doc(rev.text, rev.id)
        items.append(
            {
                "scene_id": s.id,
                "title": s.title,
                "revision_id": rev.id,
                "sha256": rev.sha256,
                "document": document,
                "document_sha256": manifest_hash(document),
                "text": rev.text,
                "report_id": report.id,
                "source": source,
                "source_hash": source_hash,
            }
        )
    prior = db.scalars(
        select(Book)
        .where(Book.project_id == project_id, Book.order < b.order)
        .order_by(Book.order, Book.id)
    ).all()
    if db.scalar(
        select(Book.id)
        .where(Book.project_id == project_id, Book.id != b.id, Book.order == b.order)
        .limit(1)
    ):
        raise HTTPException(409, "Укажите уникальный порядок книг")
    expected_previous = {x["book_id"]: x for x in (frozen or {}).get("previous_releases", [])}
    previous = []
    for prior_book in prior:
        from .historical_books import HistoricalBookSource, verified

        if frozen is not None:
            previous_ref = expected_previous.get(prior_book.id)
            release = (
                db.get(BookRelease, previous_ref["release_id"])
                if previous_ref and previous_ref.get("release_id")
                else None
            )
            historical = (
                db.get(HistoricalBookSource, previous_ref["historical_source_id"])
                if previous_ref and previous_ref.get("historical_source_id")
                else None
            )
        else:
            release = db.scalar(
                select(BookRelease)
                .where(BookRelease.project_id == project_id, BookRelease.book_id == prior_book.id)
                .order_by(BookRelease.created_at.desc())
                .limit(1)
            )
            historical = (
                None
                if release
                else db.scalar(
                    select(HistoricalBookSource)
                    .where(
                        HistoricalBookSource.project_id == project_id,
                        HistoricalBookSource.book_id == prior_book.id,
                        HistoricalBookSource.status == "author_recognized_unverified",
                    )
                    .order_by(HistoricalBookSource.created_at.desc())
                    .limit(1)
                )
            )
        if release:
            if (
                release.project_id != project_id
                or release.book_id != prior_book.id
                or manifest_hash(release.manifest) != release.manifest_sha256
            ):
                raise HTTPException(409, "Предыдущий релиз повреждён")
            previous.append(
                {
                    "book_id": prior_book.id,
                    "release_id": release.id,
                    "sha256": release.manifest_sha256,
                    "manifest": release.manifest,
                }
            )
        elif (
            historical
            and historical.project_id == project_id
            and historical.book_id == prior_book.id
            and historical.status == "author_recognized_unverified"
        ):
            verified(db, historical)
            previous.append(
                {
                    "book_id": prior_book.id,
                    "release_id": None,
                    "historical_source_id": historical.id,
                    "sha256": historical.manifest_sha256,
                    "manifest": historical.manifest,
                    "quality": "author_source_unverified",
                }
            )
        else:
            raise HTTPException(
                409,
                "Для предыдущих книг нужен релиз или явно признанный автором исторический источник",
            )
    entities = db.scalars(
        select(Entity).where(Entity.project_id == project_id).order_by(Entity.id)
    ).all()
    events = db.scalars(
        select(WorldEvent).where(WorldEvent.project_id == project_id).order_by(WorldEvent.id)
    ).all()

    def values(obj, fields):
        return {name: getattr(obj, name) for name in fields}

    return jsonable_encoder(
        {
            "version": 1,
            "project_id": project_id,
            "book_id": book_id,
            "book_title": b.title,
            "canon_head_id": branch.canon_head_id,
            "chapters": chapter_data,
            "scenes": items,
            "previous_releases": previous,
            "storyline_checks": storyline_checks,
            "entities": [values(x, ("id", "name", "kind", "description")) for x in entities],
            "world_events": [
                values(
                    x,
                    (
                        "id",
                        "entity_id",
                        "predicate",
                        "value",
                        "at",
                        "reading_order",
                        "layer",
                        "holder_id",
                        "source",
                        "basis_id",
                        "timing",
                    ),
                )
                for x in events
            ],
        }
    )


@router.post("/projects/{project_id}/books/{book_id}/audits", status_code=202)
def start_book_audit(project_id: str, book_id: str, db: Session = Depends(get_db)):
    manifest = build_book_manifest(db, project_id, book_id)
    profile = effective(db, project_id, book_id)
    selected = profile["bindings"].get("series_auditor")
    if not selected:
        raise HTTPException(409, "Не настроена модель роли series_auditor")
    conn, model, family = get_binding(db, selected)
    from .providers import require_operation

    require_operation(conn, model, family, "series_auditor")
    binding = {
        **selected,
        "provider": conn.provider,
        "family": family,
        "input_limit": model.input_limit,
        "catalog_output_limit": model.output_limit,
        "credential_generation": conn.generation,
        "routing_version": profile["version"],
        "preset": profile["preset"],
    }
    if profile["preset"] in ("openai_gemini", "gemini_openai"):
        authors = {
            x["source"].get("provider") for x in manifest["scenes"] if x["source"].get("provider")
        }
        if conn.provider in authors:
            raise HTTPException(409, "Аудитор должен использовать другого провайдера")
    obj = BookAudit(
        id=uid(),
        project_id=project_id,
        book_id=book_id,
        status="queued",
        binding=binding,
        manifest=manifest,
        manifest_sha256=manifest_hash(manifest),
    )
    db.add(obj)
    db.commit()
    db.refresh(obj)
    return encoded(obj, True)


@router.get("/projects/{project_id}/books/{book_id}/audits")
def list_book_audits(project_id: str, book_id: str, db: Session = Depends(get_db)):
    project(db, project_id)
    book(db, project_id, book_id)
    return [
        encoded(x, True)
        for x in db.scalars(
            select(BookAudit)
            .where(BookAudit.project_id == project_id, BookAudit.book_id == book_id)
            .order_by(BookAudit.created_at.desc())
        ).all()
    ]


def claim_book_audit(db: Session, audit_id: str) -> dict | None:
    item = db.scalar(select(BookAudit).where(BookAudit.id == audit_id).with_for_update())
    if not item or item.status != "queued":
        return None
    try:
        current = build_book_manifest(db, item.project_id, item.book_id, item.manifest)
        if manifest_hash(current) != item.manifest_sha256:
            raise HTTPException(409, "Снимок книги изменился")
        conn, model, family = get_binding(db, item.binding)
        if (
            conn.generation != item.binding["credential_generation"]
            or conn.provider != item.binding["provider"]
            or family != item.binding["family"]
        ):
            raise HTTPException(409, "Подключение аудитора изменилось")
    except HTTPException as exc:
        item.status, item.error = "paused_stale", str(exc.detail)
        return None
    item.status = "running"
    item.fence += 1
    item.lease = int(time.time()) + 99
    db.flush()
    return {
        "audit_id": item.id,
        "project_id": item.project_id,
        "book_id": item.book_id,
        "manifest": item.manifest,
        "context": item.manifest,
        "binding": item.binding,
        "fence": item.fence,
    }


def complete_book_audit(
    db: Session, audit_id: str, fence: int, report: dict | None = None, error: str | None = None
) -> dict | None:
    item = db.scalar(select(BookAudit).where(BookAudit.id == audit_id).with_for_update())
    if item is None or item.status != "running" or item.fence != fence:
        return None
    if error:
        item.status = (
            "unknown_remote_outcome" if error == "unknown_remote_outcome" else "paused_provider"
        )
        item.error, item.lease = error[:500], 0
        return encoded(item, True)
    try:
        current = build_book_manifest(db, item.project_id, item.book_id, item.manifest)
        if manifest_hash(current) != item.manifest_sha256:
            raise HTTPException(409, "Снимок книги изменился")
    except HTTPException as exc:
        item.status, item.error, item.lease = "paused_stale", str(exc.detail), 0
        return encoded(item, True)
    if not isinstance(report, dict) or not isinstance(report.get("findings"), list):
        item.status, item.error, item.lease = "paused_review", "Некорректный отчёт аудитора", 0
        return encoded(item, True)
    revisions = {x["revision_id"]: x["text"] for x in item.manifest["scenes"]}
    for previous in item.manifest["previous_releases"]:
        revisions.update(
            {x["revision_id"]: x["text"] for x in previous["manifest"].get("scenes", [])}
        )
    problems = []
    for finding in report["findings"]:
        if not isinstance(finding, dict) or finding.get("severity") not in (
            "minor",
            "major",
            "blocker",
            "info",
        ):
            problems.append("INVALID_FINDING")
            continue
        text = revisions.get(finding.get("revision_id"))
        quote = finding.get("quote")
        if (
            not isinstance(text, str)
            or not isinstance(quote, str)
            or not quote
            or text.find(quote) < 0
            or text.find(quote, text.find(quote) + 1) >= 0
        ):
            problems.append("INVALID_EVIDENCE")
    for key in ("chapter_coverage", "series_coverage"):
        value = report.get(key)
        if (
            not isinstance(value, dict)
            or value.get("status") not in ("PASS", "FAIL")
            or not isinstance(value.get("reason"), str)
            or not value["reason"].strip()
        ):
            problems.append(key.upper() + "_INCOMPLETE")
    if not isinstance(report.get("summary"), str):
        problems.append("MISSING_SUMMARY")
    item.report = {
        "summary": report.get("summary", ""),
        "findings": report["findings"],
        "chapter_coverage": report.get("chapter_coverage"),
        "series_coverage": report.get("series_coverage"),
        "problems": problems,
        "manifest_sha256": item.manifest_sha256,
        "method": report.get("method"),
        "calls": report.get("calls", []),
        "provider": item.binding.get("provider"),
        "model": item.binding.get("model"),
        "limitations": [
            "Проверка основана на зарегистрированных данных и вероятностном анализе; отсутствие замечаний не гарантирует отсутствие ошибок."
        ],
    }
    item.lease = 0
    coverage_failed = any(
        isinstance(report.get(k), dict) and report[k].get("status") == "FAIL"
        for k in ("chapter_coverage", "series_coverage")
    )
    item.status = (
        "INCONCLUSIVE"
        if problems
        else "FAIL"
        if coverage_failed
        or any(
            f.get("severity") in ("major", "blocker")
            for f in report["findings"]
            if isinstance(f, dict)
        )
        else "PASS"
    )
    item.error = ", ".join(problems) if problems else None
    db.flush()
    return encoded(item, True)
