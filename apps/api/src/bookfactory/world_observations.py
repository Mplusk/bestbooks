"""Explicit author registration from a completed review. Never accept a scene here."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import assertion_anchors as anchors
from . import branches, jobs
from . import literature as lit
from . import semantic as world
from .db import get_db
from .formal_rules import evaluate_rules
from .revalidation import enqueue_snapshot_change
from .story_time import Tick, Timing

router = APIRouter(tags=["Мир"])
PATH = "/projects/{project_id}/scenes/{scene_id}/reviews/{run_id}/world-observations"
Database = Annotated[Session, Depends(get_db)]
STATE = {
    "status",
    "health",
    "location",
    "owner",
    "holder",
    "lost",
    "opened",
    "resolved",
    "ability",
}
LOCAL = {"scene_occurrence": "character", "decorative_detail": "place"}
Mode = Literal["event", "anchor"]


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fact_id: str
    entity_id: str
    quote: str = Field(min_length=1)
    at: Tick
    reason: str = Field(min_length=1, max_length=1000)
    mode: Mode

    @field_validator("at", mode="before")
    @classmethod
    def exact_tick(cls, v):
        if type(v) not in (int, str):
            raise ValueError("Нужен целочисленный момент времени")
        return v


class Batch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision_id: str
    snapshot: str = Field(min_length=64, max_length=64)
    rows: list[Choice] = Field(min_length=1, max_length=100)


class EntityChoice(BaseModel):
    id: str
    name: str
    kind: str


class Candidate(BaseModel):
    fact_id: str
    subject: str
    predicate: str
    value: str
    quote: str
    mode: Mode | None
    entities: list[EntityChoice]
    blocked: str | None


class Preview(BaseModel):
    revision_id: str
    snapshot: str
    at: str | None
    calendar_id: str
    layer: str
    rows: list[Candidate]


class Registered(BaseModel):
    registered: int
    events: int
    anchors: int


def conflict(message):
    raise HTTPException(409, message)


def checked_steps(db, p, s, run, source, revision, branch):
    digest = lit.manifest_hash(source)
    selected = {}
    for role in (
        "extractor",
        "continuity_reviewer",
        "style_reviewer",
        "final_validate",
    ):
        rows = [
            step
            for step in run.steps
            if step.get("role") == role
            and (
                role == "final_validate"
                or step.get("status") in ("succeeded", "reused")
            )
        ]
        if len(rows) != 1:
            conflict(
                "Нужна завершённая проверка с извлечением, двумя отзывами и итоговым отчётом"
            )
        step = selected[role] = rows[0]
        if role == "final_validate":
            output = step.get("output", {})
            check = (
                db.get(lit.Validation, output.get("id")) if output.get("id") else None
            )
            if (
                not check
                or check.project_id != p
                or check.scene_id != s
                or check.revision_id != revision.id
                or check.status not in ("PASS", "FAIL", "INCONCLUSIVE")
                or step.get("status") != check.status
                or output.get("coverage") != check.coverage
                or output.get("issues") != check.issues
                or check.coverage.get("kind") != "final_validation"
                or check.coverage.get("branch_id")
                or check.coverage.get("source_manifest_hash") != digest
                or check.coverage.get("base_canon_head_id") != branch.canon_head_id
            ):
                conflict("Итоговый отчёт устарел или относится к другому снимку канона")
        elif role == "extractor" and step["status"] == "reused":
            if not jobs.valid_reused_extraction(db, run, step):
                conflict("Не подтверждено повторное использование извлечения")
        elif (
            step["status"] != "succeeded"
            or step.get("target_revision_id") != revision.id
            or step.get("source_manifest_hash") != digest
        ):
            conflict("Один из отзывов относится к другому тексту или состоянию мира")
        if role in ("continuity_reviewer", "style_reviewer"):
            review = (
                db.get(lit.Validation, step["validation_id"])
                if step.get("validation_id")
                else None
            )
            if (
                not review
                or review.project_id != p
                or review.scene_id != s
                or review.revision_id != revision.id
                or review.coverage.get("role") != role
                or review.coverage.get("branch_id")
                or not step.get("provider")
                or not step.get("model")
            ):
                conflict("Не подтверждена связь независимого отзыва с этой версией")
    coverage = selected["continuity_reviewer"]["output"].get("extraction_coverage", {})
    if coverage.get("status") != "PASS" or not coverage.get("reason", "").strip():
        conflict(
            "Рецензент не подтвердил полноту извлечения. Проверьте замечания и повторите проверку"
        )
    return selected


def candidates(db, p, s, rid):
    project = lit.project(db, p, True, lock=True)
    obj = lit.scene(db, p, s)
    run = db.get(jobs.Run, rid)
    if not run or run.project_id != p or run.scene_id != s:
        raise HTTPException(404, "Проверка не найдена")
    if (
        project.restored_unverified
        or run.kind != "review"
        or run.source.get("branch_id")
        or run.status not in ("succeeded", "paused_review")
    ):
        conflict("Нужна завершённая проверка основной ветки исходного проекта")
    source = jobs.scene_context(db, p, s)
    revision = db.get(lit.Revision, obj.revision_id)
    branch = branches.main_branch(db, p)
    head = db.get(branches.BranchHead, (branch.id, s))
    if (
        not revision
        or revision.scene_id != s
        or revision.sha256 != lit.digest(revision.text)
        or not head
        or head.draft_revision_id != revision.id
        or source != run.source
    ):
        conflict("Изменились текст или мир. Повторите проверку сцены")
    if obj.accepted_revision_id == revision.id or db.scalar(
        select(branches.BranchHead.scene_id).where(
            branches.BranchHead.scene_id == s,
            branches.BranchHead.accepted_revision_id == revision.id,
        )
    ):
        conflict("Время принятой версии неизменно")
    if source.get("extraction_decisions"):
        conflict("Активные решения по извлечению несовместимы с временными привязками")
    frame = source["world"].get("frame")
    if not frame:
        conflict("Сначала задайте время и слой сцены")
    steps = checked_steps(db, p, s, run, source, revision, branch)
    extractor = steps["extractor"]
    evidence = extractor.get("extraction", {})
    ids = evidence.get("ids", [])
    raw = extractor.get("output", {}).get("facts", [])
    if evidence.get("rejected") or len(ids) != len(raw) or len(set(ids)) != len(ids):
        conflict("Извлечение содержит неподтверждённые или повторные записи")
    entities = db.scalars(
        select(world.Entity).where(world.Entity.project_id == p)
    ).all()
    names = world.entity_index(entities)
    properties = {
        (entity_id, "holder" if predicate == "lost" else predicate)
        for entity_id, predicate in db.execute(
            select(world.WorldEvent.entity_id, world.WorldEvent.predicate).where(
                world.WorldEvent.project_id == p, world.WorldEvent.layer == frame["layer"]
            )
        )
    }
    existing = set(
        db.scalars(
            select(anchors.AssertionTimeAnchor.fingerprint).where(
                anchors.AssertionTimeAnchor.project_id == p,
                anchors.AssertionTimeAnchor.revision_id == revision.id,
            )
        )
    )
    rows = []
    fingerprints = {}
    for fid, item in zip(ids, raw, strict=True):
        fact = db.get(lit.Fact, fid)
        if (
            not fact
            or fact.project_id != p
            or fact.source_revision_id != revision.id
            or any(
                item.get(k) != getattr(fact, k)
                for k in (
                    "subject",
                    "predicate",
                    "value",
                    "quote",
                    "modality",
                    "holder",
                    "basis_event_id",
                )
            )
        ):
            conflict("Извлечение не совпадает с сохранённым фактом")
        pred = fact.predicate.strip().casefold()
        matches = sorted(
            names.get(world.entity_name_key(fact.subject), {}).values(),
            key=lambda e: e.id,
        )
        blocked = None
        if (
            fact.modality != "narrated_observation"
            or fact.holder
            or fact.basis_event_id
        ):
            blocked = (
                "Допустимо только прямое наблюдение без носителя знания или вывода"
            )
        elif fact.status != "proposal":
            blocked = "Это утверждение уже рассмотрено"
        elif pred not in STATE and pred not in LOCAL:
            blocked = "Для этого типа утверждения нужна отдельная проверка"
        elif len(matches) != 1 or matches[0].kind == "rule":
            blocked = "Уточните имя или псевдоним сущности мира и повторите проверку"
        elif pred in LOCAL and matches[0].kind != LOCAL[pred]:
            blocked = "Тип сущности не подходит этому наблюдению"
        elif not fact.quote or revision.text.find(fact.quote) != revision.text.rfind(
            fact.quote
        ):
            blocked = "Нужна однозначная цитата"
        else:
            fingerprint = anchors.assertion_fingerprint(fact, revision)
            fingerprints[fid] = fingerprint
            if fingerprint in existing:
                blocked = "Время уже зарегистрировано"
            elif pred == "scene_occurrence":
                for role in ("continuity_reviewer", "style_reviewer"):
                    found = [
                        a
                        for a in steps[role]["output"].get("occurrence_assessments", [])
                        if a.get("quote") == fact.quote
                        and a.get("subject") == fact.subject
                    ]
                    if (
                        fact.value != fact.quote
                        or len(found) != 1
                        or found[0].get("status") != "PASS"
                        or not all(
                            found[0].get(k, "").strip()
                            for k in ("actor_reason", "scope_reason")
                        )
                    ):
                        blocked = "Оба рецензента должны подтвердить разовое действие и его участника"
            elif pred == "decorative_detail":
                found = [
                    a
                    for a in steps["continuity_reviewer"]["output"].get(
                        "creative_details", []
                    )
                    if a.get("quote") == fact.quote
                ]
                if (
                    len(found) != 1
                    or found[0].get("status") != "PASS"
                    or not found[0].get("reason", "").strip()
                ):
                    blocked = "Рецензент не подтвердил декоративную деталь"
            for issue in steps["final_validate"]["output"].get("issues", []):
                q = issue.get("quote") or ""
                if issue.get("severity") in ("major", "blocker") and (
                    issue.get("fact_id") == fid
                    or not q
                    or q in fact.quote
                    or fact.quote in q
                ):
                    blocked = (
                        "Сначала разберите существенное замечание к этому фрагменту"
                    )
        mode = None
        if not blocked:
            key = matches[0].id, "holder" if pred == "lost" else pred
            mode = "anchor" if pred in LOCAL or key in properties else "event"
        rows.append(
            Candidate(
                fact_id=fid,
                subject=fact.subject,
                predicate=pred,
                value=fact.value,
                quote=fact.quote or "",
                mode=mode,
                entities=[
                    EntityChoice(id=e.id, name=e.name, kind=e.kind) for e in matches
                ],
                blocked=blocked,
            )
        )
    snapshot = lit.manifest_hash(
        {
            "project": p,
            "scene": s,
            "run": rid,
            "branch": branch.id,
            "canon": branch.canon_head_id,
            "steps": steps,
            "fingerprints": fingerprints,
            "world": source["world"]["source_hash"],
            "rows": [r.model_dump() for r in rows],
        }
    )
    return (
        Preview(
            revision_id=revision.id,
            snapshot=snapshot,
            at=str(frame["at"]) if frame.get("at") is not None else None,
            calendar_id=frame.get("calendar_id") or "story",
            layer=frame["layer"],
            rows=rows,
        ),
        fingerprints,
        entities,
        frame,
    )


@router.get(PATH)
def preview(project_id: str, scene_id: str, run_id: str, db: Database) -> Preview:
    return candidates(db, project_id, scene_id, run_id)[0]


def add_observation(db, p, preview, row, choice, entities, events, frame, proof):

    pred = row.predicate
    if not row.value.strip() or len(row.value) > 2000:
        conflict("Слишком длинное или пустое значение события")
    related = {"holder", "lost"} if pred in ("holder", "lost") else {pred}
    relevant = [
        e
        for e in events
        if e.entity_id == choice.entity_id
        and e.layer == preview.layer
        and e.predicate in related
    ]
    if any(e.at is None or e.at >= choice.at or e.timing for e in relevant):
        conflict(
            "Уже есть событие в этот или более поздний момент либо сложная датировка. Проверьте хронологию отдельно"
        )
    if relevant:
        conflict(
            "Уже есть состояние этого свойства. Для неизменного состояния выберите только время, переход зарегистрируйте отдельно"
        )
    aliases = world.entity_index(entities)
    for declaration in db.scalars(
        select(lit.Fact).where(
            lit.Fact.project_id == p,
            lit.Fact.source_type == "author_declaration",
            lit.Fact.status == "accepted",
        )
    ):
        if (
            choice.entity_id
            in aliases.get(world.entity_name_key(declaration.subject), {})
            and declaration.predicate.strip().casefold() in related
        ):
            conflict(
                "Есть авторское утверждение этого свойства. Проверьте его отдельно"
            )
    problems, missing = evaluate_rules(
        entities,
        events,
        row.entities[0].name,
        pred,
        row.value,
        choice.at,
        preview.layer,
    )
    if (
        problems
        or missing
        or (any(e.kind == "rule" for e in entities) and preview.calendar_id != "story")
    ):
        conflict("Не удалось подтвердить соблюдение правил мира")
    timing = (
        None
        if preview.calendar_id == "story"
        else Timing(
            calendar_id=preview.calendar_id,
            time_kind="exact",
            start_min=choice.at,
            start_max=choice.at,
        )
    )
    source = proof + "\nЦитата из исходной версии\n" + choice.quote
    if len(source) > 8000:
        conflict("Цитата и основание слишком длинные для события")
    return world.stage_event(
        p,
        world.WorldBody(
            entity_id=choice.entity_id,
            predicate=pred,
            value=row.value,
            at=choice.at,
            reading_order=frame.get("reading_order"),
            layer=preview.layer,
            source=source,
            timing=timing,
        ),
        db,
    )


@router.post(PATH, status_code=201)
def register(
    project_id: str, scene_id: str, run_id: str, body: Batch, db: Database
) -> Registered:
    view, fingerprints, entities, frame = candidates(db, project_id, scene_id, run_id)
    if body.expected_revision_id != view.revision_id or body.snapshot != view.snapshot:
        conflict("Версия сцены, мир или проверка изменились. Обновите список")
    options = {row.fact_id: row for row in view.rows}
    existing = db.scalars(
        select(world.WorldEvent).where(world.WorldEvent.project_id == project_id)
    ).all()
    created = []
    selected = set()
    for choice in sorted(body.rows, key=lambda item: item.at):
        row = options.get(choice.fact_id)
        if (
            not row
            or row.blocked
            or row.quote != choice.quote
            or not choice.reason.strip()
            or len(row.entities) != 1
            or choice.entity_id != row.entities[0].id
            or (choice.mode == "event" and row.mode != "event")
        ):
            conflict(
                "Проверьте выбранное утверждение, сущность, цитату, режим и основание"
            )
        fingerprint = fingerprints[row.fact_id]
        if fingerprint in selected:
            conflict("Повтор одного утверждения")
        selected.add(fingerprint)
        proof = (
            choice.reason.strip()
            + "\nИсходная проверка "
            + run_id
            + " · снимок "
            + view.snapshot
            + "\nВерсия "
            + view.revision_id
            + " · факт "
            + row.fact_id
            + " · сущность "
            + choice.entity_id
        )
        anchors.stage_anchor(
            project_id,
            scene_id,
            anchors.AnchorInput(
                expected_revision_id=view.revision_id,
                fact_id=row.fact_id,
                at=choice.at,
                calendar_id=view.calendar_id,
                layer=view.layer,
                justification=proof,
                expected_evidence_fingerprint=fingerprint,
            ),
            db,
        )
        if choice.mode == "event":
            if any(
                e.entity_id == choice.entity_id
                and e.at == choice.at
                and (
                    e.predicate == row.predicate
                    or {e.predicate, row.predicate} == {"holder", "lost"}
                )
                for e in created
            ):
                conflict(
                    "Два состояния одного свойства в один момент. Уточните время или выберите только привязку"
                )
            created.append(
                add_observation(
                    db, project_id, view, row, choice, entities, existing, frame, proof
                )
            )
    enqueue_snapshot_change(
        db, project_id, "observations:" + view.snapshot, "world_observations"
    )
    db.commit()
    return Registered(
        registered=len(selected), events=len(created), anchors=len(selected)
    )
