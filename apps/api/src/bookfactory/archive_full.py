"""Portable archive for all data types currently implemented by this application."""
import hashlib
import io
import json
import zipfile
from datetime import datetime

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import get_db
from .literature import Book, Fact, PlanningDocument, Project, Revision, Scene, Validation, WizardConfig, digest, manifest_hash, project, uid
from .branches import Branch, BranchHead, CanonCommit, main_branch
from .releases import BookRelease
from .transfers import MAX_ARCHIVE, MAX_UNPACKED, file_response, safe_zip

router = APIRouter()


class BookRecord(BaseModel):
    id: str
    title: str = Field(min_length=1, max_length=300)
    description: str
    order: int


class SceneRecord(BaseModel):
    id: str
    book_id: str
    title: str = Field(min_length=1, max_length=300)
    order: int
    revision_id: str | None
    accepted_revision_id: str | None


class RevisionRecord(BaseModel):
    id: str
    scene_id: str
    parent_id: str | None
    text: str
    sha256: str
    source: str
    provider: str | None = None
    created_at: datetime


class FactRecord(BaseModel):
    id: str
    subject: str = Field(min_length=1, max_length=300)
    predicate: str = Field(min_length=1, max_length=300)
    value: str
    source_type: str
    status: str
    source_revision_id: str | None = None
    quote: str | None = None
    quote_sha256: str | None = None
    start_offset: int | None = None
    end_offset: int | None = None
    modality: str = "narrated_observation"


class DocumentRecord(BaseModel):
    id: str
    kind: str
    title: str = Field(min_length=1, max_length=300)
    content: str
    sha256: str
    parent_id: str | None
    approved_at: datetime | None
    created_at: datetime


class ValidationRecord(BaseModel):
    id: str
    scene_id: str
    revision_id: str
    status: str
    coverage: dict
    issues: list
    created_at: datetime


class BranchRecord(BaseModel):
    id: str
    title: str = Field(min_length=1, max_length=300)
    is_main: bool
    archived: bool
    parent_id: str | None
    parent_snapshot: dict
    canon_head_id: str | None = None
    created_at: datetime


class BranchHeadRecord(BaseModel):
    branch_id: str
    scene_id: str
    draft_revision_id: str | None
    accepted_revision_id: str | None


class CommitRecord(BaseModel):
    id: str
    branch_id: str
    parent_id: str | None
    scene_id: str
    revision_id: str
    validation_id: str
    snapshot: dict
    fact_ids: list[str] = Field(default_factory=list)
    created_at: datetime


class ReleaseRecord(BaseModel):
    id: str
    book_id: str
    canon_commit_id: str
    manifest: dict
    manifest_sha256: str
    created_at: datetime


class EntityRecord(BaseModel):
    id: str
    name: str = Field(min_length=1, max_length=300)
    kind: str
    description: str


class EventRecord(BaseModel):
    id: str
    entity_id: str
    predicate: str
    value: str
    at: int | None
    reading_order: int | None
    layer: str
    holder_id: str | None
    source: str
    basis_id: str | None


class ScopeRecord(BaseModel):
    scene_id: str
    at: int | None
    reading_order: int | None
    layer: str
    pov_id: str | None
    plan_id: str | None = None


class Archive(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: str
    wizard_config: WizardConfig = Field(default_factory=WizardConfig)
    books: list[BookRecord] = Field(max_length=5000)
    scenes: list[SceneRecord] = Field(max_length=50000)
    revisions: list[RevisionRecord] = Field(max_length=100000)
    facts: list[FactRecord] = Field(max_length=50000)
    documents: list[DocumentRecord] = Field(max_length=50000)
    validations: list[ValidationRecord] = Field(max_length=100000)
    branches: list[BranchRecord] = Field(default_factory=list, max_length=5000)
    branch_heads: list[BranchHeadRecord] = Field(default_factory=list, max_length=200000)
    canon_commits: list[CommitRecord] = Field(default_factory=list, max_length=100000)
    releases: list[ReleaseRecord] = Field(default_factory=list, max_length=100000)
    entities: list[EntityRecord] = Field(default_factory=list, max_length=50000)
    world_events: list[EventRecord] = Field(default_factory=list, max_length=100000)
    scene_scopes: list[ScopeRecord] = Field(default_factory=list, max_length=50000)


def values(obj, names):
    return {name: getattr(obj, name) for name in names}


def remap_refs(value, ids, field=""):
    # Text can itself look like a UUID; only fields that actually carry
    # references and snapshot dictionary keys are eligible for remapping.
    if isinstance(value, str):
        return ids.get(value, value) if field == "id" or field.endswith("_id") or field.endswith("_ids") else value
    if isinstance(value, list): return [remap_refs(item, ids, field) for item in value]
    if isinstance(value, dict): return {ids.get(key, key): remap_refs(item, ids, key) for key, item in value.items()}
    return value


@router.get("/projects/{project_id}/archive-export")
def export_archive(project_id: str, db: Session = Depends(get_db)):
    from .semantic import Entity, WorldEvent, SceneScope
    p = project(db, project_id)
    books = db.scalars(select(Book).where(Book.project_id == project_id).order_by(Book.order, Book.id)).all()
    scenes = db.scalars(select(Scene).where(Scene.project_id == project_id).order_by(Scene.book_id, Scene.order, Scene.id)).all()
    scene_ids = [s.id for s in scenes]
    revisions = db.scalars(select(Revision).where(Revision.scene_id.in_(scene_ids)).order_by(Revision.created_at, Revision.id)).all()
    facts = db.scalars(select(Fact).where(Fact.project_id == project_id).order_by(Fact.id)).all()
    docs = db.scalars(select(PlanningDocument).where(PlanningDocument.project_id == project_id).order_by(PlanningDocument.created_at, PlanningDocument.id)).all()
    validations = db.scalars(select(Validation).where(Validation.project_id == project_id).order_by(Validation.created_at, Validation.id)).all()
    branches = db.scalars(select(Branch).where(Branch.project_id == project_id).order_by(Branch.created_at, Branch.id)).all()
    branch_ids = [b.id for b in branches]
    heads = db.scalars(select(BranchHead).where(BranchHead.branch_id.in_(branch_ids))).all()
    commits = db.scalars(select(CanonCommit).where(CanonCommit.project_id == project_id).order_by(CanonCommit.created_at, CanonCommit.id)).all()
    releases = db.scalars(select(BookRelease).where(BookRelease.project_id == project_id).order_by(BookRelease.created_at, BookRelease.id)).all()
    entities = db.scalars(select(Entity).where(Entity.project_id == project_id)).all()
    events = db.scalars(select(WorldEvent).where(WorldEvent.project_id == project_id)).all()
    scopes = db.scalars(select(SceneScope).where(SceneScope.project_id == project_id)).all()
    data = Archive(title=p.title, description=p.description, wizard_config=p.wizard_config,
        books=[values(x, ("id", "title", "description", "order")) for x in books],
        scenes=[values(x, ("id", "book_id", "title", "order", "revision_id", "accepted_revision_id")) for x in scenes],
        revisions=[values(x, ("id", "scene_id", "parent_id", "text", "sha256", "source", "provider", "created_at")) for x in revisions],
        facts=[values(x, ("id", "subject", "predicate", "value", "source_type", "status", "source_revision_id", "quote", "quote_sha256", "start_offset", "end_offset", "modality")) for x in facts],
        documents=[values(x, ("id", "kind", "title", "content", "sha256", "parent_id", "approved_at", "created_at")) for x in docs],
        validations=[values(x, ("id", "scene_id", "revision_id", "status", "coverage", "issues", "created_at")) for x in validations],
        branches=[values(x, ("id", "title", "is_main", "archived", "parent_id", "parent_snapshot", "canon_head_id", "created_at")) for x in branches],
        branch_heads=[values(x, ("branch_id", "scene_id", "draft_revision_id", "accepted_revision_id")) for x in heads],
        canon_commits=[values(x, ("id", "branch_id", "parent_id", "scene_id", "revision_id", "validation_id", "snapshot", "fact_ids", "created_at")) for x in commits],
        releases=[values(x, ("id", "book_id", "canon_commit_id", "manifest", "manifest_sha256", "created_at")) for x in releases],
        entities=[values(x, ("id", "name", "kind", "description")) for x in entities],
        world_events=[values(x, ("id", "entity_id", "predicate", "value", "at", "reading_order", "layer", "holder_id", "source", "basis_id")) for x in events],
        scene_scopes=[values(x, ("scene_id", "at", "reading_order", "layer", "pov_id", "plan_id")) for x in scopes])
    payload = data.model_dump_json().encode("utf-8")
    manifest = {"format": "bookfactory-implemented-data", "version": 2,
                "sha256": hashlib.sha256(payload).hexdigest(), "files": ["project.json"],
                "limitations": ["Архив содержит данные реализованных модулей.", "После импорта история помечена как непроверенная."]}
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        z.writestr("project.json", payload)
        z.writestr("README_IMPORT.md", "Импорт создаёт новый проект. Архив не содержит ключей; переносит только типы данных, реализованные в этой версии.")
    return file_response(out.getvalue(), "application/zip", "zip")


def validate_archive(data: Archive):
    groups = (data.books, data.scenes, data.revisions, data.facts, data.documents, data.validations, data.branches, data.entities, data.world_events, data.canon_commits, data.releases)
    ids = [x.id for group in groups for x in group]
    if len(ids) != len(set(ids)): raise ValueError("Повторяющийся ID")
    books = {x.id for x in data.books}
    scenes = {x.id: x for x in data.scenes}
    revs = {x.id: x for x in data.revisions}
    docs = {x.id: x for x in data.documents}
    branches = {x.id: x for x in data.branches}
    entities = {x.id: x for x in data.entities}
    events = {x.id: x for x in data.world_events}
    commits = {x.id: x for x in data.canon_commits}
    reports = {x.id: x for x in data.validations}
    fact_ids = {x.id for x in data.facts}
    if sum(1 for b in data.branches if b.is_main) > 1: raise ValueError("Несколько основных веток")
    for s in data.scenes:
        if s.book_id not in books: raise ValueError("Книга сцены не найдена")
        for rid in (s.revision_id, s.accepted_revision_id):
            if rid is not None and (rid not in revs or revs[rid].scene_id != s.id): raise ValueError("Ссылка сцены на ревизию неверна")
    for r in data.revisions:
        if r.scene_id not in scenes or digest(r.text) != r.sha256: raise ValueError("Ревизия или её хеш неверны")
        if r.source not in ("human", "ai", "import", "restore"): raise ValueError("Неизвестный источник ревизии")
        if r.parent_id and (r.parent_id not in revs or revs[r.parent_id].scene_id != r.scene_id or r.parent_id == r.id): raise ValueError("Родитель ревизии неверен")
    for d in data.documents:
        if d.kind not in ("plan", "style") or digest(d.content) != d.sha256: raise ValueError("Документ или его хеш неверны")
        if d.parent_id and (d.parent_id not in docs or docs[d.parent_id].kind != d.kind or d.parent_id == d.id): raise ValueError("Родитель документа неверен")
    for report in data.validations:
        if report.scene_id not in scenes or report.revision_id not in revs or revs[report.revision_id].scene_id != report.scene_id: raise ValueError("Отчёт относится к другой сцене")
    for branch in data.branches:
        if branch.parent_id and branch.parent_id not in branches: raise ValueError("Родитель ветки не найден")
        if branch.canon_head_id and branch.canon_head_id not in commits: raise ValueError("Снимок канона не найден")
        for sid, refs in branch.parent_snapshot.items():
            if sid not in scenes or not isinstance(refs, dict): raise ValueError("Некорректный снимок ветки")
            for name in ("draft_revision_id", "accepted_revision_id"):
                rid = refs.get(name)
                if rid is not None and (rid not in revs or revs[rid].scene_id != sid): raise ValueError("Некорректная ревизия снимка")
    seen_heads = set()
    for h in data.branch_heads:
        if h.branch_id not in branches or h.scene_id not in scenes or (h.branch_id, h.scene_id) in seen_heads: raise ValueError("Некорректная ссылка ветки")
        seen_heads.add((h.branch_id, h.scene_id))
        for rid in (h.draft_revision_id, h.accepted_revision_id):
            if rid is not None and (rid not in revs or revs[rid].scene_id != h.scene_id): raise ValueError("Некорректная ревизия ветки")
        if branches[h.branch_id].is_main and (h.draft_revision_id != scenes[h.scene_id].revision_id or h.accepted_revision_id != scenes[h.scene_id].accepted_revision_id): raise ValueError("Основная ветка не совпадает с рукописью")
    layers = {"reality", "dream", "memory", "plan"}
    kinds = {"character", "place", "item", "secret", "thread", "rule", "organization", "other"}
    predicates = {"status", "health", "location", "owner", "holder", "lost", "holds_clue", "knows", "inferred", "revealed", "belief", "opened", "resolved", "exception", "ability"}
    if any(x.kind not in kinds for x in data.entities): raise ValueError("Некорректный тип сущности")
    for event in data.world_events:
        if event.predicate not in predicates or event.layer not in layers or not event.source.strip() or not event.value.strip(): raise ValueError("Некорректное событие")
        if event.entity_id not in entities or event.holder_id is not None and event.holder_id not in entities or event.basis_id is not None and event.basis_id not in events: raise ValueError("Ссылка события на другой проект")
        if event.holder_id and entities[event.holder_id].kind != "character": raise ValueError("Носитель знания не персонаж")
        if event.predicate in {"knows", "inferred", "holds_clue", "belief"} and not event.holder_id: raise ValueError("Не указан носитель знания")
        if event.predicate == "revealed" and event.reading_order is None: raise ValueError("Не указан порядок раскрытия")
        if event.predicate == "inferred":
            basis = events.get(event.basis_id)
            if not basis or basis.holder_id != event.holder_id or basis.predicate not in {"holds_clue", "knows", "inferred"} or basis.layer != "reality" or basis.at is None or event.at is None or basis.at > event.at:
                raise ValueError("Некорректное основание вывода")
    scope_ids = set()
    for scope in data.scene_scopes:
        if scope.layer not in layers or scope.scene_id not in scenes or scope.scene_id in scope_ids or scope.pov_id is not None and (scope.pov_id not in entities or entities[scope.pov_id].kind != "character"): raise ValueError("Некорректная область сцены")
        if scope.plan_id is not None and (scope.plan_id not in docs or docs[scope.plan_id].kind != "plan" or docs[scope.plan_id].approved_at is None): raise ValueError("Некорректный план сцены")
        scope_ids.add(scope.scene_id)
    for commit in data.canon_commits:
        if commit.branch_id not in branches or commit.scene_id not in scenes or commit.revision_id not in revs or revs[commit.revision_id].scene_id != commit.scene_id or commit.validation_id not in reports or reports[commit.validation_id].revision_id != commit.revision_id or (commit.parent_id and commit.parent_id not in commits):
            raise ValueError("Некорректный commit канона")
        if any(fact_id not in fact_ids for fact_id in commit.fact_ids): raise ValueError("Не найдено утверждение канона")
        for sid, refs in commit.snapshot.items():
            if sid not in scenes or not isinstance(refs, dict): raise ValueError("Некорректный снимок канона")
            for name in ("draft_revision_id", "accepted_revision_id"):
                rid = refs.get(name)
                if rid is not None and (rid not in revs or revs[rid].scene_id != sid): raise ValueError("Некорректная ревизия канона")
    for release in data.releases:
        if release.book_id not in books or release.canon_commit_id not in commits or manifest_hash(release.manifest) != release.manifest_sha256: raise ValueError("Некорректный релиз")
        if release.manifest.get("book_id") != release.book_id or release.manifest.get("canon_commit_id") != release.canon_commit_id: raise ValueError("Некорректный manifest релиза")
        for item in release.manifest.get("scenes", []):
            if not isinstance(item, dict) or item.get("scene_id") not in scenes or item.get("revision_id") not in revs or scenes[item["scene_id"]].book_id != release.book_id or revs[item["revision_id"]].scene_id != item["scene_id"] or revs[item["revision_id"]].text != item.get("text") or revs[item["revision_id"]].sha256 != item.get("sha256"):
                raise ValueError("Некорректная ревизия релиза")
    for f in data.facts:
        if f.status not in ("proposal", "accepted", "rejected") or f.source_type not in ("author_declaration", "model_extraction"): raise ValueError("Источник или статус факта не поддерживается")
        if f.source_type == "model_extraction":
            if f.source_revision_id not in revs or not f.quote or f.start_offset is None or f.end_offset is None: raise ValueError("Отсутствует источник извлечения")
            text = revs[f.source_revision_id].text
            if f.start_offset < 0 or f.end_offset > len(text) or f.end_offset <= f.start_offset or text[f.start_offset:f.end_offset] != f.quote or hashlib.sha256(f.quote.encode("utf-8")).hexdigest() != f.quote_sha256: raise ValueError("Некорректное доказательство")
    # Detect longer cycles; imported history must remain a directed acyclic graph.
    for records in (revs, docs, branches, commits):
        done = set()
        for item in records.values():
            path = set(); cur = item
            while cur and cur.id not in done:
                if cur.id in path: raise ValueError("Цикл в истории")
                path.add(cur.id)
                cur = records.get(cur.parent_id) if cur.parent_id else None
            done.update(path)


@router.post("/archives/import", status_code=201)
async def import_archive(file: UploadFile = File(...), db: Session = Depends(get_db)):
    from .semantic import Entity, WorldEvent, SceneScope
    raw = await file.read(MAX_ARCHIVE + 1)
    if len(raw) > MAX_ARCHIVE: raise HTTPException(413, "Архив превышает лимит")
    z = safe_zip(raw, MAX_UNPACKED, 50000)
    try:
        if {"manifest.json", "project.json"} - set(z.namelist()): raise ValueError("Нет обязательных файлов")
        if z.getinfo("manifest.json").file_size > 1024 * 1024 or z.getinfo("project.json").file_size > 250 * 1024 * 1024: raise ValueError("Слишком большой файл описания")
        manifest = json.loads(z.read("manifest.json")); payload = z.read("project.json")
        if not isinstance(manifest, dict) or manifest.get("format") != "bookfactory-implemented-data" or manifest.get("version") != 2: raise ValueError("Неподдерживаемый формат")
        if manifest.get("sha256") != hashlib.sha256(payload).hexdigest(): raise ValueError("Контрольная сумма не совпадает")
        data = Archive.model_validate_json(payload)
        validate_archive(data)
        ids = {obj.id: uid() for group in (data.books, data.scenes, data.revisions, data.facts, data.documents, data.validations, data.branches, data.entities, data.world_events, data.canon_commits, data.releases) for obj in group}
        p = Project(id=uid(), title=data.title, description=data.description, wizard_config=data.wizard_config.model_dump(), status="active", restored_unverified=True)
        db.add(p); db.flush()
        for x in data.books:
            db.add(Book(id=ids[x.id], project_id=p.id, title=x.title, description=x.description, order=x.order))
        db.flush()
        for x in data.scenes:
            db.add(Scene(id=ids[x.id], project_id=p.id, book_id=ids[x.book_id], title=x.title, order=x.order,
                         revision_id=ids.get(x.revision_id), accepted_revision_id=ids.get(x.accepted_revision_id)))
        db.flush()
        for x in data.revisions:
            db.add(Revision(id=ids[x.id], scene_id=ids[x.scene_id], parent_id=ids.get(x.parent_id), text=x.text,
                            sha256=x.sha256, source=x.source, provider=x.provider, created_at=x.created_at))
        for x in data.facts:
            db.add(Fact(id=ids[x.id], project_id=p.id, subject=x.subject, predicate=x.predicate, value=x.value,
                        source_type=x.source_type, status=x.status, source_revision_id=ids.get(x.source_revision_id),
                        quote=x.quote, quote_sha256=x.quote_sha256, start_offset=x.start_offset, end_offset=x.end_offset,
                        modality=x.modality))
        for x in data.documents:
            db.add(PlanningDocument(id=ids[x.id], project_id=p.id, kind=x.kind, title=x.title, content=x.content,
                                   sha256=x.sha256, parent_id=ids.get(x.parent_id), approved_at=x.approved_at, created_at=x.created_at))
        db.flush()
        for x in data.validations:
            db.add(Validation(id=ids[x.id], project_id=p.id, scene_id=ids[x.scene_id], revision_id=ids[x.revision_id],
                              status=x.status, coverage=remap_refs(x.coverage, ids), issues=remap_refs(x.issues, ids), created_at=x.created_at))
        for x in data.branches:
            db.add(Branch(id=ids[x.id], project_id=p.id, title=x.title, is_main=x.is_main, archived=x.archived,
                          parent_id=ids.get(x.parent_id), parent_snapshot=remap_refs(x.parent_snapshot, ids),
                          canon_head_id=ids.get(x.canon_head_id), created_at=x.created_at))
        db.flush()
        for h in data.branch_heads:
            db.add(BranchHead(branch_id=ids[h.branch_id], scene_id=ids[h.scene_id],
                              draft_revision_id=ids.get(h.draft_revision_id), accepted_revision_id=ids.get(h.accepted_revision_id)))
        db.flush()
        for x in data.canon_commits:
            db.add(CanonCommit(id=ids[x.id], project_id=p.id, branch_id=ids[x.branch_id], parent_id=ids.get(x.parent_id),
                               scene_id=ids[x.scene_id], revision_id=ids[x.revision_id], validation_id=ids[x.validation_id],
                               snapshot=remap_refs(x.snapshot, ids), fact_ids=[ids[f] for f in x.fact_ids], created_at=x.created_at))
        db.flush()
        for x in data.releases:
            content = remap_refs(x.manifest, ids)
            db.add(BookRelease(id=ids[x.id], project_id=p.id, book_id=ids[x.book_id], canon_commit_id=ids[x.canon_commit_id],
                               manifest=content, manifest_sha256=manifest_hash(content), created_at=x.created_at))
        db.flush()
        if not any(x.is_main for x in data.branches): main_branch(db, p.id)
        for x in data.entities:
            db.add(Entity(id=ids[x.id], project_id=p.id, name=x.name, kind=x.kind, description=x.description))
        db.flush()
        imported_events = []
        for x in data.world_events:
            event = WorldEvent(id=ids[x.id], project_id=p.id, entity_id=ids[x.entity_id], predicate=x.predicate,
                               value=x.value, at=x.at, reading_order=x.reading_order, layer=x.layer,
                               holder_id=ids.get(x.holder_id), source=x.source, basis_id=None)
            db.add(event); imported_events.append((event, x))
        db.flush()
        for event, original in imported_events: event.basis_id = ids.get(original.basis_id)
        for x in data.scene_scopes:
            db.add(SceneScope(project_id=p.id, scene_id=ids[x.scene_id], at=x.at, reading_order=x.reading_order,
                              layer=x.layer, pov_id=ids.get(x.pov_id), plan_id=ids.get(x.plan_id)))
        db.commit()
        return {"id": p.id, "title": p.title, "status": p.status, "restored_unverified": True,
                "warnings": ["Восстановлены данные реализованных модулей; импортированный канон требует проверки."]}
    except (ValueError, KeyError, TypeError, UnicodeDecodeError, zipfile.BadZipFile, ValidationError) as exc:
        db.rollback()
        raise HTTPException(422, f"Архив не импортирован: {exc}") from exc
