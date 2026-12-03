"""Draft manuscript transfers and a portable, checksummed workspace snapshot.

Final publication manifests, DOCX/ZIP sandbox workers, and full canon snapshots
remain separate requirements; this module does not claim to implement them.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from html import escape
from pathlib import PurePosixPath

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import get_db
from .literature import Book, Fact, Project, Revision, Scene, book, project, uid, digest

router = APIRouter(tags=["transfers"])
MAX_UPLOAD = 25 * 1024 * 1024
MAX_ARCHIVE = 250 * 1024 * 1024
MAX_UNPACKED = 1024 * 1024 * 1024


def safe_zip(data: bytes, max_expanded: int, max_files: int) -> zipfile.ZipFile:
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        entries = z.infolist()
        if len(entries) > max_files or sum(i.file_size for i in entries) > max_expanded:
            raise ValueError("Лимит размера архива превышен")
        names = set()
        for item in entries:
            path = PurePosixPath(item.filename.replace("\\", "/"))
            mode = (item.external_attr >> 16) & 0xF000
            if (
                path.is_absolute()
                or ".." in path.parts
                or re.match(r"^[A-Za-z]:", str(path))
                or mode == 0xA000
                or item.filename in names
                or item.flag_bits & 1
            ):
                raise ValueError("Небезопасный элемент архива")
            names.add(item.filename)
        return z
    except (ValueError, zipfile.BadZipFile) as exc:
        raise HTTPException(422, f"Некорректный архив: {exc}") from exc


def file_response(content: bytes, media_type: str, suffix: str) -> Response:
    return Response(
        content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="bookfactory-draft.{suffix}"',
            "X-BookFactory-Quality": "unverified-draft",
            "X-Content-Type-Options": "nosniff",
        },
    )


def manuscript(db: Session, project_id: str, book_id: str) -> tuple[Book, list[tuple[str, str]]]:
    project(db, project_id)
    obj = book(db, project_id, book_id)
    scenes, _ = ordered_book_scenes(db, project_id, book_id)
    parts = []
    for s in scenes:
        rev = db.get(Revision, s.revision_id) if s.revision_id else None
        if rev:
            parts.append((s.title, rev.text))
    return obj, parts


def ordered_book_scenes(db, project_id, book_id):
    from .campaigns import Chapter, ChapterScene

    scenes = db.scalars(
        select(Scene)
        .where(Scene.project_id == project_id, Scene.book_id == book_id)
        .order_by(Scene.order, Scene.id)
    ).all()
    by_id = {s.id: s for s in scenes}
    ordered = []
    labels = []
    chapters = db.scalars(
        select(Chapter)
        .where(Chapter.project_id == project_id, Chapter.book_id == book_id)
        .order_by(Chapter.order, Chapter.id)
    ).all()
    for chapter in chapters:
        links = db.scalars(
            select(ChapterScene)
            .where(ChapterScene.chapter_id == chapter.id)
            .order_by(ChapterScene.order, ChapterScene.scene_id)
        ).all()
        first = True
        for link in links:
            if link.scene_id in by_id:
                ordered.append(by_id.pop(link.scene_id))
                labels.append(chapter.title if first else None)
                first = False
    for scene in scenes:
        if scene.id in by_id:
            ordered.append(scene)
            labels.append(None)
    return ordered, labels


def document_html(document: dict | None, text: str) -> str:
    if not document:
        return "".join("<p>" + escape(line) + "</p>" for line in text.split("\n"))
    blocks = []
    for block in document.get("content", []):
        kind = block.get("type")
        if kind == "horizontalRule":
            blocks.append("<hr/>")
            continue
        tag = "h" + str(block.get("attrs", {}).get("level", 1)) if kind == "heading" else "p"
        nodes = []
        for node in block.get("content", []):
            if node.get("type") == "hardBreak":
                nodes.append("<br/>")
                continue
            content = escape(node.get("text", ""))
            marks = {m.get("type") for m in node.get("marks", [])}
            if "bold" in marks:
                content = "<strong>" + content + "</strong>"
            if "italic" in marks:
                content = "<em>" + content + "</em>"
            nodes.append(content)
        blocks.append("<" + tag + ">" + "".join(nodes) + "</" + tag + ">")
    return "".join(blocks)


def document_markdown(document: dict | None, text: str) -> str:
    if not document:
        return text
    blocks = []
    for block in document.get("content", []):
        kind = block.get("type")
        if kind == "horizontalRule":
            blocks.append("---")
            continue
        content = []
        for node in block.get("content", []):
            if node.get("type") == "hardBreak":
                content.append("  \n")
                continue
            part = re.sub(r"([\\`*_\[\]<>])", r"\\\1", node.get("text", ""))
            marks = {m.get("type") for m in node.get("marks", [])}
            if "bold" in marks:
                part = "**" + part + "**"
            if "italic" in marks:
                part = "*" + part + "*"
            content.append(part)
        prefix = (
            "#" * (block.get("attrs", {}).get("level", 1) + 2) + " " if kind == "heading" else ""
        )
        blocks.append(prefix + "".join(content))
    return "\n\n".join(blocks)


def epub_bytes(
    title: str,
    parts: list[tuple[str, str]],
    documents: list[dict | None] | None = None,
    chapters: list[str | None] | None = None,
) -> bytes:
    def page(body: str) -> str:
        return (
            '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml" lang="ru"><head><title>'
            + escape(title)
            + "</title></head><body>"
            + body
            + "</body></html>"
        )

    entries = []
    nav = []
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        for index, (name, text) in enumerate(parts):
            filename = f"scene-{index}.xhtml"
            document = documents[index] if documents else None
            chapter = chapters[index] if chapters else None
            body = (
                (("<h1>" + escape(chapter) + "</h1>") if chapter else "")
                + "<h2>"
                + escape(name)
                + "</h2>"
                + document_html(document, text)
            )
            z.writestr("OEBPS/" + filename, page(body))
            entries.append((f"s{index}", filename))
            nav.append(
                f'<li><a href="{filename}">{escape((chapter + " — ") if chapter else "")}{escape(name)}</a></li>'
            )
        z.writestr(
            "OEBPS/nav.xhtml",
            page(
                '<nav xmlns:epub="http://www.idpf.org/2007/ops" epub:type="toc"><ol>'
                + "".join(nav)
                + "</ol></nav>"
            ),
        )
        manifest = (
            '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
            + "".join(
                f'<item id="{i}" href="{f}" media-type="application/xhtml+xml"/>'
                for i, f in entries
            )
        )
        spine = "".join(f'<itemref idref="{i}"/>' for i, _ in entries)
        z.writestr(
            "OEBPS/content.opf",
            '<?xml version="1.0" encoding="utf-8"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="id">urn:uuid:'
            + uid()
            + "</dc:identifier><dc:title>"
            + escape(title)
            + '</dc:title><dc:language>ru</dc:language><meta property="dcterms:modified">2026-01-01T00:00:00Z</meta></metadata><manifest>'
            + manifest
            + "</manifest><spine>"
            + spine
            + "</spine></package>",
        )
    return out.getvalue()


@router.get("/projects/{project_id}/books/{book_id}/export")
def export_book(project_id: str, book_id: str, format: str = "txt", db: Session = Depends(get_db)):
    project(db, project_id)
    obj = book(db, project_id, book_id)
    scenes, labels = ordered_book_scenes(db, project_id, book_id)
    selected = [
        (s, label, db.get(Revision, s.revision_id))
        for s, label in zip(scenes, labels)
        if s.revision_id
    ]
    selected = [(s, label, revision) for s, label, revision in selected if revision]
    return render_book(
        obj.title,
        [(s.title, r.text) for s, _, r in selected],
        format,
        [r.document for _, _, r in selected],
        [label for _, label, _ in selected],
    )


def render_book(
    title: str,
    parts: list[tuple[str, str]],
    format: str,
    documents: list[dict | None] | None = None,
    chapters: list[str | None] | None = None,
):
    if chapters is not None and len(chapters) != len(parts):
        raise HTTPException(422, "Структура глав не совпадает со сценами")
    chapter_before = lambda i: chapters[i] if chapters else None
    if format == "txt":
        return file_response(
            (
                title
                + "\n\nОглавление\n"
                + "\n".join(
                    ((chapter_before(i) + " — ") if chapter_before(i) else "") + name
                    for i, (name, _) in enumerate(parts)
                )
                + "\n\n"
                + "\n\n".join(
                    ((chapter_before(i) + "\n\n") if chapter_before(i) else "")
                    + name
                    + "\n\n"
                    + text
                    for i, (name, text) in enumerate(parts)
                )
            ).encode("utf-8"),
            "text/plain; charset=utf-8",
            "txt",
        )
    if format == "md":
        return file_response(
            (
                "# "
                + title
                + "\n\n## Оглавление\n"
                + "\n".join(
                    "- " + (((chapter_before(i) + " — ") if chapter_before(i) else "") + name)
                    for i, (name, _) in enumerate(parts)
                )
                + "\n\n"
                + "\n\n".join(
                    (("## " + chapter_before(i) + "\n\n") if chapter_before(i) else "")
                    + "### "
                    + name
                    + "\n\n"
                    + document_markdown(documents[i] if documents else None, text)
                    for i, (name, text) in enumerate(parts)
                )
            ).encode("utf-8"),
            "text/markdown; charset=utf-8",
            "md",
        )
    if format == "docx":
        from docx import Document
        from docx.shared import Mm, Pt

        doc = Document()
        section = doc.sections[0]
        section.page_width = Mm(148)
        section.page_height = Mm(210)
        section.left_margin = section.right_margin = section.top_margin = section.bottom_margin = (
            Mm(18)
        )
        doc.styles["Normal"].font.size = Pt(11)
        doc.styles["Normal"].paragraph_format.line_spacing = 1.15
        doc.add_heading(title, 0)
        doc.add_heading("Оглавление", 1)
        for i, (name, _) in enumerate(parts):
            doc.add_paragraph(((chapter_before(i) + " — ") if chapter_before(i) else "") + name)
        for index, (scene_title, text) in enumerate(parts):
            if chapter_before(index):
                doc.add_heading(chapter_before(index), 1)
            doc.add_heading(scene_title, 2)
            document = documents[index] if documents else None
            if not document:
                for line in text.split("\n"):
                    doc.add_paragraph(line)
                continue
            for block in document.get("content", []):
                kind = block.get("type")
                paragraph = (
                    doc.add_heading(level=block.get("attrs", {}).get("level", 1))
                    if kind == "heading"
                    else doc.add_paragraph()
                )
                for node in block.get("content", []):
                    if node.get("type") == "hardBreak":
                        paragraph.add_run().add_break()
                        continue
                    run = paragraph.add_run(node.get("text", ""))
                    marks = {m.get("type") for m in node.get("marks", [])}
                    run.bold, run.italic = "bold" in marks, "italic" in marks
        out = io.BytesIO()
        doc.save(out)
        return file_response(
            out.getvalue(),
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "docx",
        )
    if format == "epub":
        return file_response(
            epub_bytes(title, parts, documents, chapters), "application/epub+zip", "epub"
        )
    if format == "pdf":
        try:
            from weasyprint import HTML, CSS
        except ImportError as exc:
            raise HTTPException(503, "PDF-рендерер не установлен") from exc
        toc = (
            "<h2>Оглавление</h2><ol>"
            + "".join(
                f'<li><a href="#scene-{i}">'
                + escape(((chapter_before(i) + " — ") if chapter_before(i) else "") + name)
                + "</a></li>"
                for i, (name, _) in enumerate(parts)
            )
            + "</ol>"
        )
        html = (
            "<html lang='ru'><meta charset='utf-8'><body><h1>"
            + escape(title)
            + "</h1>"
            + toc
            + "".join(
                (("<h2>" + escape(chapter_before(i)) + "</h2>") if chapter_before(i) else "")
                + f'<h3 id="scene-{i}">'
                + escape(scene_title)
                + "</h3>"
                + document_html(documents[i] if documents else None, text)
                for i, (scene_title, text) in enumerate(parts)
            )
            + "</body></html>"
        )

        def no_network(url, *args, **kwargs):
            raise ValueError("Внешние ресурсы запрещены")

        pdf = HTML(string=html, url_fetcher=no_network).write_pdf(
            stylesheets=[
                CSS(
                    string="@page {size:A5; margin:18mm} body {font:11pt sans-serif; line-height:1.15}"
                )
            ]
        )
        return file_response(pdf, "application/pdf", "pdf")
    raise HTTPException(422, "Поддерживаемые форматы: txt, md, docx, epub, pdf")


class ImportedText(BaseModel):
    source_file_id: str | None = None
    title: str = Field(min_length=1, max_length=300)
    text: str = Field(max_length=25 * 1024 * 1024)


@router.post("/projects/import/preview")
async def preview_import(file: UploadFile = File(...)):
    data = await file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "Файл превышает 25 МиБ")
    name = file.filename or ""
    ext = name.rsplit(".", 1)[-1].lower()
    if ext in ("txt", "md"):
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise HTTPException(422, "Требуется UTF-8") from exc
    elif ext == "docx":
        from .import_preview import read_docx

        text = await read_docx(data)
    else:
        raise HTTPException(422, "Разрешены TXT, Markdown и DOCX")
    from .import_preview import inspect_text

    return {
        "filename": name,
        "text": text,
        "characters": len(text),
        "structure": inspect_text(text),
        "warnings": [
            "Форматирование и структура могут быть утрачены; документ ещё не импортирован."
        ],
    }


@router.post("/projects/{project_id}/books/{book_id}/import", status_code=201)
def import_text(project_id: str, book_id: str, body: ImportedText, db: Session = Depends(get_db)):
    from .literature import SceneCreate, create_scene

    return create_scene(
        project_id,
        book_id,
        SceneCreate(title=body.title, text=body.text, source_file_id=body.source_file_id),
        db,
    )


def export_project_drafts(project_id: str, db: Session = Depends(get_db)):
    obj = project(db, project_id)
    # This legacy format cannot represent evidence-bound story times.  Refuse
    # rather than silently convert a time-bound assertion to a timeless fact.
    from .assertion_anchors import AssertionTimeAnchor
    from .extraction_decisions import ExtractionDecision

    from .archived_decisions import ArchivedDecision

    if any(db.scalar(select(model.id).where(model.project_id == project_id).limit(1))
           for model in (ExtractionDecision, ArchivedDecision)):
        raise HTTPException(409, "Черновой перенос не сохраняет авторские решения. Используйте полный архив проекта")

    if db.scalar(select(AssertionTimeAnchor.id).where(
        AssertionTimeAnchor.project_id == project_id
    ).limit(1)):
        raise HTTPException(409, "Черновой перенос не сохраняет временные привязки; используйте полный архив проекта")
    books = db.scalars(
        select(Book).where(Book.project_id == project_id).order_by(Book.order, Book.id)
    ).all()
    data = {"title": obj.title, "description": obj.description, "books": [], "facts": []}
    for b in books:
        _, parts = manuscript(db, project_id, b.id)
        data["books"].append(
            {
                "title": b.title,
                "description": b.description,
                "order": b.order,
                "scenes": [{"title": title, "text": text} for title, text in parts],
            }
        )
    facts = db.scalars(select(Fact).where(Fact.project_id == project_id)).all()
    data["facts"] = [
        {"subject": f.subject, "predicate": f.predicate, "value": f.value} for f in facts
    ]
    payload = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    manifest = {
        "format": "bookfactory-draft-transfer",
        "version": 1,
        "sha256": hashlib.sha256(payload).hexdigest(),
        "limitations": [
            "Черновая копия без истории ревизий, веток и принятого канона; не является полной резервной копией."
        ],
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        z.writestr("project.json", payload)
        z.writestr(
            "README_IMPORT.md",
            "Черновая копия BookFactory: импорт создаёт новый проект; канон и история не восстанавливаются.",
        )
    return file_response(out.getvalue(), "application/zip", "zip")


async def import_project_drafts(file: UploadFile = File(...), db: Session = Depends(get_db)):
    raw = await file.read(MAX_ARCHIVE + 1)
    if len(raw) > MAX_ARCHIVE:
        raise HTTPException(413, "Архив превышает лимит")
    z = safe_zip(raw, MAX_UNPACKED, 50000)
    try:
        if {"manifest.json", "project.json"} - set(z.namelist()):
            raise ValueError("Нет manifest.json или project.json")
        if (
            z.getinfo("project.json").file_size > MAX_UPLOAD
            or z.getinfo("manifest.json").file_size > 1024 * 1024
        ):
            raise ValueError("Слишком большой файл описания")
        manifest = json.loads(z.read("manifest.json"))
        payload = z.read("project.json")
        if not isinstance(manifest, dict):
            raise ValueError("Некорректный manifest")
        if manifest.get("format") != "bookfactory-draft-transfer" or manifest.get("version") != 1:
            raise ValueError("Неподдерживаемый формат")
        if manifest.get("sha256") != hashlib.sha256(payload).hexdigest():
            raise ValueError("Контрольная сумма не совпадает")
        data = json.loads(payload)
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("title"), str)
            or not data["title"].strip()
            or len(data["title"]) > 300
        ):
            raise ValueError("Некорректное название")
        books = data.get("books", [])
        facts = data.get("facts", [])
        if (
            not isinstance(books, list)
            or not isinstance(facts, list)
            or len(books) > 5000
            or len(facts) > 50000
        ):
            raise ValueError("Некорректная структура")
        obj = Project(
            id=uid(),
            title=data["title"],
            description=str(data.get("description", "")),
            status="active",
        )
        db.add(obj)
        db.flush()
        scene_count = 0
        for b in books:
            if (
                not isinstance(b, dict)
                or not isinstance(b.get("title"), str)
                or not b["title"].strip()
                or len(b["title"]) > 300
                or not isinstance(b.get("scenes", []), list)
            ):
                raise ValueError("Некорректная книга")
            book_obj = Book(
                id=uid(),
                project_id=obj.id,
                title=b["title"],
                description=str(b.get("description", "")),
                order=int(b.get("order", 0)),
            )
            db.add(book_obj)
            db.flush()
            for idx, s in enumerate(b.get("scenes", [])):
                scene_count += 1
                if (
                    scene_count > 50000
                    or not isinstance(s, dict)
                    or not isinstance(s.get("title"), str)
                    or not s["title"].strip()
                    or len(s["title"]) > 300
                    or not isinstance(s.get("text"), str)
                ):
                    raise ValueError("Некорректная сцена")
                scene_id = uid()
                rev_id = uid()
                db.add(
                    Scene(
                        id=scene_id,
                        project_id=obj.id,
                        book_id=book_obj.id,
                        title=s["title"],
                        order=idx,
                        revision_id=rev_id,
                    )
                )
                db.flush()
                db.add(
                    Revision(
                        id=rev_id,
                        scene_id=scene_id,
                        text=s["text"],
                        sha256=digest(s["text"]),
                        source="import",
                    )
                )
        for f in facts:
            if (
                not isinstance(f, dict)
                or not all(
                    isinstance(f.get(k), str) and f[k].strip()
                    for k in ("subject", "predicate", "value")
                )
                or len(f["subject"]) > 300
                or len(f["predicate"]) > 300
            ):
                raise ValueError("Некорректный факт")
            db.add(
                Fact(
                    project_id=obj.id,
                    subject=f["subject"],
                    predicate=f["predicate"],
                    value=f["value"],
                    source_type="author_declaration",
                    status="proposal",
                )
            )
        db.commit()
        return {
            "id": obj.id,
            "title": obj.title,
            "status": obj.status,
            "warnings": manifest.get("limitations", []),
        }
    except (ValueError, KeyError, TypeError, UnicodeDecodeError, zipfile.BadZipFile) as exc:
        db.rollback()
        raise HTTPException(422, f"Архив не импортирован: {exc}") from exc


from .archive_full import router as archive_router

router.include_router(archive_router)
