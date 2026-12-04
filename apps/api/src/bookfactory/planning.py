"""Plan proposals are project documents and require separate author approval."""

from fastapi.encoders import jsonable_encoder
from fastapi import HTTPException
from pydantic import BaseModel, Field
from typing import Literal
from sqlalchemy import select
from .literature import Book, Fact, PlanningDocument, digest, document_json, project, uid


def planning_facts(db, project_id, facts):
    """Distinguish point-in-time observations from enduring declarations."""
    from .omission_canon import require_historical_support
    require_historical_support(db, project_id)
    from fastapi import HTTPException
    from .assertion_anchors import AssertionTimeAnchor, assertion_fingerprint
    from .literature import Revision

    anchors = db.scalars(select(AssertionTimeAnchor).where(
        AssertionTimeAnchor.project_id == project_id
    )).all()
    by_key = {(a.revision_id, a.fingerprint): a for a in anchors}
    anchored_revisions = {a.revision_id for a in anchors}
    output = []
    for fact in facts:
        if fact.project_id != project_id:
            raise HTTPException(409, "Факт относится к другому проекту")
        if fact.source_type == "omission_correction":
            # Planning is global and has no POV, so it cannot receive a
            # private narrated intention even when its proof is valid.
            continue
        row = {"subject": fact.subject, "predicate": fact.predicate, "value": fact.value}
        if fact.source_type == "author_correction":
            from .temporal_facts import correction_marker

            calendar, layer, tick, fingerprint = correction_marker(db, project_id, fact)
            row.update({"source_revision_id": fact.source_revision_id, "quote": fact.quote,
                        "fingerprint": fingerprint, "story_time": {
                            "at": str(tick), "calendar_id": calendar, "layer": layer,
                            "justification": "Подтверждённое время исправления",
                        }})
        if fact.source_revision_id in anchored_revisions and fact.source_type == "model_extraction":
            revision = db.get(Revision, fact.source_revision_id)
            if not revision:
                raise HTTPException(409, "Отсутствует ревизия временного факта")
            if fact.modality == "narrated_observation":
                fingerprint = assertion_fingerprint(fact, revision)
                anchor = by_key.get((revision.id, fingerprint))
                if not anchor:
                    if fact.predicate.strip().casefold() == "decorative_detail":
                        row.update({"source_revision_id": revision.id, "quote": fact.quote,
                                    "time_unknown": True})
                        output.append(row)
                        continue
                    raise HTTPException(409, "Нет временной привязки наблюдения")
                origin = db.get(Fact, anchor.fact_id)
                if (not origin or origin.project_id != project_id
                    or revision.scene_id != anchor.scene_id
                    or assertion_fingerprint(origin, revision) != fingerprint):
                    raise HTTPException(409, "Повреждено основание временной привязки")
                row.update({"source_revision_id": revision.id, "quote": fact.quote,
                            "fingerprint": fingerprint, "story_time": {
                                "at": str(anchor.at), "calendar_id": anchor.calendar_id,
                                "layer": anchor.layer, "justification": anchor.justification,
                            }})
        output.append(row)
    return output


class BookOutline(BaseModel):
    title: str
    dramatic_question: str
    character_arc: str
    chapters: list[str]


class SeriesOutline(BaseModel):
    title: str
    logline: str
    promise: str
    conflict: str
    synopsis: str
    books: list[BookOutline]
    open_questions: list[str]


class ProposalCriterion(BaseModel):
    status: Literal["PASS", "FAIL", "INCONCLUSIVE"]
    reason: str = Field(min_length=1, max_length=4000)


class ProposalFinding(BaseModel):
    severity: Literal["minor", "major", "blocker"]
    description: str = Field(min_length=1, max_length=4000)
    quote: str = Field(min_length=1, max_length=4000)


class ProposalReview(BaseModel):
    canon: ProposalCriterion
    source_fidelity: ProposalCriterion
    completeness: ProposalCriterion
    findings: list[ProposalFinding]


PROPOSAL_REVIEW_PROMPT = (
    "Независимо проверь предложение против переданных источников и указаний. "
    "Проверь соответствие канону, достоверность и полноту; не выдумывай факты. "
    "Для каждого критерия верни PASS, FAIL или INCONCLUSIVE и конкретное основание. "
    "При недостатке сведений используй INCONCLUSIVE. В каждом замечании дословно процитируй предложение."
)


def proposal_review_passes(proposal, review):
    """Reject incomplete verdicts and findings unsupported by the exact proposal."""
    import json
    try:
        value = ProposalReview.model_validate(review)
    except Exception:
        return False
    text = json.dumps(proposal, sort_keys=True, ensure_ascii=False) if isinstance(proposal, dict) else proposal
    return (isinstance(text, str) and all(getattr(value, key).status == "PASS" and getattr(value, key).reason.strip()
            for key in ("canon", "source_fidelity", "completeness"))
            and all(f.severity == "minor" and f.quote.strip() and f.quote in text and f.description.strip()
                    for f in value.findings))


def different_models(creator, critic):
    def identity(record):
        provider, model = record.get("provider"), record.get("actual_model")
        if not isinstance(provider, str) or not provider.strip() or not isinstance(model, str) or not model.strip():
            return None
        return provider.strip().casefold(), model.strip().casefold().removeprefix("models/")
    first, second = identity(creator), identity(critic)
    return bool(first and second and first != second)


def verify_document_review(db, document):
    """Approval must recheck the exact review and still-current source under project lock."""
    from .jobs import Run, scene_context
    import hashlib
    import json
    evidence = document.review_evidence or {}
    run_id = evidence.get("run_id")
    run = db.get(Run, run_id) if run_id else None
    if not run or run.project_id != document.project_id or run.status != "succeeded":
        raise HTTPException(409, "Нет подтверждённой независимой проверки документа")
    steps = run.steps or []
    creators = [s for s in steps if s.get("role") in {"architect", "planner", "summarizer"} and s.get("status") == "succeeded"]
    reviewers = [s for s in steps if s.get("role") == "proposal_reviewer" and s.get("status") == "succeeded"]
    if len(creators) != 1 or len(reviewers) != 1:
        raise HTTPException(409, "Проверка документа неполна")
    creator, critic = creators[0], reviewers[0]
    title, body = proposal_content(run, creator)
    source_hash = hashlib.sha256(json.dumps(run.source, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    if (critic.get("document_id") != document.id or document.sha256 != digest(document.content)
            or evidence.get("document_sha256") != document.sha256
            or document.title != title[:300] or document.content != body
            or creator.get("source_manifest_hash") != source_hash or critic.get("source_manifest_hash") != source_hash
            or critic.get("reviewed_proposal_hash") != literature_hash(creator.get("output"))
            or not different_models(creator, critic)
            or not proposal_review_passes(creator.get("output"), critic.get("output"))
            or scene_context(db, run.project_id, run.scene_id, run.source.get("branch_id")) != run.source):
        raise HTTPException(409, "Проверка устарела или независимость модели не подтверждена")


def outline_context(db, project_id):
    p = project(db, project_id, True)
    books = db.scalars(select(Book).where(Book.project_id == p.id).order_by(Book.order, Book.id))
    plans = db.scalars(
        select(PlanningDocument)
        .where(PlanningDocument.project_id == p.id, PlanningDocument.approved_at.is_not(None))
        .order_by(PlanningDocument.id)
    )
    facts = db.scalars(
        select(Fact).where(Fact.project_id == p.id, Fact.status == "accepted").order_by(Fact.id)
    )
    canon = planning_facts(db, project_id, facts) if not p.restored_unverified else []
    return jsonable_encoder(
        {
            "scope": "series",
            "project_id": p.id,
            "title": p.title,
            "description": p.description,
            "wizard_config": p.wizard_config,
            "editorial_epoch": p.editorial_epoch,
            "scene_revision_id": None,
            "books": [{"id": b.id, "title": b.title, "description": b.description} for b in books],
            "canon": canon,
            **({"temporal_context_note": "Указанное story_time — только подтверждённый момент наблюдения, а не бессрочное состояние; time_unknown означает, что момент не установлен. Хронологию нельзя выводить из порядка текста; неизвестные связи требуют уточнения."} if any("story_time" in f or "time_unknown" in f for f in canon) else {}),
            "approved_documents": [document_json(d) for d in plans],
        }
    )


def literature_hash(value):
    from .literature import manifest_hash
    return manifest_hash(value)


def proposal_content(run, record):
    output = record["output"]
    if isinstance(output, dict):
        plan = SeriesOutline.model_validate(output)
        sections = [plan.logline, plan.promise, plan.conflict, plan.synopsis]
        for n, b in enumerate(plan.books, 1):
            sections.extend(
                [
                    f"Книга {n}. {b.title}",
                    b.dramatic_question,
                    b.character_arc,
                    *[f"• {c}" for c in b.chapters],
                ]
            )
        if plan.open_questions:
            sections.extend(["Открытые вопросы", *plan.open_questions])
        title, body = plan.title, "\n\n".join(sections)
    else:
        title = run.source.get("scene_title", "Редакционная записка")
        body = output
    if not body.strip():
        raise ValueError("empty_plan")
    return title, body


def save_proposal(db, run, record):
    title, body = proposal_content(run, record)
    kind = {"concept": "concept", "summarize": "summary"}.get(run.kind, "plan")
    doc = PlanningDocument(
        id=uid(),
        project_id=run.project_id,
        kind=kind,
        title=title[:300],
        content=body,
        sha256=digest(body),
        origin="ai",
        review_evidence={"run_id": run.id, "document_sha256": digest(body)},
    )
    db.add(doc)
    db.flush()
    return doc.id
