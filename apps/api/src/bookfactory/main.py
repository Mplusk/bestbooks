import os
import shutil
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from redis import Redis
from . import auth, jobs, literature, providers, semantic, campaigns, retrieval, book_audits
from .db import engine

app=FastAPI(title="BookFactory",docs_url=None,redoc_url=None,openapi_url=None)
app.include_router(auth.router,prefix="/api/v1")
for module in (literature,providers,jobs,semantic,campaigns,retrieval,book_audits):
    app.include_router(module.router,prefix="/api/v1",dependencies=[Depends(auth.owner)])

@app.exception_handler(RequestValidationError)
async def validation_error(request: Request,exc:RequestValidationError):
    # Pydantic's default handler echoes raw inputs, which may include credentials.
    return JSONResponse({"detail":[{"loc":e["loc"],"msg":e["msg"],"type":e["type"]} for e in exc.errors()]},status_code=422)

@app.middleware("http")
async def privacy_headers(request,call_next):
    response=await call_next(request)
    response.headers.update({"Cache-Control":"no-store","Referrer-Policy":"no-referrer",
                              "X-Content-Type-Options":"nosniff","X-Frame-Options":"DENY"})
    return response

@app.get("/health/live")
def live():
    return {"status":"ok"}

@app.get("/health/ready")
def ready():
    try:
        with engine.connect() as db:
            db.execute(text("SELECT 1 FROM alembic_version"))
        storage = os.getenv("BLOB_DIR", "/data/blobs")
        if not os.path.isdir(storage) or not os.access(storage, os.R_OK | os.W_OK):
            raise OSError("storage")
    except Exception:
        return JSONResponse({"status":"unavailable"},status_code=503)
    try:
        with Redis.from_url(os.environ["REDIS_URL"],socket_connect_timeout=2,socket_timeout=2) as broker:
            broker.ping()
    except Exception:
        return {"status":"degraded","queue":"unavailable"}
    return {"status":"ok"}

@app.get("/api/v1/system/status",dependencies=[Depends(auth.owner)])
def system_status():
    total,used,free=shutil.disk_usage("/")
    return {"disk_free":free,"disk_total":total,"health":"/health/ready"}

