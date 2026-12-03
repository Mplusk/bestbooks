"""One explicit submission per consent. Polling never transmits the manuscript."""

from datetime import UTC, datetime, timedelta
import hashlib, json, math, os, re
from typing import Literal
from urllib.parse import urlsplit
import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import JSON, ForeignKey, String, select
from sqlalchemy.orm import Session, Mapped, mapped_column
from . import literature as lit
from .db import Base, get_db

router = APIRouter()
PATH = "/projects/{project_id}/books/{book_id}/lqe/text-ru"


class Check(Base):
    __tablename__ = "text_ru_checks"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    book_id: Mapped[str] = mapped_column(ForeignKey("literature_books.id"), index=True)
    created_at: Mapped[str] = mapped_column(String(48))
    remote_id: Mapped[str | None] = mapped_column(String(100))
    report: Mapped[dict] = mapped_column(JSON)


class Consent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    send_to: Literal["Text.ru"]
    fingerprint: str
    previous_id: str | None


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    fingerprint: str
    accepted: bool
    reason: str = Field(min_length=1, max_length=2000)
    previous_count: int = Field(ge=0)


def now():
    return datetime.now(UTC).isoformat()


def required():
    return os.getenv("BOOKFACTORY_REQUIRE_TEXTRU", "").lower() in {"true", "yes", "1"}


def key():
    return os.getenv("TEXTRU_API_KEY", "").strip()


def snapshot(db, p, b):
    lit.book(db, p, b)
    rows = db.execute(
        select(lit.Scene.id, lit.Scene.revision_id, lit.Revision.text)
        .outerjoin(
            lit.Revision,
            (lit.Revision.id == lit.Scene.revision_id)
            & (lit.Revision.scene_id == lit.Scene.id),
        )
        .where(lit.Scene.project_id == p, lit.Scene.book_id == b)
        .order_by(lit.Scene.order, lit.Scene.id)
    ).all()
    text = "\n\n".join(t or "" for _, _, t in rows)
    versions = [
        [s, r, hashlib.sha256((t or "").encode()).hexdigest()] for s, r, t in rows
    ]
    fingerprint = lit.manifest_hash(
        dict(service="Text.ru", project=p, book=b, versions=versions)
    )
    complete = bool(rows) and all((t or "").strip() for _, _, t in rows)
    return versions, text, fingerprint, bool(complete and 100 <= len(text) <= 150000)


def latest(db, b):
    return db.scalar(
        select(Check)
        .where(Check.book_id == b)
        .order_by(Check.created_at.desc(), Check.id.desc())
        .limit(1)
    )


def busy(row, fp):
    return bool(
        row
        and row.report["fingerprint"] == fp
        and (
            row.report["status"] == "PENDING"
            or (
                row.report["status"] == "UNKNOWN"
                and datetime.fromisoformat(row.created_at)
                > datetime.now(UTC) - timedelta(minutes=3)
            )
        )
    )


def inspect(db, p, b):
    lit.project(db, p)
    versions, text, fp, eligible = snapshot(db, p, b)
    row = latest(db, b)
    reports = list(
        db.scalars(
            select(Check.report)
            .where(Check.book_id == b)
            .order_by(Check.created_at.desc(), Check.id.desc())
            .limit(20)
        )
    )
    return dict(
        enabled=bool(key()),
        required=required(),
        fingerprint=fp,
        characters=len(text),
        scene_count=len(versions),
        eligible=eligible,
        can_submit=eligible and not busy(row, fp),
        history=reports,
    )


def gate(db, p, b):
    if not required():
        return None, None
    _, _, fp, eligible = snapshot(db, p, b)
    row = latest(db, b)
    if (
        eligible
        and row
        and row.report["fingerprint"] == fp
        and row.report["status"] == "COMPLETE"
    ):
        decisions = row.report["decisions"]
        if decisions and decisions[-1]["accepted"]:
            return {"id": row.id, "sha256": lit.manifest_hash(row.report)}, None
    return None, "Нужны актуальная проверка Text.ru и решение по найденным совпадениям."


def percent(v):
    if type(v) not in (str, int, float):
        raise ValueError
    n = float(v)
    if not math.isfinite(n) or not 0 <= n <= 100:
        raise ValueError
    return n


def request(payload, secret, transport=None):
    with httpx.Client(
        timeout=35, trust_env=False, follow_redirects=False, transport=transport
    ) as client:
        with client.stream(
            "POST", "https://api.text.ru/post", json={**payload, "userkey": secret}
        ) as response:
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_bytes():
                if len(data) + len(chunk) > 4_000_000:
                    raise ValueError
                data.extend(chunk)
    raw = json.loads(data)
    if not isinstance(raw, dict) or secret in json.dumps(
        raw, ensure_ascii=False, allow_nan=False
    ):
        raise ValueError
    if "error_code" in raw:
        code = str(raw["error_code"])
        if not re.fullmatch(r"\d{3}", code):
            raise ValueError
        if code == "181" and "uid" in payload:
            return {"status": "PENDING", "reason": "Text.ru ещё проверяет текст."}
        retry = "uid" in payload and code in {
            "140",
            "141",
            "143",
            "144",
            "145",
            "146",
            "151",
            "170",
            "171",
            "183",
            "429",
        }
        return {
            "status": "PENDING" if retry else "FAILED",
            "reason": "Text.ru сообщил об ошибке " + code + ".",
        }
    if "text" in payload:
        uid = raw["text_uid"]
        if not isinstance(uid, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", uid):
            raise ValueError
        return {"status": "PENDING", "remote_id": uid}
    score = percent(raw["text_unique"])
    detail = raw["result_json"]
    if isinstance(detail, str):
        detail = json.loads(detail)
    if not isinstance(detail, dict) or secret in json.dumps(
        detail, ensure_ascii=False, allow_nan=False
    ):
        raise ValueError
    if percent(detail["unique"]) != score or not isinstance(detail["urls"], list):
        raise ValueError
    sources = []
    for item in detail["urls"]:
        url = item["url"]
        if not isinstance(url, str) or len(url) > 4096 or any(ord(c) < 32 for c in url):
            raise ValueError
        parsed = urlsplit(url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
        ):
            raise ValueError
        sources.append({"url": url, "percent": percent(item["plagiat"])})
    return {"status": "COMPLETE", "percent": score, "sources": sources}


def perform(payload, secret):
    try:
        return request(payload, secret)
    except (
        httpx.HTTPError,
        ValueError,
        KeyError,
        TypeError,
        RecursionError,
        OverflowError,
    ):
        if "uid" in payload:
            return {
                "status": "PENDING",
                "reason": "Нет проверяемого ответа. Запросите результат позже.",
            }
        return {
            "status": "UNKNOWN",
            "reason": "Отправка не подтверждена. Повтор может оплачиваться.",
        }


@router.get(PATH)
def state(project_id: str, book_id: str, db: Session = Depends(get_db)):
    return inspect(db, project_id, book_id)


@router.post(PATH)
def submit(project_id: str, book_id: str, body: Consent, db: Session = Depends(get_db)):
    lit.project(db, project_id, True, lock=True)
    versions, text, fp, eligible = snapshot(db, project_id, book_id)
    old = latest(db, book_id)
    secret = key()
    if not secret:
        raise HTTPException(409, "Text.ru не подключён")
    if not eligible:
        raise HTTPException(
            422, "Заполните все сцены. Допустимый объём от 100 до 150 000 символов."
        )
    if (
        fp != body.fingerprint
        or body.previous_id != (old.id if old else None)
        or busy(old, fp)
    ):
        raise HTTPException(
            409, "Состояние изменилось. Обновите сведения перед отправкой."
        )
    rid = lit.uid()
    stamp = now()
    report = dict(
        id=rid,
        service="Text.ru",
        version=None,
        created_at=stamp,
        updated_at=stamp,
        fingerprint=fp,
        versions=versions,
        characters=len(text),
        language="ru" if re.search("[а-яё]", text, re.I) else "und",
        consent=body.model_dump(),
        status="UNKNOWN",
        decisions=[],
        reason="Запрос отправляется или ответ не получен. Повтор через три минуты может оплачиваться.",
    )
    db.add(Check(id=rid, book_id=book_id, created_at=stamp, report=report))
    db.commit()
    outcome = perform({"text": text, "copying": "noadd"}, secret)
    row = db.get(Check, rid)
    row.remote_id = outcome.pop("remote_id", None)
    row.report = {**report, "reason": None, **outcome, "updated_at": now()}
    db.commit()
    return inspect(db, project_id, book_id)


def get(db, p, b, rid):
    lit.project(db, p, True)
    lit.book(db, p, b)
    row = db.scalar(
        select(Check)
        .where(Check.book_id == b, Check.id == rid)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not row:
        raise HTTPException(404, "Проверка не найдена")
    return row


@router.post(PATH + "/{rid}/poll")
def poll(project_id: str, book_id: str, rid: str, db: Session = Depends(get_db)):
    row = get(db, project_id, book_id, rid)
    secret = key()
    if not secret or not row.remote_id or row.report["status"] != "PENDING":
        raise HTTPException(409, "Нет доступного запроса к Text.ru")
    remote = row.remote_id
    db.commit()
    outcome = perform({"uid": remote}, secret)
    row = get(db, project_id, book_id, rid)
    if row.report["status"] == "PENDING" and row.remote_id == remote:
        row.report = {**row.report, "reason": None, **outcome, "updated_at": now()}
    db.commit()
    return inspect(db, project_id, book_id)


@router.post(PATH + "/{rid}/decision")
def decide(
    project_id: str,
    book_id: str,
    rid: str,
    body: Decision,
    db: Session = Depends(get_db),
):
    lit.project(db, project_id, True, lock=True)
    row = get(db, project_id, book_id, rid)
    _, _, fp, eligible = snapshot(db, project_id, book_id)
    history = row.report["decisions"]
    if (
        not eligible
        or latest(db, book_id).id != rid
        or fp != body.fingerprint
        or row.report["fingerprint"] != fp
        or row.report["status"] != "COMPLETE"
        or not body.reason.strip()
        or len(history) != body.previous_count
    ):
        raise HTTPException(409, "Нужны актуальный полный отчёт и причина решения.")
    row.report = {
        **row.report,
        "decisions": [*history, {**body.model_dump(), "at": now()}],
    }
    db.commit()
    return inspect(db, project_id, book_id)
