"""Readiness on the main branch and explicit publication preparation.

Recheck scenes after acceptance if the canon or retrieved context changed.
The book audit also covers earlier releases, so both coverage IDs can coincide.
No external plagiarism search or legal/editorial approval is inferred.
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import book_audits, jobs, literature, lqe_quality, providers, releases, settings
from .branches import Branch
from . import lqe_specialists as specialists
from .db import get_db

router = APIRouter(tags=["Литературное качество"])


class SceneReadiness(BaseModel):
    scene_id: str
    title: str
    revision_id: str | None
    run_id: str | None = None
    total: float | None = None
    review_sha256: str | None = None
    blockers: list[str] = Field(default_factory=list)


class Readiness(BaseModel):
    status: Literal["READY", "BLOCKED"]
    blockers: list[str]
    scenes: list[SceneReadiness]
    limitations: list[str]
    book_audit_id: str | None
    series_audit_id: str | None
    chapters: dict[str, dict[str, str]]
    policy: dict
    audit_sha256: str | None = None
    external_review_id: str | None = None
    originality_review: dict[str,str] | None = None
    fingerprint: str | None = None


def _route_current(db, frozen, selected):
    if not selected:
        return False
    connection, model, family = providers.get_binding(db, selected)
    return (
        frozen.get("connection_id") == connection.id
        and frozen.get("model") == model.model
        and frozen.get("provider") == connection.provider
        and frozen.get("family") == family
        and frozen.get("credential_generation") == connection.generation
        and (not frozen.get("resolved_model") or
             frozen["resolved_model"] == getattr(model, "probes", {}).get("resolved/" + family))
    )


def _step_current(db, step, route, selected):
    index = step.get("fallback_index")
    if index is not None and (type(index) is not int or index < 0):
        return False
    actual = route if index is None else route["fallbacks"][index]
    return (
        _route_current(db, route, selected)
        and (index is None or _route_current(db, actual, selected["fallbacks"][index]))
        and step.get("provider") == actual["provider"]
        and step.get("model") == actual["model"]
    )


def _quality(db, result, source, config, profile):
    # Never cherry-pick an older green result over a later failure.
    runs = db.scalars(
        select(jobs.Run)
        .where(
            jobs.Run.project_id == source["project_id"],
            jobs.Run.scene_id == result.scene_id,
            jobs.Run.kind.in_(("write", "quality")),
            jobs.Run.source["branch_id"].as_string().is_(None),
        )
        .order_by(jobs.Run.created_at.desc(), jobs.Run.id.desc())
        .limit(2)
    ).all()
    if not runs:
        result.blockers.append("Нет литературной проверки сцены")
        return
    run = runs[0]
    if len(runs) == 2 and run.created_at == runs[1].created_at:
        result.blockers.append(
            "Нельзя определить последнюю проверку. Запустите её повторно"
        )
        return
    result.run_id = run.id
    if (
        run.source != source
        or run.routing.get("configuration") != config
        or run.routing.get("version") != profile.get("version")
        or run.routing.get("preset") != profile.get("preset")
    ):
        result.blockers.append(
            "Изменились текст, контекст или настройки. Повторите литературную проверку"
        )
        return
    if run.status not in ("succeeded", "paused_review"):
        result.blockers.append("Последняя литературная проверка не завершена")
        return
    step = next((s for s in reversed(run.steps) if s.get("role") == "quality"), {})
    if (
        step.get("status") != "succeeded"
        or step.get("target_revision_id") != result.revision_id
        or step.get("source_manifest_hash") != literature.manifest_hash(source)
    ):
        result.blockers.append("Нет результата для текущей версии сцены")
        return
    bindings = profile["bindings"]
    contract = specialists.contract(bindings, jobs.strict_schema)
    normalized = jobs.normalized_terminal_quality(run.routing, bindings, step)
    if not normalized and run.routing.get("specialists") != contract:
        result.blockers.append("Изменились назначения или инструкции специалистов")
        return
    if contract and not normalized:
        from . import branch_observations
        prior = specialists.previous(run)
        if (
            step.get("reviewer_role") != specialists.terminal(bindings)
            or [s["role"] for s in prior] != specialists.passes(bindings)
            or step.get("specialist_hashes") != [literature.manifest_hash(s) for s in prior]
            or any(not _step_current(db, s, run.routing["bindings"][s["role"]], bindings.get(s["role"])) for s in prior)
            or (step["reviewer_output"] if branch_observations.valid(run.routing) else specialists.combine(source["text"], step["reviewer_output"], prior, config["policies"]["values"])) != step["output"]
        ):
            result.blockers.append("Не подтверждены заключения специалистов или их модели")
            return
    selected = bindings.get(specialists.terminal(bindings))
    route = run.routing["bindings"]["quality"]
    if not _step_current(db, step, route, selected):
        result.blockers.append("Изменилась модель проверки или её подключение")
        return
    from . import lqe_independent
    if not lqe_independent.independent_source_author(source, step):
        result.blockers.append(
            "Не подтверждена независимость литературного критика от модели автора"
        )
    report = lqe_quality.assess(
        source["text"], step["output"], config["policies"]["values"]
    )
    if step.get("quality") != report:
        result.blockers.append("Сохранённые оценки не совпадают с повторным расчётом")
        return
    from types import SimpleNamespace
    verifier_index = next((i for i in range(len(run.steps) - 1, -1, -1)
                           if run.steps[i].get("role") == "quality_verifier"), None)
    if verifier_index is None:
        result.blockers.append("Нет независимой перепроверки литературной оценки")
        return
    verifier = run.steps[verifier_index]
    role = run.routing.get("quality_verifier_role")
    verifier_route = run.routing.get("bindings", {}).get("quality_verifier")
    try:
        scoped = SimpleNamespace(steps=run.steps[:verifier_index + 1], source=run.source, routing=run.routing)
        original, _, independent = lqe_independent.assess(scoped, verifier)
        valid = (original == step and verifier.get("status") == "succeeded"
                 and verifier.get("target_revision_id") == result.revision_id
                 and verifier.get("source_manifest_hash") == literature.manifest_hash(source)
                 and verifier.get("verified_quality_hash") == literature.manifest_hash(step)
                 and verifier.get("verification_quality") == independent
                 and verifier_route and role and _step_current(db, verifier, verifier_route, bindings.get(role)))
    except (ValueError, KeyError, TypeError, AttributeError, HTTPException, IndexError):
        valid = False
    if not valid:
        result.blockers.append("Независимая литературная проверка не подтверждена или устарела")
        return
    if independent.get("blockers"):
        result.blockers.append("Независимая проверка выявила замечания")
    result.total = report["total"]
    result.review_sha256 = literature.manifest_hash({"primary": step, "independent": verifier})
    if report["blockers"]:
        result.blockers.append(
            "Не пройдены критерии качества (" + ", ".join(report["blockers"]) + ")"
        )
    for key, label in [
        ("spelling", "Орфография"),
        ("punctuation", "Пунктуация"),
        ("contradictions", "Сюжетные противоречия"),
    ]:
        if step["output"].get(key) != "CLEAR":
            result.blockers.append(label + " — нет подтверждения отсутствия ошибок")
    if run.status != "succeeded":
        result.blockers.append("Последнее задание требует проверки автора")


def _audit(db, project_id, book_id, profile, blockers):
    audit = db.scalar(
        select(book_audits.BookAudit)
        .where(
            book_audits.BookAudit.project_id == project_id,
            book_audits.BookAudit.book_id == book_id,
        )
        .order_by(
            book_audits.BookAudit.created_at.desc(), book_audits.BookAudit.id.desc()
        )
        .limit(1)
    )
    if not audit or audit.status != "PASS":
        blockers.append(
            "Нужен успешный аудит всей книги и её связи с предыдущими книгами"
        )
        return None
    if not book_audits.verified_book_audit(db, audit):
        blockers.append("Нужны две актуальные независимые проверки книги разными моделями")
        return None
    report = audit.report or {}
    current = book_audits.build_book_manifest(db, project_id, book_id)
    if (
        current != audit.manifest
        or literature.manifest_hash(current) != audit.manifest_sha256
        or report.get("manifest_sha256") != audit.manifest_sha256
    ):
        blockers.append(
            "Снимок книги или предыдущие выпуски изменились. Повторите аудит"
        )
        return None
    if (
        not _route_current(db, audit.binding, profile["bindings"].get("series_auditor"))
        or audit.binding.get("routing_version") != profile.get("version")
        or audit.binding.get("preset") != profile.get("preset")
    ):
        blockers.append("Изменились настройки аудитора серии")
        return None
    if (
        report.get("problems") != []
        or any(f["severity"] not in ("minor", "info") for f in report["findings"])
        or any(
            report[key]["status"] != "PASS" or not report[key]["reason"].strip()
            for key in ("chapter_coverage", "series_coverage")
        )
    ):
        blockers.append("Нет полного положительного заключения по главам и серии")
        return None
    if any(p.get("historical_source_id") for p in current["previous_releases"]):
        blockers.append(
            "Предыдущая книга доступна только как непроверенный исторический источник"
        )
        return None
    from .release_anchors import require_coverage
    try:
        require_coverage(current, report)
    except ValueError as exc:
        blockers.append(str(exc))
    return audit.id


@router.get("/projects/{project_id}/books/{book_id}/lqe/publication")
def publication(
    project_id: str, book_id: str, db: Annotated[Session, Depends(get_db)]
) -> Readiness:
    project = literature.project(db, project_id, True)
    literature.book(db, project_id, book_id)
    profile = providers.effective(db, project_id, book_id)
    config = settings.snapshot(db)
    blockers = []
    if config["policies"]["values"].get("lqe_mode") == "draft":
        blockers.append("Черновой режим не подтверждает готовность к публикации")
    scenes = []
    if project.restored_unverified:
        blockers.append("Канон восстановленного проекта требует повторной проверки")
    main = db.scalar(
        select(Branch).where(Branch.project_id == project_id, Branch.is_main.is_(True))
    )
    errors = (
        HTTPException,
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        AttributeError,
    )
    for scene in db.scalars(
        select(literature.Scene)
        .where(
            literature.Scene.project_id == project_id,
            literature.Scene.book_id == book_id,
        )
        .order_by(literature.Scene.order, literature.Scene.id)
    ):
        result = SceneReadiness(
            scene_id=scene.id, title=scene.title, revision_id=scene.revision_id
        )
        scenes.append(result)
        if (
            not scene.accepted_revision_id
            or scene.revision_id != scene.accepted_revision_id
        ):
            result.blockers.append("Текущая версия сцены не принята")
        elif main:
            try:
                from .lqe_edits import unsafe_legacy_revision
                revision = db.get(literature.Revision, scene.revision_id)
                if (revision and revision.source in {"ai", "reviewed_edit"}
                    and unsafe_legacy_revision(db, project_id, scene.id, scene.revision_id)):
                    result.blockers.append("Старые образцы раскрывали сторону сравнения; нужна новая независимая проверка")
                else:
                    _quality(
                        db,
                        result,
                        jobs.scene_context(db, project_id, scene.id),
                        config,
                        profile,
                    )
            except errors:
                result.blockers.append(
                    "Не удалось подтвердить настройки или полноту литературной проверки"
                )
    if not scenes:
        blockers.append("В книге нет сцен")
    if any(s.blockers for s in scenes):
        blockers.append("Не все сцены приняты и проверены")
    from .lqe_chapters import publication_blockers
    chapters = {}
    blockers.extend(publication_blockers(db, project_id, book_id, chapters))
    audit_id = None
    if not main or not main.canon_head_id:
        blockers.append("Нет принятого снимка канона основной ветки")
    else:
        try:
            audit_id = _audit(db, project_id, book_id, profile, blockers)
        except HTTPException as exc:
            blockers.append(str(exc.detail))
        except errors:
            blockers.append("Не удалось подтвердить полноту аудита книги и серии")
    from . import lqe_external
    from . import lqe_textru
    originality,problem=lqe_textru.gate(db,project_id,book_id)
    if problem:
        blockers.append(problem)
    external_id = None
    if lqe_external.required():
        state = lqe_external.inspect(db, project_id, book_id)
        review = state["latest"] or {}
        if not state["current"] or review.get("status") != "COMPLETE" or review.get("classification") != "human":
            blockers.append("Обязательная проверка GPTZero требует ручного рассмотрения. Не изменяйте текст ради показателя.")
        else:
            external_id = review["id"]
    result = Readiness(
        external_review_id=external_id,
        originality_review=originality,
        status="BLOCKED" if blockers else "READY",
        blockers=blockers,
        scenes=scenes,
        book_audit_id=audit_id,
        series_audit_id=audit_id,
        chapters=chapters,
        policy=config["policies"]["values"],
        limitations=[
            "Оценка относится к основной ветке. После изменения канона может потребоваться новая проверка сцен.",
            "Для каждой созданной главы нужна актуальная оценка целого текста и переходов. Аудит книги охватывает предыдущие выпуски серии.",
            "Поиск совпадений ограничен доступными источниками. Нужны авторская и правовая проверка, а также сверка с правилами площадки.",
        ],
    )
    if result.status == "READY" and audit_id:
        audit = db.get(book_audits.BookAudit, audit_id)
        result.audit_sha256 = literature.manifest_hash(
            {"manifest": audit.manifest_sha256, "report": audit.report,
             "verification_binding": audit.verification_binding, "verification_report": audit.verification_report}
        )
        result.fingerprint = literature.manifest_hash(result.model_dump(mode="json"))
    return result


class Prepare(BaseModel):
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


@router.post("/projects/{project_id}/books/{book_id}/lqe/publication/prepare", status_code=201)
def prepare(
    project_id: str, book_id: str, body: Prepare, db: Annotated[Session, Depends(get_db)]
) -> dict:
    literature.project(db, project_id, True, lock=True)
    result = publication(project_id, book_id, db)
    if result.status != "READY" or not result.book_audit_id:
        raise HTTPException(409, "Подготовка заблокирована. " + " ".join(result.blockers))
    if body.fingerprint != result.fingerprint:
        raise HTTPException(409, "Проверки изменились. Обновите сводку книги.")
    release = releases.stage_release(
        project_id, book_id, releases.ReleaseRequest(audit_id=result.book_audit_id), db
    )
    proof = {
        "release_id": release.id,
        "release_sha256": release.manifest_sha256,
        "project_id": project_id,
        "book_id": book_id,
        "readiness": result.model_dump(mode="json"),
    }
    db.add(releases.PublicationEvidence(
        release_id=release.id, evidence=proof, sha256=literature.manifest_hash(proof)
    ))
    db.commit()
    return proof
