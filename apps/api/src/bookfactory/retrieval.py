"""Project/branch/snapshot-scoped lexical and semantic search of accepted revisions."""

import math
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import (
    JSON,
    ForeignKey,
    String,
    Text,
    DDL,
    bindparam,
    event,
    func,
    literal_column,
    or_,
    select,
    text,
)
from sqlalchemy.types import UserDefinedType
from sqlalchemy.dialects.postgresql.base import ischema_names
from sqlalchemy.orm import Mapped, Session, mapped_column
from .branches import BranchHead, main_branch, get_branch
from .db import Base, SessionLocal, get_db
from .literature import Revision, Scene, project, uid
from .providers import adapter, effective, get_binding, now
from .adapters import normalize_error
from .semantic import SceneScope

router = APIRouter(prefix="/projects/{project_id}/retrieval", tags=["Поиск"])


class IndexBuild(Base):
    __tablename__ = "retrieval_builds"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    branch_id: Mapped[str] = mapped_column(ForeignKey("literature_branches.id"), index=True)
    binding: Mapped[dict] = mapped_column(JSON)
    snapshot: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(30), default="queued", index=True)
    finished_chunks: Mapped[int] = mapped_column(default=0)
    dimensions: Mapped[int | None] = mapped_column()
    created_at: Mapped[int] = mapped_column(default=now)
    updated_at: Mapped[int] = mapped_column(default=now)
    error: Mapped[str | None] = mapped_column(String(60))


class Chunk(Base):
    __tablename__ = "retrieval_chunks"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    build_id: Mapped[str] = mapped_column(ForeignKey("retrieval_builds.id"), index=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey("literature_scenes.id"))
    revision_id: Mapped[str] = mapped_column(ForeignKey("literature_revisions.id"), index=True)
    start_offset: Mapped[int] = mapped_column()
    content: Mapped[str] = mapped_column(Text)


class Vector(UserDefinedType):
    cache_ok = True

    def __init__(self, *args):
        pass

    def get_col_spec(self, **kwargs):
        return "VECTOR"


ischema_names.setdefault("vector", Vector)


class StoredVector(Base):
    __tablename__ = "retrieval_vectors"
    chunk_id: Mapped[str] = mapped_column(
        ForeignKey("retrieval_chunks.id", ondelete="CASCADE"), primary_key=True
    )
    embedding: Mapped[str] = mapped_column(Vector().with_variant(Text(), "sqlite"))


event.listen(
    Revision.__table__,
    "after_create",
    DDL(
        "ALTER TABLE literature_revisions ADD COLUMN search_vector tsvector GENERATED ALWAYS AS (to_tsvector('russian'::regconfig,text)) STORED"
    ).execute_if(dialect="postgresql"),
)
event.listen(
    Revision.__table__,
    "after_create",
    DDL(
        "CREATE INDEX ix_revision_search_vector ON literature_revisions USING gin(search_vector)"
    ).execute_if(dialect="postgresql"),
)


def snapshot(db, branch):
    return dict(
        db.execute(
            select(BranchHead.scene_id, BranchHead.accepted_revision_id).where(
                BranchHead.branch_id == branch.id, BranchHead.accepted_revision_id.is_not(None)
            )
        ).all()
    )


def selected_branch(db, project_id, id=None):
    project(db, project_id, lock=id is None)
    if id:
        return get_branch(db, project_id, id)
    return main_branch(db, project_id)


def uncovered_anchor_revisions(db, project_id):
    """Find anchored revisions with accepted observations lacking sound evidence."""
    from .assertion_anchors import AssertionTimeAnchor, assertion_fingerprint
    from .literature import Fact

    anchors = db.scalars(select(AssertionTimeAnchor).where(
        AssertionTimeAnchor.project_id == project_id
    )).all()
    if not anchors:
        return set()
    if len(anchors) > 500:
        # Avoid unbounded evidence lookups; excluding more text is safer than
        # showing a revision whose coverage has not been checked.
        return {anchor.revision_id for anchor in anchors}
    grouped = {}
    unsafe = set()
    for anchor in anchors:
        revision = db.get(Revision, anchor.revision_id)
        original = db.get(Fact, anchor.fact_id)
        try:
            if (not revision or revision.scene_id != anchor.scene_id or not original
                or original.project_id != project_id
                or assertion_fingerprint(original, revision) != anchor.fingerprint):
                raise ValueError("Invalid anchor")
        except (HTTPException, ValueError):
            unsafe.add(anchor.revision_id)
            continue
        grouped.setdefault(anchor.revision_id, set()).add(anchor.fingerprint)
    facts = db.scalars(select(Fact).where(
        Fact.project_id == project_id,
        Fact.status == "accepted",
        Fact.modality == "narrated_observation",
        Fact.source_revision_id.in_(select(AssertionTimeAnchor.revision_id).where(
            AssertionTimeAnchor.project_id == project_id
        )),
    )).all()
    for fact in facts:
        if fact.source_type == "author_correction":
            # Corrections have their own anchored, independently verified
            # provenance. Their visibility is enforced separately by
            # correction_hidden_revisions; do not require a second, unrelated
            # extraction anchor that can never identify this corrected atom.
            from .temporal_facts import correction_marker

            correction_marker(db, project_id, fact)
            continue
        revision = db.get(Revision, fact.source_revision_id)
        try:
            fingerprint = assertion_fingerprint(fact, revision) if revision else None
        except HTTPException:
            fingerprint = None
        if not fingerprint or fingerprint not in grouped.get(fact.source_revision_id, set()):
            unsafe.add(fact.source_revision_id)
    return unsafe

def correction_hidden_revisions(db, project_id, branch_id, clock=None, reader=None,
                                calendar="story", layer="reality"):
    """Hide non-visible corrections; a broken proof stops context generation.

    Unscoped owner search may read proven corrections regardless of story time.
    Alternative branches do not inherit main-only correction proof.
    """
    from .literature import Fact
    from .temporal_facts import correction_marker
    from .omission_canon import require_historical_support

    verified_omissions = require_historical_support(db, project_id)

    facts = list(db.scalars(select(Fact).where(
        Fact.project_id == project_id, Fact.status == "accepted",
        Fact.source_type == "author_correction",
    ).limit(501)))
    scoped = clock is not None or reader is not None
    if len(facts) > 500 or any(not f.source_revision_id for f in facts):
        raise HTTPException(409, "Не подтверждена полнота исправленных фактов для поиска")
    branch = get_branch(db, project_id, branch_id)
    hidden = set()
    if verified_omissions:
        # A raw excerpt can disclose an actor-only intention, while retrieval
        # has no point-of-view argument. Exclude its whole revision.
        hidden.update(db.scalars(select(Fact.source_revision_id).where(
            Fact.project_id == project_id, Fact.id.in_(verified_omissions))))
    for fact in facts:
        try:
            fact_calendar, fact_layer, fact_tick, _ = correction_marker(db, project_id, fact)
        except (HTTPException, ValueError, TypeError, KeyError, AttributeError):
            raise HTTPException(409, "Не подтверждено происхождение исправленного факта для поиска")
        if (not branch.is_main or (scoped and (clock is None or reader is None
            or fact_tick > clock or fact_calendar != calendar or fact_layer != layer))):
            hidden.add(fact.source_revision_id)
    return hidden


def matched(
    db,
    project_id,
    branch_id,
    q,
    limit=12,
    clock=None,
    reader=None,
    calendar="story",
    layer="reality",
):
    query = (
        select(Scene, Revision)
        .join(BranchHead, BranchHead.scene_id == Scene.id)
        .join(Revision, Revision.id == BranchHead.accepted_revision_id)
        .where(
            Scene.project_id == project_id,
            BranchHead.branch_id == branch_id,
            Revision.scene_id == Scene.id,
        )
    )
    if (clock is None) != (reader is None):
        return []
    hidden_corrections = correction_hidden_revisions(
        db, project_id, branch_id, clock, reader, calendar, layer
    )
    if hidden_corrections:
        query = query.where(~Revision.id.in_(hidden_corrections))
    if clock is not None or reader is not None:
        if clock is None or reader is None:
            return []
        query = query.join(SceneScope, SceneScope.scene_id == Scene.id).where(
            SceneScope.at <= clock,
            SceneScope.reading_order < reader,
            func.coalesce(SceneScope.calendar_id, "story") == calendar,
            SceneScope.layer == layer,
        )
        # A previous scene can contain facts later than its starting time. A
        # whole returned excerpt could reveal any of them, so exclude the
        # entire revision unless every explicit anchor is visible at this
        # clock and in this world. Anchor declarations currently belong only
        # to main; they cannot establish an alternative branch's chronology.
        from .assertion_anchors import AssertionTimeAnchor

        branch = get_branch(db, project_id, branch_id)
        anchors = select(AssertionTimeAnchor.id).where(
            AssertionTimeAnchor.project_id == project_id,
            AssertionTimeAnchor.scene_id == Scene.id,
            AssertionTimeAnchor.revision_id == Revision.id,
        )
        if branch.is_main:
            anchors = anchors.where(or_(
                AssertionTimeAnchor.at > clock,
                AssertionTimeAnchor.calendar_id != calendar,
                AssertionTimeAnchor.layer != layer,
            ))
        query = query.where(~anchors.exists())
        uncovered = uncovered_anchor_revisions(db, project_id)
        if len(uncovered) > 500:
            # Bound SQL parameter counts conservatively for very large projects.
            any_anchor = select(AssertionTimeAnchor.id).where(
                AssertionTimeAnchor.project_id == project_id,
                AssertionTimeAnchor.scene_id == Scene.id,
                AssertionTimeAnchor.revision_id == Revision.id,
            )
            query = query.where(~any_anchor.exists())
        elif uncovered:
            query = query.where(~Revision.id.in_(uncovered))
    if db.get_bind().dialect.name == "postgresql":
        lexical = literal_column("literature_revisions.search_vector")
        tsquery = func.websearch_to_tsquery(text("'russian'::regconfig"), q)
        query = query.where(lexical.op("@@")(tsquery)).order_by(
            func.ts_rank_cd(lexical, tsquery).desc(), Scene.id
        )
    else:
        query = query.where(Revision.text.contains(q, autoescape=True)).order_by(Scene.id)
    results = []
    for scene, rev in db.execute(query.limit(limit)):
        pos = max(0, rev.text.casefold().find(q.casefold()) - 160)
        results.append(
            {
                "scene_id": scene.id,
                "title": scene.title,
                "revision_id": rev.id,
                "hash": rev.sha256,
                "start": pos,
                "text": rev.text[pos : pos + 640],
                "source": "full_text",
            }
        )
    return results


def build_json(item):
    return {
        k: getattr(item, k)
        for k in (
            "id",
            "branch_id",
            "status",
            "finished_chunks",
            "dimensions",
            "created_at",
            "updated_at",
            "error",
        )
    }


@router.get("/indexes")
def indexes(project_id: str, db: Session = Depends(get_db)):
    project(db, project_id)
    return [
        build_json(b)
        for b in db.scalars(
            select(IndexBuild)
            .where(IndexBuild.project_id == project_id)
            .order_by(IndexBuild.created_at.desc())
            .limit(50)
        )
    ]


class BuildInput(BaseModel):
    branch_id: str | None = None


@router.post("/indexes", status_code=202)
def create_index(project_id: str, body: BuildInput, db: Session = Depends(get_db)):
    project(db, project_id, True)
    branch = selected_branch(db, project_id, body.branch_id)
    bind = effective(db, project_id)["bindings"].get("embeddings")
    if not bind:
        raise HTTPException(409, "Назначьте модель для embeddings в настройках ИИ")
    c, m, family = get_binding(db, bind)
    from .providers import require_operation

    require_operation(c, m, family, "embeddings")
    existing = db.scalar(
        select(IndexBuild).where(
            IndexBuild.branch_id == branch.id, IndexBuild.status.in_(["queued", "running"])
        )
    )
    if existing:
        return build_json(existing)
    build = IndexBuild(
        project_id=project_id, branch_id=branch.id, snapshot=snapshot(db, branch), binding=bind
    )
    db.add(build)
    db.commit()
    return build_json(build)


def valid_vector(values, size=None):
    if (
        not values
        or len(values) > 16000
        or (size and size != len(values))
        or not all(math.isfinite(x) for x in values)
    ):
        raise ValueError("embedding_dimensions")
    return "[" + ",".join(format(float(v), ".9g") for v in values) + "]"


def index_one(id):
    with SessionLocal.begin() as db:
        b = db.scalar(select(IndexBuild).where(IndexBuild.id == id).with_for_update())
        if not b or b.status != "queued":
            return
        b.status, b.updated_at = "running", now()
        bind = b.binding
    api = None
    try:
        with SessionLocal() as db:
            c, _, _ = get_binding(db, bind)
            api = adapter(c)
        dim = None
        for scene_id, rev_id in sorted(b.snapshot.items()):
            with SessionLocal() as db:
                rev = db.get(Revision, rev_id)
                if rev is None or rev.scene_id != scene_id:
                    raise ValueError("stale_source")
                content = rev.text
            for pos in range(0, len(content), 900):
                chunk = content[pos : pos + 1000]
                from .permits import permit

                with permit():
                    values = api.embed(bind["model"], chunk)
                vector = valid_vector(values, dim)
                dim = len(values)
                with SessionLocal.begin() as db:
                    row = db.scalar(select(IndexBuild).where(IndexBuild.id == id).with_for_update())
                    if row.status != "running":
                        return
                    part = Chunk(
                        id=uid(),
                        build_id=id,
                        scene_id=scene_id,
                        revision_id=rev_id,
                        start_offset=pos,
                        content=chunk,
                    )
                    db.add(part)
                    db.flush()
                    db.execute(
                        text(
                            "INSERT INTO retrieval_vectors (chunk_id, embedding) VALUES (:id,CAST(:vector AS vector))"
                        ),
                        {"id": part.id, "vector": vector},
                    )
                    row.finished_chunks += 1
                    row.dimensions, row.updated_at = dim, now()
        status, error = "ready", None
    except Exception as exc:
        status, error = "failed", normalize_error(exc)
    finally:
        if api:
            api.close()
    with SessionLocal.begin() as db:
        row = db.get(IndexBuild, id)
        if row.status == "running":
            row.status, row.error, row.updated_at = status, error, now()


@router.get("")
def retrieve(
    project_id: str,
    q: str = Query(min_length=1, max_length=200),
    branch_id: str | None = None,
    mode: Literal["text", "semantic"] = "text",
    db: Session = Depends(get_db),
):
    branch = selected_branch(db, project_id, branch_id)
    lexical = matched(db, project_id, branch.id, q)
    if mode == "text":
        return {"items": lexical, "mode": "full_text"}
    bind = effective(db, project_id)["bindings"].get("embeddings")
    active = snapshot(db, branch)
    hidden_corrections = correction_hidden_revisions(db, project_id, branch.id)
    allowed_revisions = sorted(set(active.values()) - hidden_corrections)
    if not allowed_revisions:
        return {"items": lexical, "mode": "full_text"}
    builds = db.scalars(
        select(IndexBuild)
        .where(IndexBuild.branch_id == branch.id, IndexBuild.status == "ready")
        .order_by(IndexBuild.created_at.desc())
        .limit(10)
    )
    b = next((x for x in builds if x.binding == bind and x.snapshot == active), None)
    if not b or not b.dimensions:
        return {
            "items": lexical,
            "mode": "full_text",
            "warning": "Актуальный векторный индекс отсутствует",
        }
    c, _, _ = get_binding(db, bind)
    api = adapter(c)
    try:
        from .permits import permit

        with permit():
            vector = valid_vector(api.embed(bind["model"], q), b.dimensions)
    except Exception:
        return {"items": lexical, "mode": "full_text", "warning": "Модель поиска недоступна"}
    finally:
        api.close()
    # Restrict the candidate set to an exact build before comparing native vectors.
    hits = db.execute(
        text("""WITH scoped AS MATERIALIZED (
        SELECT c.*,v.embedding FROM retrieval_chunks c JOIN retrieval_vectors v ON v.chunk_id=c.id
        WHERE c.build_id=:build AND c.revision_id IN :allowed)
        SELECT scene_id,revision_id,start_offset,content FROM scoped
        ORDER BY embedding <=> CAST(:vector AS vector) LIMIT 12""").bindparams(
            bindparam("allowed", expanding=True)),
        {"build": b.id, "vector": vector, "allowed": allowed_revisions},
    ).mappings()
    semantic = [
        {
            "scene_id": r["scene_id"],
            "revision_id": r["revision_id"],
            "start": r["start_offset"],
            "text": r["content"],
            "source": "vector",
        }
        for r in hits
    ]
    seen = set()
    merged = []
    for item in lexical[:4] + semantic + lexical[4:]:
        key = (item["revision_id"], item["start"])
        if key not in seen:
            merged.append(item)
            seen.add(key)
    return {"items": merged[:12], "mode": "hybrid", "index": b.id}
