"""Optional, explicitly consented whole-book diagnostics. Never alter text or scores."""

import json
import os
import re
from datetime import datetime, UTC
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy import JSON, String, ForeignKey, select
from sqlalchemy.orm import Session, Mapped, mapped_column

from . import literature as lit
from .db import Base, get_db

router = APIRouter()
PATH = "/projects/{project_id}/books/{book_id}/lqe/external-origin"


class External(Base):
    __tablename__ = "external_origin_reviews"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    book_id: Mapped[str] = mapped_column(ForeignKey("literature_books.id"), index=True)
    checked_at: Mapped[str] = mapped_column(String(48))
    report: Mapped[dict] = mapped_column(JSON)


class Consent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    send_to: Literal["GPTZero"]
    fingerprint: str
    previous_id: str | None = None


def required():
    return os.getenv("BOOKFACTORY_REQUIRE_GPTZERO", "").lower() in {"1", "true", "yes"}


def snapshot(db, p, b):
    lit.project(db, p)
    lit.book(db, p, b)
    rows = db.execute(
        select(lit.Scene.id, lit.Revision.id, lit.Revision.text)
        .outerjoin(
            lit.Revision,
            (lit.Revision.id == lit.Scene.revision_id)
            & (lit.Revision.scene_id == lit.Scene.id),
        )
        .where(lit.Scene.book_id == b, lit.Scene.project_id == p)
        .order_by(lit.Scene.order, lit.Scene.id)
    ).all()
    versions = [[s, r, lit.digest(t or "")] for s, r, t in rows]
    return versions, "\n\n".join(t for _, _, t in rows) if all(
        (t or "").strip() for _, _, t in rows
    ) else ""


def inspect(db, p, b):
    versions, text = snapshot(db, p, b)
    last = db.scalar(
        select(External)
        .where(External.book_id == b)
        .order_by(External.checked_at.desc(), External.id.desc())
        .limit(1)
    )
    return dict(
        enabled=bool(os.getenv("GPTZERO_API_KEY")),
        required=required(),
        fingerprint=lit.manifest_hash(versions),
        characters=len(text),
        current=bool(last and last.report["versions"] == versions),
        latest=last.report if last else None,
    )


def detect(text, key, transport=None):
    try:
        with httpx.Client(
            timeout=60, trust_env=False, follow_redirects=False, transport=transport
        ) as client:
            response = client.post(
                "https://api.gptzero.me/v2/predict/text",
                headers={"x-api-key": key},
                json={"document": text},
            )
            response.raise_for_status()
            if len(response.content) > 8000000 or key in response.text:
                raise ValueError
            raw = response.json()
            if key in json.dumps(raw, ensure_ascii=False, allow_nan=False):
                raise ValueError
            (doc,) = raw["documents"]
            label = doc["predicted_class"]
            probs = doc["class_probabilities"]
            values = [probs[k] for k in ("human", "mixed", "ai")]
            if (
                label not in ("human", "mixed", "ai")
                or not all(type(v) in (float, int) and 0 <= v <= 1 for v in values)
                or abs(sum(values) - 1) > 0.01
                or probs[label] < max(values)
            ):
                raise ValueError
            return dict(
                status="COMPLETE",
                classification=label,
                raw=raw,
                version=raw.get("version"),
            )
    except (
        httpx.HTTPError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        RecursionError,
    ):
        return dict(
            status="INCONCLUSIVE",
            reason="Нет проверяемого ответа GPTZero. Проверьте доступ и лимиты.",
        )


@router.get(PATH)
def state(project_id: str, book_id: str, db: Session = Depends(get_db)):
    return inspect(db, project_id, book_id)


@router.post(PATH)
def run(project_id: str, book_id: str, body: Consent, db: Session = Depends(get_db)):
    lit.project(db, project_id, True, lock=True)
    last = inspect(db, project_id, book_id)["latest"] or {}
    if last.get("id") != body.previous_id:
        raise HTTPException(
            409, "Уже есть другой запрос. Сверьте результат до повторной отправки."
        )
    if (
        last.get("status") == "PENDING"
        and (
            datetime.now(UTC) - datetime.fromisoformat(last["checked_at"])
        ).total_seconds()
        < 180
    ):
        raise HTTPException(409, "Предыдущий запрос ещё выполняется.")
    versions, text = snapshot(db, project_id, book_id)
    if lit.manifest_hash(versions) != body.fingerprint:
        raise HTTPException(
            409, "Состав книги изменился. Обновите сведения перед отправкой."
        )
    key = os.getenv("GPTZERO_API_KEY")
    if not key:
        raise HTTPException(409, "GPTZero не подключён")
    if not text.strip() or len(text) > 150000:
        raise HTTPException(
            422, "Нужен непустой текст до 150 000 символов. Книга не отправлена."
        )
    stamp = datetime.now(UTC).isoformat()
    report = dict(
        id=lit.uid(),
        service="GPTZero",
        checked_at=stamp,
        versions=versions,
        language="ru" if re.search("[а-яё]", text, re.I) else "und",
        characters=len(text),
        words=len(text.split()),
        limitations="Вероятностная оценка зависит от языка и жанра. Авторство не устанавливает.",
        status="PENDING",
    )
    lit.project(db, project_id, True, lock=True)
    lit.book(db, project_id, book_id)
    db.add(External(id=report["id"], book_id=book_id, checked_at=stamp, report=report))
    db.commit()
    result = detect(text, key)
    lit.project(db, project_id, True, lock=True)
    row = db.get(External, report["id"])
    row.report = {**report, **result}
    db.commit()
    return inspect(db, project_id, book_id)
