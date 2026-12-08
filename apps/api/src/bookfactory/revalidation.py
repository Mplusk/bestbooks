"""Durable, explicit revalidation of scenes affected by reviewed canon changes."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import CheckConstraint, ForeignKey, Integer, String, Text, UniqueConstraint, select
from sqlalchemy.orm import Mapped, Session, mapped_column
from .db import Base, get_db
from .literature import Scene, project, uid
from .providers import now

router = APIRouter(tags=["revalidation"])
MAX_REUSE_CANDIDATES = 20


class Revalidation(Base):
    __tablename__ = "canon_revalidations"
    __table_args__ = (
        UniqueConstraint("change_id", "scene_id"),
        UniqueConstraint("trigger_id", "scene_id", name="uq_revalidation_trigger_scene"),
        CheckConstraint(
            "(change_id IS NOT NULL AND trigger_id IS NULL AND trigger_kind IS NULL) OR "
            "(change_id IS NULL AND trigger_id IS NOT NULL AND trigger_kind IS NOT NULL)",
            name="ck_revalidation_origin",
        ),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    change_id: Mapped[str | None] = mapped_column(ForeignKey("canon_change_requests.id"), index=True)
    trigger_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    trigger_kind: Mapped[str | None] = mapped_column(String(40), nullable=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey("literature_scenes.id"), index=True)
    revision_id: Mapped[str] = mapped_column(ForeignKey("literature_revisions.id"))
    status: Mapped[str] = mapped_column(String(32), default="pending")
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    run_id: Mapped[str | None] = mapped_column(ForeignKey("editorial_runs.id"), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[int] = mapped_column(Integer, default=now)


def enqueue_change(db, change):
    # One task per affected current scene, regardless of how many old reports exist.
    scenes = {row["scene_id"]: row for row in change.impact.get("revalidate", [])}
    for scene_id in scenes:
        scene = db.get(Scene, scene_id)
        if scene and scene.project_id == change.project_id and scene.revision_id:
            db.add(
                Revalidation(
                    project_id=change.project_id,
                    change_id=change.id,
                    scene_id=scene.id,
                    revision_id=scene.revision_id,
                    status="pending",
                    attempts=0,
                )
            )


def _routing_is_current(db, project_id, scene, run, source, *, allow_protected_review=False):
    """Check the frozen review's current configuration without sending requests."""
    import os
    from . import jobs, literature, providers, settings
    from .capabilities import manual, smallest_limit
    from .voice_signals import accepted_reference, build_review_voice_context
    try:
        # Check before any query, which could autoflush unsaved edits; a later
        # populate_existing must never overwrite or persist them implicitly.
        if any(isinstance(item, (providers.Connection, providers.Catalog))
               for collection in (db.dirty, db.new, db.deleted) for item in collection):
            return False
        # The caller already owns Project. Never wait here for the global
        # configuration lock: writers take that lock before Project.
        if db.get_bind().dialect.name == 'postgresql':
            from sqlalchemy import text
            if not db.scalar(text('SELECT pg_try_advisory_xact_lock(:key)'), {'key': 18695673560544068}):
                return False
        routing = run.routing
        if (run.kind != 'review' or run.instructions or not isinstance(routing, dict)
            or routing.get('run_override')
            or routing.get('software_version') != os.environ.get('APP_VERSION', 'development')
            or routing.get('configuration') != settings.snapshot(db)):
            return False
        if routing.get('scene_pipeline'):
            from .scene_resume import _v2_review_route
            if not allow_protected_review or not _v2_review_route(routing):
                return False
        elif routing.get('sequence') != jobs.PIPELINES['review']:
            return False
        profile = providers.effective(db, project_id, scene.book_id)
        if any(routing.get(k) != profile.get(k) for k in ('version', 'preset', 'sources')):
            return False
        current_bindings, saved_bindings = profile.get('bindings'), routing.get('bindings')
        if not isinstance(current_bindings, dict) or not isinstance(saved_bindings, dict):
            return False
        if set(current_bindings) != set(saved_bindings):
            return False
        # Share the ordering used by automatic acceptance: Connection first,
        # then Catalog, both refreshed under nonblocking locks. Without that
        # integration the optimization must remain unavailable.
        lock_catalogs = getattr(providers, 'lock_model_catalogs', None)
        if not callable(lock_catalogs): return False
        review_targets = [current_bindings.get(role) for role in jobs.PIPELINES['review']]
        lock_catalogs(db, review_targets)
        for role, configured in current_bindings.items():
            saved = saved_bindings.get(role)
            if not isinstance(configured, dict) or not isinstance(saved, dict): return False
            choices = [configured, *configured.get('fallbacks', [])]
            frozen = [saved, *saved.get('fallbacks', [])]
            if len(choices) != len(frozen): return False
            for want, have in zip(choices, frozen):
                if not isinstance(want, dict) or not isinstance(have, dict): return False
                for key, value in want.items():
                    if key == 'fallbacks' or (key == 'family' and value is None): continue
                    if have.get(key) != value: return False
                if role not in jobs.PIPELINES['review']:
                    continue
                # The shared helper locks and refreshes these rows on PG. On
                # SQLite it deliberately does nothing, so refresh cached rows.
                if db.get_bind().dialect.name != 'postgresql':
                    with db.no_autoflush:
                        connection_row = db.scalar(select(providers.Connection).where(
                            providers.Connection.id == want.get('connection_id')).execution_options(populate_existing=True))
                        catalog = db.scalar(select(providers.Catalog).where(
                            providers.Catalog.connection_id == want.get('connection_id'),
                            providers.Catalog.model == want.get('model')).execution_options(populate_existing=True))
                    if connection_row is None or catalog is None: return False
                connection, model, family = providers.get_binding(db, want)
                capability = manual(db, connection.id, model.model, family)
                flags = capability.flags if capability else {}
                expected = {'provider': connection.provider, 'family': family,
                    'credential_generation': connection.generation,
                    'input_limit': flags.get('input_limit', model.input_limit),
                    'shared_window': flags.get('shared_window'),
                    'capability_revision': capability.id if capability else None,
                    'catalog_output_limit': smallest_limit(flags.get('output_limit'), model.output_limit),
                    'resolved_model': (model.probes or {}).get('resolved/' + family)}
                if any(have.get(k) != v for k, v in expected.items()): return False
                providers.require_operation(connection, model, family, role)
        voice = accepted_reference(db, project_id, scene.id, None, source)
        if routing.get('voice_reference') != voice: return False
        if voice and routing.get('voice_reference_sha256') != literature.manifest_hash(voice): return False
        review_voice = build_review_voice_context(db, project_id, scene.id, None, source)
        if routing.get('review_voice_context') != review_voice: return False
        if review_voice and routing.get('review_voice_context_sha256') != literature.manifest_hash(review_voice): return False
        return True
    except (ValueError, HTTPException, KeyError, TypeError, AttributeError):
        return False


def _unchanged_review_input(db, project_id, scene):
    """Reuse a current PASS only if the *entire* reviewed input is unchanged.

    This is stricter than semantic equivalence: it makes no judgment about a
    changed text or an omitted fact and does not authorize publication. The
    independent evidence verifier rejects test transports and Google routes.
    """
    from . import jobs, literature
    from .semantic_diff_guard import _review
    if not scene.accepted_revision_id or scene.revision_id != scene.accepted_revision_id:
        return False
    revision = db.get(literature.Revision, scene.accepted_revision_id)
    if not revision or revision.scene_id != scene.id:
        return False
    try:
        current = jobs.scene_context(db, project_id, scene.id)
        reports = db.scalars(select(literature.Validation).where(
            literature.Validation.project_id == project_id,
            literature.Validation.scene_id == scene.id,
            literature.Validation.revision_id == revision.id,
            literature.Validation.status == 'PASS',
        ).order_by(literature.Validation.created_at.desc(), literature.Validation.id.desc()).limit(20)).all()
        for report in reports:
            if not isinstance(report.coverage, dict) or report.coverage.get('source_manifest_hash') != literature.manifest_hash(current):
                continue
            try:
                run, _ = _review(db, project_id, scene.id, revision, report.id)
            except (ValueError, HTTPException, KeyError, TypeError, AttributeError):
                continue
            if (run.source == current and jobs.current_run_source(db, run) == current
                and _routing_is_current(db, project_id, scene, run, current)):
                return True
    except (ValueError, HTTPException, KeyError, TypeError, AttributeError):
        return False
    return False


def enqueue_snapshot_change(db, project_id, trigger_id, trigger_kind):
    """Record conservative, idempotent work inside the originating transaction.

    Accepted scenes may depend on the presence or absence of world information.
    A fresh review does not itself mutate the world and therefore cannot recurse.
    """
    if not trigger_id or len(trigger_id) > 100 or not trigger_kind or len(trigger_kind) > 40:
        raise ValueError("Invalid revalidation trigger")
    project(db, project_id, True, lock=True)
    db.flush()
    scenes = db.scalars(
        select(Scene).where(Scene.project_id == project_id, Scene.accepted_revision_id.is_not(None))
    ).all()
    existing = set(db.scalars(
        select(Revalidation.scene_id).where(
            Revalidation.project_id == project_id, Revalidation.trigger_id == trigger_id
        )
    ).all())
    for scene in scenes:
        if scene.id not in existing and not _unchanged_review_input(db, project_id, scene):
            db.add(Revalidation(
                id=uid(), project_id=project_id, change_id=None,
                trigger_id=trigger_id, trigger_kind=trigger_kind,
                scene_id=scene.id, revision_id=scene.accepted_revision_id,
                status="pending", attempts=0,
            ))
    db.flush()


def refresh(db, row):
    from .jobs import Run

    scene = db.get(Scene, row.scene_id)
    if not scene or scene.project_id != row.project_id or scene.revision_id != row.revision_id:
        row.status = "superseded"
        row.reason = "Редакция изменилась; создайте новый анализ влияния"
        return row
    if row.run_id and row.status in {"queued", "running"}:
        run = db.get(Run, row.run_id)
        if not run:
            row.status = "paused_review"
            row.reason = "Запуск не найден"
        elif (run.project_id != row.project_id or run.scene_id != row.scene_id or run.kind != "review"
              or not isinstance(run.source, dict) or not isinstance(run.steps, list)
              or run.source.get("scene_revision_id") != row.revision_id
              or any(not isinstance(step, dict) for step in run.steps)):
            row.status = "paused_review"
            row.reason = "Не подтверждён предыдущий запуск перепроверки"
        elif (run.status == "unknown_remote_outcome" or run.error == "unknown_remote_outcome"
              or any(step.get("status") == "unknown_remote_outcome" or step.get("error") == "unknown_remote_outcome"
                     for step in run.steps)):
            row.status = "paused_review"
            row.reason = "Исход предыдущего запроса неизвестен; автоматический повтор остановлен"
        elif run.status == "succeeded":
            reports = [x for x in run.steps if x.get("role") == "final_validate"]
            from .jobs import scene_context
            from .literature import Validation, manifest_hash

            evidence = reports[-1].get("output", {}) if reports else {}
            report = db.get(Validation, evidence.get("id")) if isinstance(evidence, dict) and evidence.get("id") else None
            source_hash = manifest_hash(run.source)

            if (
                reports
                and reports[-1].get("status") == "PASS"
                and report is not None
                and report.project_id == row.project_id
                and report.scene_id == row.scene_id
                and report.revision_id == row.revision_id
                and report.status == "PASS"
                and isinstance(report.coverage, dict)
                and isinstance(report.issues, list)
                and all(isinstance(issue, dict) for issue in report.issues)
                and report.coverage.get("kind") == "final_validation"
                and not report.coverage.get("branch_id")
                and not report.coverage.get("not_run")
                and not any(i.get("severity") in {"major", "blocker"} for i in report.issues)
                and report.coverage.get("source_manifest_hash") == source_hash
                and run.source.get("scene_revision_id") == row.revision_id
                and source_hash == manifest_hash(scene_context(db, row.project_id, row.scene_id))
            ):
                row.status = "succeeded"
                row.reason = None
            else:
                row.status = "paused_review"
                row.reason = "Проверка не подтвердила канон; рассмотрите замечания"
        elif run.status in {
            "paused_stale",
            "paused_provider",
            "paused_review",
            "unknown_remote_outcome",
            "failed",
            "cancelled",
        }:
            row.status = "paused_provider" if run.status == "paused_provider" else "paused_review"
            row.reason = run.error or "Проверка остановлена; откройте результат задания"
        else:
            row.status = "running" if run.status == "running" else "queued"
    return row


def encode(row):
    return {
        name: getattr(row, name)
        for name in (
            "id",
            "change_id",
            "trigger_id",
            "trigger_kind",
            "scene_id",
            "revision_id",
            "status",
            "reason",
            "run_id",
            "attempts",
            "created_at",
        )
    }


@router.get("/projects/{project_id}/revalidations")
def list_tasks(project_id: str, db: Session = Depends(get_db)):
    project(db, project_id)
    rows = db.scalars(
        select(Revalidation)
        .where(Revalidation.project_id == project_id)
        .order_by(Revalidation.created_at, Revalidation.id)
    ).all()
    result = [encode(refresh(db, row)) for row in rows]
    db.commit()
    return result


@router.post("/projects/{project_id}/revalidations/{id}/run")
def run_task(project_id: str, id: str, db: Session = Depends(get_db)):
    from .jobs import IncompatibleExtraction, Run, TaskInput, reusable_source_status, start
    from .assertion_anchors import AssertionTimeAnchor

    project(db, project_id, True)
    row = db.scalar(
        select(Revalidation)
        .where(Revalidation.id == id, Revalidation.project_id == project_id)
        .with_for_update()
    )
    if not row:
        raise HTTPException(404, "Проверка не найдена")
    refresh(db, row)
    if row.status in {"queued", "running", "succeeded"}:
        db.commit()
        return encode(row)
    scene = db.get(Scene, row.scene_id)
    if not scene or scene.project_id != project_id or scene.revision_id != row.revision_id:
        row.status = "superseded"
        row.reason = "Редакция изменилась; создайте новый анализ влияния"
        db.commit()
        return encode(row)
    if row.run_id:
        # A retry cannot paper over an unknown paid result, a corrupt link,
        # or a running worker. Avoid waiting on a worker that may need the
        # project lock held by this request.
        prior = db.scalar(select(Run).where(Run.id == row.run_id).with_for_update(skip_locked=True)
                          .execution_options(populate_existing=True))
        if (not prior or prior.project_id != project_id or prior.scene_id != row.scene_id
            or prior.kind != "review" or not isinstance(prior.source, dict)
            or prior.source.get("scene_revision_id") != row.revision_id
            or not isinstance(prior.steps, list) or any(not isinstance(s, dict) for s in prior.steps)):
            row.status, row.reason = "paused_review", "Не подтверждён предыдущий запуск перепроверки"
            db.commit()
            return encode(row)
        if (prior.status == "unknown_remote_outcome" or prior.error == "unknown_remote_outcome"
            or any(s.get("error") == "unknown_remote_outcome" or s.get("status") == "unknown_remote_outcome"
                   for s in prior.steps)):
            row.status, row.reason = "paused_review", "Исход предыдущего запроса неизвестен; автоматический повтор остановлен"
            db.commit()
            return encode(row)
        if prior.status in {"queued", "running", "waiting_retry", "pause_requested", "cancel_requested"}:
            row.status = "running" if prior.status == "running" else "queued"
            row.reason = "Предыдущий запуск ещё не завершён"
            db.commit()
            return encode(row)
    concurrent = db.scalars(select(Revalidation).where(
        Revalidation.project_id == project_id, Revalidation.scene_id == row.scene_id,
        Revalidation.id != row.id, Revalidation.status.in_(["queued", "running"]),
    )).all()
    if any(refresh(db, other).status in {"queued", "running"} for other in concurrent):
        row.status = "paused_review"
        row.reason = "Для этой сцены уже выполняется перепроверка; повторите после её завершения"
        db.commit()
        return encode(row)
    row.attempts += 1
    try:
        anchored = db.scalar(select(AssertionTimeAnchor.id).where(
            AssertionTimeAnchor.project_id == project_id,
            AssertionTimeAnchor.scene_id == row.scene_id,
            AssertionTimeAnchor.revision_id == row.revision_id,
        ).limit(1))
        candidate_query = select(Run).where(
            Run.project_id == project_id, Run.scene_id == row.scene_id, Run.kind == "review"
        ).order_by(Run.created_at.desc(), Run.id.desc())
        if not anchored:
            candidate_query = candidate_query.where(
                Run.status.in_(["paused_review", "succeeded"]),
                Run.source["scene_revision_id"].as_string() == row.revision_id,
            ).limit(MAX_REUSE_CANDIDATES)
        candidates = db.scalars(candidate_query).all()
        job = None
        for original in candidates:
            if not anchored:
                import copy
                # Already-known unrelated uncertain history is not reused;
                # keep the pre-existing full-review fallback semantics.
                if not reusable_source_status(original) or original.error == "unknown_remote_outcome":
                    continue
                # populate_existing mutates the ORM instance, so keep an
                # independent copy of every input that influences reuse.
                fields = ("id", "project_id", "scene_id", "kind", "status", "error",
                          "stage", "source", "routing", "steps", "instructions")
                before = copy.deepcopy(tuple(getattr(original, field) for field in fields))
                # The candidate can change after the initial search. Do not
                # confuse an in-flight lock or newly unknown result with an
                # ordinary input mismatch and start a fresh paid extraction.
                original = db.scalar(select(Run).where(Run.id == original.id).with_for_update(skip_locked=True)
                                     .execution_options(populate_existing=True))
                if not original:
                    row.status, row.reason = "paused_review", "Исходное извлечение сейчас изменяется; повтор остановлен"
                    db.commit()
                    return encode(row)
                steps = original.steps
                if (tuple(getattr(original, field) for field in fields) != before
                    or original.project_id != project_id or original.scene_id != row.scene_id
                    or original.kind != "review" or not isinstance(original.source, dict)
                    or original.source.get("scene_revision_id") != row.revision_id
                    or original.status in {"queued", "running", "waiting_retry", "pause_requested",
                                        "cancel_requested", "paused_user", "paused_provider",
                                        "unknown_remote_outcome"}
                    or original.error == "unknown_remote_outcome"
                    or not isinstance(steps, list) or any(not isinstance(step, dict) for step in steps)
                    or any(step.get("status") == "unknown_remote_outcome" or step.get("error") == "unknown_remote_outcome"
                           for step in steps)):
                    row.status, row.reason = "paused_review", "Исходное извлечение изменилось или его результат неизвестен"
                    db.commit()
                    return encode(row)
            if (not isinstance(original.source, dict) or original.source.get("scene_revision_id") != row.revision_id
                or original.error == "unknown_remote_outcome"):
                continue
            try:
                job = start(
                    db,
                    TaskInput(project_id=project_id, scene_id=row.scene_id, kind="review",
                              reuse_extraction_run_id=original.id),
                    key=f"revalidation:{row.id}:{row.attempts}", commit=False,
                )
                break
            except IncompatibleExtraction:
                continue
        if anchored and job is None:
            row.status = "paused_review"
            row.reason = "Нет совместимого проверенного извлечения для временных привязок; требуется новое рассмотрение"
            db.commit()
            return encode(row)
        if job is None:
            job = start(
                db,
                TaskInput(project_id=project_id, scene_id=row.scene_id, kind="review"),
                key=f"revalidation:{row.id}:{row.attempts}", commit=False,
            )
    except HTTPException as exc:
        row.status = "paused_provider"
        row.reason = str(exc.detail)
        db.commit()
        return encode(row)
    row.run_id = job.id
    row.status = "queued"
    row.reason = None
    db.commit()
    return encode(row)
