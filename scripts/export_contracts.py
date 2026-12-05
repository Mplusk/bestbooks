"""Regenerate public contracts and the data dictionary from application metadata."""

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/api/src"))
os.environ.setdefault("DATABASE_URL", "sqlite://")

from sqlalchemy.dialects.postgresql import dialect
from bookfactory.audit_worker import AuditReport
from bookfactory.chapter_audits import ChapterReport
from bookfactory.lqe_chapters import ChapterQuality
from bookfactory import lqe_specialists
from bookfactory.db import Base
from bookfactory.jobs import (
    EDITORIAL_INSTRUCTION,
    LQE_MODELS,
    PROMPTS,
    ContinuityReport,
    Extraction,
    Report,
    SpanContinuityReport,
    SpanStyleReport,
    strict_schema,
)
from bookfactory.main import app
from bookfactory.planning import SeriesOutline
from bookfactory.anchor_disclosure_v4 import DisclosureReviewV4


def as_json(value):
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def api_document(spec):
    lines = [
        "# HTTP API",
        "",
        "Контракт запроса, описание ответов и коды приведены в [OpenAPI](../schemas/http-api.json). "
        "Типы для клиента формирует openapi-typescript. Изменения проверяются в CI.",
        "",
        "Для начала сессии используются POST /api/v1/auth/request и /api/v1/auth/verify. "
        "Остальные маршруты /api/v1 требуют действующую сессию владельца. "
        "Изменяющие запросы владельца передают Origin и X-CSRF-Token. "
        "Оба маршрута входа проверяют Origin. Сведения о здоровье доступны без входа.",
        "",
        "| Метод | Путь | Операция |",
        "| --- | --- | --- |",
    ]
    for path, operations in sorted(spec["paths"].items()):
        for method, op in sorted(operations.items()):
            lines.append(f"| {method.upper()} | `{path}` | {op['summary']} |")
    return "\n".join(lines) + "\n"


def data_dictionary():
    lines = [
        "# Словарь данных",
        "",
        "Физические имена, типы PostgreSQL, обязательность и ссылки ниже получены из тех же "
        "SQLAlchemy-моделей, с которыми Alembic сравнивает рабочую схему. "
        "Ограничения, индексы и история изменений описаны в [миграциях](../apps/api/alembic/versions).",
        "",
        "## Связи таблиц",
        "",
        "<details><summary>Диаграмма внешних ключей</summary>",
        "",
        "```mermaid",
        "erDiagram",
    ]
    tables = sorted(Base.metadata.tables.values(), key=lambda table: table.name)
    for table in tables:
        lines.append(f"    {table.name}")
    for table in tables:
        for fk in sorted(table.foreign_keys, key=lambda fk: (fk.parent.name, fk.target_fullname)):
            cardinality = "|o" if fk.parent.nullable else "||"
            lines.append(
                f'    {fk.column.table.name} {cardinality}--o{{ {table.name} : "{fk.parent.name}"'
            )
    lines += ["```", "", "</details>"]
    for table in tables:
        lines.extend(
            [
                "",
                "## " + table.name,
                "",
                "| Столбец | Тип | NULL | Ключ или ссылка |",
                "| --- | --- | --- | --- |",
            ]
        )
        for col in table.columns:
            keys = ["PK"] if col.primary_key else []
            keys.extend(sorted(fk.target_fullname for fk in col.foreign_keys))
            pgtype = col.type.compile(dialect=dialect())
            lines.append(
                f"| `{col.name}` | {pgtype} | {'да' if col.nullable else 'нет'} | {', '.join(keys) or '—'} |"
            )
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    spec = app.openapi()
    outputs = {
        "docs/api.md": api_document(spec),
        "docs/data-dictionary.md": data_dictionary(),
        "schemas/http-api.json": as_json(spec),
        "prompts/specialists.v1.json": as_json(
            lqe_specialists.contract(dict.fromkeys(lqe_specialists.ROLES), strict_schema)["prompts"]
        ),
        "prompts/editorial.v1.json": as_json(
            {"version": 1, "instruction": EDITORIAL_INSTRUCTION, "defaults": PROMPTS}
        ),
    }
    schemas = {
        **{cls.__name__: cls for cls in LQE_MODELS.values()},
        "assertions": Extraction,
        "continuity": ContinuityReport,
        "style": Report,
        "span_continuity": SpanContinuityReport,
        "span_style": SpanStyleReport,
        "book_audit": AuditReport,
        "chapter_audit": ChapterReport,
        "chapter_quality": ChapterQuality,
        "specialist": lqe_specialists.FocusReview,
        "series_outline": SeriesOutline,
        "anchor_disclosure_v4": DisclosureReviewV4,
    }
    for name, model in schemas.items():
        outputs[f"schemas/{name}.schema.json"] = as_json(strict_schema(model))
    stale = []
    for name, content in outputs.items():
        path = ROOT / name
        if args.check:
            if not path.exists() or path.read_text(encoding="utf-8") != content:
                stale.append(name)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8", newline="\n")
    if stale:
        raise SystemExit("Regenerate contracts: " + ", ".join(stale))


if __name__ == "__main__":
    main()
