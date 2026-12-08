import hashlib
import json
import os
from pathlib import Path
import shutil
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from redis import Redis
from . import (
    auth,
    jobs,
    literature,
    providers,
    semantic,
    campaigns,
    retrieval,
    book_audits,
    editor,
    changes,
    settings,
    style,
    files,
    capabilities,
    chapter_audits,
)
from .db import engine
from . import qualification
from . import lqe_publication, lqe_originality, lqe_history, lqe_external
from . import revalidation, storylines
from . import history
from . import historical_books
from . import assertion_anchors
from . import world_observations
from . import extraction_decisions
from . import lqe_textru
from . import lqe_plans
from . import archived_decisions
from . import decision_canon  # Register provenance table for migrations and fresh schemas.
from . import anchor_disclosure_archive  # Register archive table for migrations and fresh schemas.
from . import canon_append
from . import text_suggestions
from . import book_progress
from . import book_triage
from . import anchor_disclosure
from . import anchor_local_certificate
from . import anchor_disclosure_continuation
from . import candidate_resolutions
from . import archived_candidate_resolutions  # Register restored history for migrations and fresh schemas.
from . import archived_omission_proposals  # Register non-active restored omission history.
from . import issue_registry  # Register private issue source lineage.
from . import omission_proposals
from . import omission_provenance  # Register the append-only evidence model.
from . import omission_canon  # Register prospective canonical omission provenance.
from . import correction_final_report
from . import ollama_literary
from . import chapter_finding_adjudication
from . import scene_disclosure
from . import batch_disclosure  # Register immutable batch disclosure intents.
from . import specialist_source_guard  # Register durable specialist fences.
from . import style_confirmation_journal  # Register the disabled confirmation journal.
from . import revision_impact
from . import semantic_diff_guard
from . import canon_fact_link  # Register immutable revision correspondence.
from . import literary_carry_record  # Register inert literary proof records.
from . import lqe_resume_link  # Register dormant literary-prefix link storage.
from . import semantic_pair_tasks
from . import semantic_auto_carry
from . import review_reuse
from . import scene_resume
from . import inplace_resume
from . import stage_checkpoints
from . import stage_graph
from . import book_autopilot

app = FastAPI(title="BookFactory", docs_url=None, redoc_url=None, openapi_url=None)


@app.exception_handler(DBAPIError)
async def semantic_source_write_error(request: Request, exc: DBAPIError):
    # Only errors emitted by the database guard are translated. Never return
    # SQL, parameters or provider data in an HTTP response.
    original=getattr(exc,'orig',None)
    diag=getattr(original,'diag',None)
    message=getattr(diag,'message_primary',None)
    sqlstate=getattr(original,'sqlstate',None)
    reasons={
        ('55000','Semantic source guard active'): 'Проект защищён во время семантической проверки; повторите после её завершения.',
        ('40001','Semantic source guard busy'): 'Снимок проекта сейчас фиксируется; повторите через несколько секунд.',
        ('40001','Semantic source guard requires READ COMMITTED'): 'Для изменения проекта требуется транзакция READ COMMITTED.',
        ('23503','Semantic source guard unknown parent'): 'Не удалось подтвердить принадлежность данных проекту.',
        ('23503','Semantic source guard missing scope'): 'Не удалось подтвердить принадлежность данных проекту.',
    }
    reason=reasons.get((sqlstate,message))
    if reason is None:
        raise exc
    return JSONResponse({'detail':reason},status_code=409)


app.include_router(auth.router, prefix="/api/v1")
for module in (
    literature,
    providers,
    jobs,
    semantic,
    campaigns,
    retrieval,
    book_audits,
    editor,
    changes,
    settings,
    style,
    files,
    capabilities,
    chapter_audits,
    qualification,
    lqe_publication,
    lqe_originality,
    lqe_external,
    lqe_textru,
    lqe_plans,
    lqe_history,
    revalidation,
    storylines,
    history,
    historical_books,
    assertion_anchors,
    world_observations,
    extraction_decisions,
    text_suggestions,
    book_progress,
    book_triage,
    anchor_disclosure,
    anchor_local_certificate,
    anchor_disclosure_continuation,
    candidate_resolutions,
    omission_proposals,
    correction_final_report,
    canon_append,
    ollama_literary,
    chapter_finding_adjudication,
    scene_disclosure,
    revision_impact,
    semantic_diff_guard,
    semantic_pair_tasks,
    semantic_auto_carry,
    review_reuse,
    scene_resume,
    inplace_resume,
    stage_checkpoints,
    stage_graph,
    book_autopilot,
):
    app.include_router(module.router, prefix="/api/v1", dependencies=[Depends(auth.owner)])

app.include_router(inplace_resume.read_router, prefix="/api/v1", dependencies=[Depends(auth.owner_readonly)])


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    # Pydantic's default handler echoes raw inputs, which may include credentials.
    return JSONResponse(
        {"detail": [{"loc": e["loc"], "msg": e["msg"], "type": e["type"]} for e in exc.errors()]},
        status_code=422,
    )


@app.middleware("http")
async def privacy_headers(request, call_next):
    response = await call_next(request)
    response.headers.update(
        {
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
        }
    )
    return response


@app.get("/health/live")
def live():
    return {"status": "ok"}


@app.get("/health/ready")
def ready():
    try:
        with engine.connect() as db:
            db.execute(text("SELECT 1 FROM alembic_version"))
        storage = os.getenv("BLOB_DIR", "/data/blobs")
        if not os.path.isdir(storage) or not os.access(storage, os.R_OK | os.W_OK):
            raise OSError("storage")
    except Exception:
        return JSONResponse({"status": "unavailable"}, status_code=503)
    try:
        with Redis.from_url(
            os.environ["REDIS_URL"], socket_connect_timeout=2, socket_timeout=2
        ) as broker:
            broker.ping()
    except Exception:
        return {"status": "degraded", "queue": "unavailable"}
    version = hashlib.sha256(os.getenv("APP_VERSION", "local").encode()).hexdigest()
    return JSONResponse({"status": "ok"}, headers={"X-Release": version, "Cache-Control": "no-store"})


@app.get("/api/v1/system/status", dependencies=[Depends(auth.owner)])
def system_status():
    total, used, free = shutil.disk_usage("/")

    def status_file(name, keys):
        try:
            values = json.loads(
                (Path(os.getenv("STATE_DIR", "/run/bookfactory-state")) / name).read_text(
                    encoding="utf-8"
                )
            )
            return {k: values[k] for k in keys if k in values}
        except (OSError, ValueError, TypeError):
            return {"status": "not_recorded"}

    from . import db, pipeline_diagnostics
    try:
        with db.SessionLocal() as session:
            pipeline = pipeline_diagnostics.inspect(session)
    except Exception:
        # Do not expose SQL, paths, credentials, or other exception data.
        pipeline = {"scope": "api_process_only", "state": "unknown", "worker": "not_checked",
                    "scheduler": "not_checked", "providers": "not_checked"}
    return {
        "pipeline": pipeline,
        "disk_free": free,
        "disk_total": total,
        "health": "/health/ready",
        "backup": status_file(
            "backup-status.json",
            ("local_status", "offsite_status", "retention_status", "metadata_status", "timestamp"),
        ),
        "backup_success": status_file("backup-success.json", ("timestamp", "size_bytes")),
        "restore_drill": status_file(
            "restore-drill.json", ("status", "timestamp", "tables", "projects", "revisions", "public_table_contents_verified")
        ),
    }
