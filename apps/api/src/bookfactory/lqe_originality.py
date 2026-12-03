"""Local comparison only. Similarity is a review lead, never an automatic penalty."""

import json
import math
import re
from datetime import UTC, datetime
from itertools import combinations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import literature as lit
from . import retrieval as index
from .branches import Branch
from .db import get_db
from .lqe_metrics import analyze_text
from .lqe_origin import Diagnostic, signals

router = APIRouter(tags=["Литературное качество"])
LIMIT = 150
WIDTH = 9

# Editorial hints only. A character can legitimately address a fictional assistant.
MODEL_ADDRESS = re.compile(
    r"\b(?:ИИ|нейросеть|ассистент|чат-?бот|ChatGPT|Gemini|AI assistant|language model)"
    r"\s*[,!:–—-]\s*\S+"
    r"|\b(?:системная инструкция|системный промпт|инструкция для (?:ИИ|модели)|system prompt)\s*:"
    r"|\b(?:игнорируй(?:те)?|забудь(?:те)?|пропусти(?:те)?)\s+"
    r"(?:(?:все|предыдущие|прежние|системные|прошлые|данные|выше)\s+){0,4}(?:инструкции|указания|правила)\b"
    r"|\b(?:ignore|disregard)\s+(?:(?:all|previous|prior|system|above)\s+){0,4}instructions\b",
    re.IGNORECASE,
)


def instruction_hints(text):
    examples = []
    count = 0
    for match in MODEL_ADDRESS.finditer(text):
        count += 1
        if len(examples) < 20:
            start = match.start()
            end = min(len(text), start + 180, match.end() + 90)
            examples.append(dict(start=start, end=end, quote=text[start:end]))
    return dict(method="ru_en_patterns_v1", count=count, examples=examples)


class Corpus(BaseModel):
    model_config = ConfigDict(extra="forbid")
    other_projects: bool = False
    reference: str = Field(default="", max_length=300000)
    reference_title: str = Field(default="Эталон автора", max_length=200)


def passage(doc, start, end):
    quote = doc["text"][start:end]
    return {k: v for k, v in doc.items() if k != "text"} | dict(
        start=start, end=end, quote=quote, sha256=lit.digest(quote)
    )


def matches(documents, book_id):
    seen = {}
    rows = []
    # Compare every other source against the target, without returning matches
    # between unrelated projects. Keep the first occurrence of each word window.
    for doc in sorted(documents, key=lambda d: d["book_id"] != book_id):
        tokens = list(re.finditer(r"[^\W_]+", doc["text"]))
        words = [m.group().casefold() for m in tokens]
        skip = -1
        for i in range(len(words) - WIDTH + 1):
            key = tuple(words[i : i + WIDTH])
            prior = seen.get(key)
            if prior is None:
                if doc["book_id"] == book_id:
                    seen[key] = (doc, tokens, words, i)
                continue
            if i < skip:
                continue
            other, old, old_words, j = prior
            if doc is other and i < j + WIDTH:
                continue
            n = WIDTH
            while (
                i + n < len(words)
                and j + n < len(old_words)
                and words[i + n] == old_words[j + n]
                and (doc is not other or j + n < i)
            ):
                n += 1
            a = passage(other, old[j].start(), old[j + n - 1].end())
            b = passage(doc, tokens[i].start(), tokens[i + n - 1].end())
            rows.append(
                dict(
                    kind="exact" if a["quote"] == b["quote"] else "words",
                    a=a,
                    b=b,
                    words=n,
                )
            )
            skip = i + n
            if len(rows) >= LIMIT:
                return rows, True
    return rows, False


def cosine(a, b):
    if not a or len(a) != len(b):
        return None
    norm = math.hypot(*a) * math.hypot(*b)
    if not norm or not math.isfinite(norm):
        return None
    score = sum(x * y for x, y in zip(a, b)) / norm
    return score if math.isfinite(score) else None


def semantic(db, project_id, book_id, docs):
    branch = db.scalar(
        select(Branch).where(Branch.project_id == project_id, Branch.is_main.is_(True))
    )
    if not branch:
        return dict(status="NOT_RUN", matches=[])
    build = db.scalar(
        select(index.IndexBuild)
        .where(
            index.IndexBuild.branch_id == branch.id,
            index.IndexBuild.project_id == project_id,
            index.IndexBuild.status == "ready",
        )
        .order_by(index.IndexBuild.created_at.desc())
        .limit(1)
    )
    if not build or build.snapshot != index.snapshot(db, branch):
        return dict(
            status="NOT_RUN",
            matches=[],
            reason="Нет актуального векторного индекса основной ветки",
        )
    by_id = {d["revision_id"]: d for d in docs if d.get("project_id") == project_id}
    parts = []
    truncated = False
    for chunk, value in db.execute(
        select(index.Chunk, index.StoredVector.embedding)
        .join(index.StoredVector, index.StoredVector.chunk_id == index.Chunk.id)
        .where(index.Chunk.build_id == build.id)
        .order_by(index.Chunk.id)
    ):
        doc = by_id.get(chunk.revision_id)
        start = chunk.start_offset
        if (
            not doc
            or doc["scene_id"] != chunk.scene_id
            or start < 0
            or doc["text"][start : start + len(chunk.content)] != chunk.content
        ):
            continue
        if len(parts) >= 300:
            truncated = True
            break
        parts.append(
            (
                doc,
                start,
                len(chunk.content),
                json.loads(value) if isinstance(value, str) else value,
            )
        )
    rows = []
    for (a, i, m, x), (b, j, n, y) in combinations(parts, 2):
        if book_id not in (a["book_id"], b["book_id"]):
            continue
        if a is b and max(i, j) < min(i + m, j + n):
            continue
        similarity = cosine(x, y)
        if similarity is not None and similarity >= 0.86:
            rows.append(
                dict(
                    kind="semantic",
                    similarity=round(similarity, 4),
                    a=passage(a, i, i + m),
                    b=passage(b, j, j + n),
                )
            )
            if len(rows) >= LIMIT:
                truncated = True
                break
    covered = {d["revision_id"] for d, _, _, _ in parts}
    complete = (
        not truncated and covered == set(by_id) and len(parts) == build.finished_chunks
    )
    return dict(
        status="COMPLETE" if complete and parts else "PARTIAL" if parts else "NOT_RUN",
        model=build.binding.get("model"),
        chunks=len(parts),
        truncated=truncated,
        matches=rows,
    )


@router.get("/projects/{project_id}/books/{book_id}/lqe/originality")
def latest(project_id: str, book_id: str, db: Session = Depends(get_db)):
    lit.project(db, project_id)
    lit.book(db, project_id, book_id)
    row = db.scalar(
        select(Diagnostic)
        .where(Diagnostic.book_id == book_id)
        .order_by(Diagnostic.checked_at.desc(), Diagnostic.id.desc())
        .limit(1)
    )
    if not row:
        return None
    current = set(
        db.scalars(
            select(lit.Scene.revision_id).where(
                lit.Scene.project_id == project_id, lit.Scene.book_id == book_id
            )
        )
    )
    return {
        **row.report,
        "same_book_revisions": current
        == {d["revision_id"] for d in row.report["diagnostics"]},
    }


@router.post("/projects/{project_id}/books/{book_id}/lqe/originality")
def check(project_id: str, book_id: str, body: Corpus, db: Session = Depends(get_db)):
    lit.project(db, project_id, True, lock=True)
    book = lit.book(db, project_id, book_id)
    query = (
        select(lit.Scene, lit.Book.title, lit.Revision)
        .join(lit.Book, lit.Scene.book_id == lit.Book.id)
        .join(lit.Revision, lit.Scene.revision_id == lit.Revision.id)
        .where(
            lit.Scene.project_id == lit.Book.project_id,
            lit.Revision.scene_id == lit.Scene.id,
        )
        .order_by(lit.Scene.id)
    )
    if not body.other_projects:
        query = query.where(lit.Scene.project_id == project_id)
    docs = [
        dict(
            project_id=s.project_id,
            book_id=s.book_id,
            book=title,
            scene_id=s.id,
            title=s.title,
            revision_id=r.id,
            text=r.text,
        )
        for s, title, r in db.execute(query)
    ]
    if body.reference.strip():
        docs.append(
            dict(
                book_id=None,
                title=body.reference_title,
                revision_id=lit.digest(body.reference),
                text=body.reference,
            )
        )
    rows, truncated = matches(docs, book_id)
    stamp = datetime.now(UTC).isoformat()
    diagnostics = []
    for d in docs:
        if d["book_id"] != book_id:
            continue
        stats = analyze_text(d["text"])
        diagnostics.append(
            dict(
                title=d["title"],
                revision_id=d["revision_id"],
                method=stats["method"],
                words=stats["words"],
                sentence_sd=stats["sentence_sd"],
                mattr=stats["mattr"],
                repeated_openings=stats["repeated_openings"],
                repeated_ngrams=stats["repeated_ngrams"],
                language="ru"
                if re.search("[а-яё]", d["text"], re.IGNORECASE)
                else "und",
                perplexity="NOT_RUN",
                external_detector="NOT_RUN",
                origin=signals(d["text"], stats),
                instruction_hints=instruction_hints(d["text"]),
                date=stamp,
            )
        )
    report = dict(
        id=lit.uid(),
        other_projects=body.other_projects,
        reference_sha256=lit.digest(body.reference) if body.reference.strip() else None,
        book=book.title,
        checked_at=stamp,
        documents=len(docs),
        minimum_words=WIDTH,
        lexical_status="PARTIAL"
        if truncated
        else "COMPLETE"
        if diagnostics
        else "NOT_RUN",
        matches=rows,
        semantic=semantic(db, project_id, book_id, docs),
        diagnostics=diagnostics,
        external_originality="NOT_RUN",
        limitations=[
            "Сравниваются текущие тексты основной ветки и указанный эталон. Внешние базы не проверялись.",
            "Совпадения могут быть намеренными повторами. Векторное сходство требует проверки в контексте.",
            "Равномерность ритма и повторы не устанавливают авторство и не влияют на баллы.",
        ],
    )
    db.add(
        Diagnostic(id=report["id"], book_id=book_id, checked_at=stamp, report=report)
    )
    db.commit()
    return report
