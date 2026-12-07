"""Editorial branches pin a snapshot of document heads and never follow a parent implicitly."""

from __future__ import annotations

from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, String, event, inspect, select, update
from sqlalchemy.orm import Mapped, Session, mapped_column

from .db import Base, get_db
from .literature import Revision, Scene, digest, now, project, scene, uid

router = APIRouter(tags=["branches"])


class Branch(Base):
    __tablename__ = "literature_branches"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    title: Mapped[str] = mapped_column(String(300))
    is_main: Mapped[bool] = mapped_column(Boolean, default=False)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    parent_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    parent_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    canon_head_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class BranchHead(Base):
    __tablename__ = "literature_branch_heads"
    branch_id: Mapped[str] = mapped_column(ForeignKey("literature_branches.id"), primary_key=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey("literature_scenes.id"), primary_key=True)
    draft_revision_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    accepted_revision_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


class CanonCommit(Base):
    __tablename__ = "literature_canon_commits"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    branch_id: Mapped[str] = mapped_column(ForeignKey("literature_branches.id"), index=True)
    parent_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey("literature_scenes.id"))
    revision_id: Mapped[str] = mapped_column(ForeignKey("literature_revisions.id"))
    validation_id: Mapped[str] = mapped_column(ForeignKey("literature_validations.id"))
    snapshot: Mapped[dict] = mapped_column(JSON)
    fact_ids: Mapped[list] = mapped_column(JSON, default=list)
    # None denotes an older/manual commit, never evidence of automatic origin.
    auto_state_fact_ids: Mapped[list | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    # Populated only by PostgreSQL's 0075 insert trigger for new, non-restored
    # commits. Historical and imported commits are never backfilled as trusted.
    literary_provenance_v: Mapped[int | None] = mapped_column(nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


@event.listens_for(CanonCommit, 'before_update')
def _immutable_auto_state_marker(_mapper, _connection, target):
    if inspect(target).attrs.auto_state_fact_ids.history.has_changes():
        raise ValueError('Automatic state commit marker is immutable')


class CreateBranch(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    parent_id: str | None = None


class BranchEdit(BaseModel):
    expected_revision_id: str
    text: str
    document: dict | None = None


def main_branch(db: Session, project_id: str) -> Branch:
    branch = db.scalar(
        select(Branch).where(Branch.project_id == project_id, Branch.is_main.is_(True))
    )
    if branch is None:
        branch = Branch(
            id=uid(), project_id=project_id, title="main", is_main=True, parent_snapshot={}
        )
        db.add(branch)
        db.flush()
        for item in db.scalars(select(Scene).where(Scene.project_id == project_id)).all():
            db.add(
                BranchHead(
                    branch_id=branch.id,
                    scene_id=item.id,
                    draft_revision_id=item.revision_id,
                    accepted_revision_id=item.accepted_revision_id,
                )
            )
        db.flush()
    return branch


def get_branch(db: Session, project_id: str, branch_id: str, writable=False) -> Branch:
    obj = db.get(Branch, branch_id)
    if obj is None or obj.project_id != project_id:
        raise HTTPException(404, "Ветка не найдена")
    if writable and obj.archived:
        raise HTTPException(409, "Ветка архивирована")
    return obj


def encode_branch(obj: Branch) -> dict:
    return {
        "id": obj.id,
        "project_id": obj.project_id,
        "title": obj.title,
        "is_main": obj.is_main,
        "archived": obj.archived,
        "parent_id": obj.parent_id,
        "parent_snapshot": obj.parent_snapshot,
        "canon_head_id": obj.canon_head_id,
        "created_at": obj.created_at,
    }


@router.get("/projects/{project_id}/branches")
def list_branches(project_id: str, db: Session = Depends(get_db)):
    obj = project(db, project_id, lock=True)
    if obj.status == "active":
        main_branch(db, project_id)
        db.commit()
    return [
        encode_branch(b)
        for b in db.scalars(
            select(Branch).where(Branch.project_id == project_id).order_by(Branch.created_at)
        ).all()
    ]


@router.post("/projects/{project_id}/branches", status_code=201)
def create_branch(project_id: str, body: CreateBranch, db: Session = Depends(get_db)):
    project(db, project_id, True)
    parent = (
        get_branch(db, project_id, body.parent_id, True)
        if body.parent_id
        else main_branch(db, project_id)
    )
    heads = db.scalars(select(BranchHead).where(BranchHead.branch_id == parent.id)).all()
    snapshot = {
        h.scene_id: {
            "draft_revision_id": h.draft_revision_id,
            "accepted_revision_id": h.accepted_revision_id,
        }
        for h in heads
    }
    obj = Branch(
        id=uid(),
        project_id=project_id,
        title=body.title,
        is_main=False,
        parent_id=parent.id,
        parent_snapshot=snapshot,
        canon_head_id=parent.canon_head_id,
    )
    db.add(obj)
    db.flush()
    for head in heads:
        db.add(
            BranchHead(
                branch_id=obj.id,
                scene_id=head.scene_id,
                draft_revision_id=head.draft_revision_id,
                accepted_revision_id=head.accepted_revision_id,
            )
        )
    db.commit()
    db.refresh(obj)
    return encode_branch(obj)


@router.get("/projects/{project_id}/branches/{branch_id}/scenes/{scene_id}")
def get_branch_scene(project_id: str, branch_id: str, scene_id: str, db: Session = Depends(get_db)):
    from .editor import text_doc

    project(db, project_id)
    get_branch(db, project_id, branch_id)
    obj = scene(db, project_id, scene_id)
    head = db.get(BranchHead, (branch_id, scene_id))
    if head is None:
        raise HTTPException(404, "Сцена отсутствует в снимке ветки")
    rev = db.get(Revision, head.draft_revision_id) if head.draft_revision_id else None
    return {
        "id": scene_id,
        "title": obj.title,
        "branch_id": branch_id,
        "revision_id": head.draft_revision_id,
        "accepted_revision_id": head.accepted_revision_id,
        "text": rev.text if rev else "",
        "document": (rev.document or text_doc(rev.text, rev.id)) if rev else None,
    }


@router.put("/projects/{project_id}/branches/{branch_id}/scenes/{scene_id}")
def edit_branch_scene(
    project_id: str, branch_id: str, scene_id: str, body: BranchEdit, db: Session = Depends(get_db)
):
    project(db, project_id, True)
    branch = get_branch(db, project_id, branch_id, True)
    obj = scene(db, project_id, scene_id)
    if branch.is_main:
        from .literature import save_revision

        return save_revision(
            db, obj, body.expected_revision_id, body.text, "human", document=body.document
        )
    from .editor import text_doc, validate_document

    old = db.get(Revision, body.expected_revision_id)
    new = Revision(
        id=uid(),
        scene_id=scene_id,
        parent_id=body.expected_revision_id,
        text=body.text,
        sha256=digest(body.text),
        source="human",
        provider=old.provider if old else None,
    )
    if body.document is not None:
        new.document = validate_document(body.document, body.text)
    result = db.execute(
        update(BranchHead)
        .where(
            BranchHead.branch_id == branch_id,
            BranchHead.scene_id == scene_id,
            BranchHead.draft_revision_id == body.expected_revision_id,
        )
        .values(draft_revision_id=new.id)
    )
    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "STALE_REVISION")
    db.add(new)
    db.commit()
    return {
        "id": scene_id,
        "title": obj.title,
        "branch_id": branch_id,
        "revision_id": new.id,
        "accepted_revision_id": db.get(BranchHead, (branch_id, scene_id)).accepted_revision_id,
        "text": new.text,
        "document": new.document or text_doc(new.text, new.id),
    }


@router.get("/projects/{project_id}/branches/{branch_id}/changes")
def branch_changes(project_id: str, branch_id: str, db: Session = Depends(get_db)):
    project(db, project_id)
    branch = get_branch(db, project_id, branch_id)
    heads = db.scalars(select(BranchHead).where(BranchHead.branch_id == branch_id)).all()
    return [
        {
            "scene_id": h.scene_id,
            "base": branch.parent_snapshot.get(h.scene_id),
            "draft_revision_id": h.draft_revision_id,
            "accepted_revision_id": h.accepted_revision_id,
        }
        for h in heads
        if branch.parent_snapshot.get(h.scene_id, {}).get("draft_revision_id")
        != h.draft_revision_id
    ]


@router.post("/projects/{project_id}/branches/{branch_id}/archive")
def archive_branch(project_id: str, branch_id: str, db: Session = Depends(get_db)):
    project(db, project_id, True)
    branch = get_branch(db, project_id, branch_id)
    if branch.is_main:
        raise HTTPException(409, "Основную ветку нельзя архивировать")
    branch.archived = True
    db.commit()
    return encode_branch(branch)


def chain_to_scene(db, branch, scene_id, revision_id, fact_id, *, required_head=None):
    """All commits since the original scene acceptance must preserve its fact."""
    from . import literature

    current, visited, source_seen = branch.canon_head_id, set(), required_head is None
    source = None
    while current and current not in visited:
        visited.add(current)
        node = db.get(CanonCommit, current)
        if (
            not node
            or node.project_id != branch.project_id
            or node.branch_id != branch.id
            or not isinstance(node.snapshot, dict)
            or not isinstance(node.fact_ids, list)
            or node.snapshot.get(scene_id, {}).get("accepted_revision_id") != revision_id
        ):
            return None
        if current == required_head:
            source_seen, source = True, node
        if node.scene_id == scene_id:
            validation = db.get(literature.Validation, node.validation_id)
            if (
                node.revision_id != revision_id
                or fact_id not in node.fact_ids
                or not validation
                or validation.project_id != branch.project_id
                or validation.scene_id != scene_id
                or validation.revision_id != revision_id
                or validation.status != "PASS"
            ):
                return None
            if source_seen:
                return (source or node), node
        current = node.parent_id
    return None
