"""Private persisted source lineage. It does not authorise retries or canon."""
from sqlalchemy import JSON, ForeignKey, Integer, String, UniqueConstraint, select
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base
from . import issue_lineage, literature


class IssueRecord(Base):
    __tablename__ = "issue_records"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey("literature_scenes.id"), index=True)
    root: Mapped[dict] = mapped_column(JSON)


class IssueLink(Base):
    __tablename__ = "issue_source_links"
    __table_args__ = (UniqueConstraint("issue_id", "position"), UniqueConstraint("issue_id", "revision_id"))
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    issue_id: Mapped[str] = mapped_column(ForeignKey("issue_records.id"), index=True)
    revision_id: Mapped[str] = mapped_column(ForeignKey("literature_revisions.id"))
    position: Mapped[int] = mapped_column(Integer)
    link: Mapped[dict] = mapped_column(JSON)


class IssueRun(Base):
    __tablename__ = "issue_runs"
    __table_args__ = (UniqueConstraint("issue_id", "run_id"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    issue_id: Mapped[str] = mapped_column(ForeignKey("issue_records.id"), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("editorial_runs.id"), index=True)


def attach_snapshot(db, project_id, scene_id, revision, snapshot, run):
    """Associate exact omissions with a run, without guessing cross-version identity."""
    from sqlalchemy.exc import IntegrityError
    if run.project_id != project_id or run.scene_id != scene_id or run.kind != "correction_review":
        raise ValueError("Run outside issue scope")
    _scene(db, project_id, scene_id)
    if revision is None or snapshot.get("revision_id") != revision.id:
        raise ValueError("Snapshot revision mismatch")
    seen = set()
    for omission in snapshot.get("omissions", []):
        record = issue_lineage.open_omission(project_id, scene_id, revision,
                                             omission.get("start_offset"), omission.get("end_offset"))
        if record["root"]["source"]["quote"] != omission.get("quote"):
            raise ValueError("Snapshot quotation mismatch")
        issue_id = record["id"]
        if issue_id in seen:
            raise ValueError("Duplicate issue")
        seen.add(issue_id)
        if db.get(IssueRecord, issue_id) is None:
            try:
                with db.begin_nested():
                    db.add(IssueRecord(id=issue_id, project_id=project_id, scene_id=scene_id, root=record["root"]))
                    db.flush()
            except IntegrityError:
                if db.get(IssueRecord, issue_id) is None:
                    raise
        stored, _ = read(db, project_id, scene_id, issue_id)
        if stored["root"] != record["root"]:
            raise ValueError("Issue source mismatch")
        db.add(IssueRun(id=issue_lineage._hash([issue_id, run.id]), issue_id=issue_id, run_id=run.id))
    db.flush()


def run_issues(db, run):
    """List only verified local links, retaining run statuses as recorded."""
    from .jobs import Run
    links = db.scalars(select(IssueRun).where(IssueRun.run_id == run.id)).all()
    result = []
    for link in links:
        record, _ = read(db, run.project_id, run.scene_id, link.issue_id)
        rows = db.execute(select(IssueRun, Run).join(Run, IssueRun.run_id == Run.id)
                          .where(IssueRun.issue_id == link.issue_id).order_by(Run.created_at, Run.id)).all()
        if any(r.project_id != run.project_id or r.scene_id != run.scene_id or r.kind != "correction_review"
               for _, r in rows):
            raise ValueError("Issue run outside scope")
        source = record["root"]["source"]
        for _, r in rows:
            snapshot = r.source.get("correction_snapshot") if isinstance(r.source, dict) else None
            if not isinstance(snapshot, dict) or snapshot.get("revision_id") != source["revision_id"]:
                raise ValueError("Issue run revision mismatch")
            omissions = snapshot.get("omissions")
            if not isinstance(omissions, list) or sum(
                isinstance(item, dict) and item.get("start_offset") == source["start"]
                and item.get("end_offset") == source["end"] and item.get("quote") == source["quote"]
                for item in omissions) != 1:
                raise ValueError("Issue run evidence mismatch")
        result.append({"id": record["id"], "source": record["root"]["source"],
                       "runs": [{"id": r.id, "status": r.status} for _, r in rows]})
    return result


def _scene(db, project_id, scene_id):
    scene = db.get(literature.Scene, scene_id)
    if scene is None or scene.project_id != project_id:
        raise ValueError("Scene outside project")


def read(db, project_id, scene_id, issue_id, *, lock=False):
    _scene(db, project_id, scene_id)
    query = select(IssueRecord).where(IssueRecord.id == issue_id, IssueRecord.project_id == project_id,
                                      IssueRecord.scene_id == scene_id)
    if lock:
        query = query.with_for_update()
    row = db.scalar(query)
    if row is None:
        raise ValueError("Unknown issue")
    rows = db.scalars(select(IssueLink).where(IssueLink.issue_id == issue_id).order_by(IssueLink.position)).all()
    if any(item.position != index for index, item in enumerate(rows)):
        raise ValueError("Incomplete issue chain")
    record = {"id": row.id, "root": row.root, "links": [item.link for item in rows]}
    ids = [row.root.get("source", {}).get("revision_id"), *(item.revision_id for item in rows)]
    revisions = {id: db.get(literature.Revision, id) for id in ids}
    issue_lineage.verify(record, project_id, scene_id, revisions)
    if any(item.revision_id != item.link.get("source", {}).get("revision_id") for item in rows):
        raise ValueError("Wrong issue revision")
    return record, revisions


def create(db, project_id, scene_id, revision_id, start, end):
    _scene(db, project_id, scene_id)
    revision = db.get(literature.Revision, revision_id)
    if revision is None:
        raise ValueError("Unknown revision")
    record = issue_lineage.open_omission(project_id, scene_id, revision, start, end)
    with db.begin_nested():
        db.add(IssueRecord(id=record["id"], project_id=project_id, scene_id=scene_id, root=record["root"]))
        db.flush()
    return record["id"]


def append(db, project_id, scene_id, issue_id, revision_id, start, end):
    with db.begin_nested():
        record, revisions = read(db, project_id, scene_id, issue_id, lock=True)
        revision = db.get(literature.Revision, revision_id)
        if revision is None:
            raise ValueError("Unknown revision")
        updated = issue_lineage.extend(record, project_id, scene_id, revisions, revision, start, end)
        link = updated["links"][-1]
        db.add(IssueLink(id=issue_lineage._hash(link), issue_id=issue_id, revision_id=revision_id,
                         position=len(record["links"]), link=link))
        db.flush()
    return updated
