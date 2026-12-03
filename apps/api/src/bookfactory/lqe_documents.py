"""Reader-facing LQE summary followed by the complete, versioned evidence."""

import json
import re
from fastapi import HTTPException

from .transfers import render_book


def summary(report):
    gate = report["publication"]
    label = {
        "READY": "Проверки допуска пройдены",
        "BLOCKED": "Есть препятствия к выпуску",
    }.get(gate["status"], "Готовность установить не удалось")
    unresolved = sum(item["current"] for item in report["unresolved"])
    lines = [
        report["title"],
        f"Отчёт сформирован {report['created_at']}",
        label,
        f"Незакрытых замечаний в текущих версиях основной ветки — {unresolved}.",
        *gate.get("blockers", []),
    ]
    if gate.get("reason"):
        lines.append(str(gate["reason"]))
    for scene in gate.get("scenes", []):
        score = scene.get("total")
        lines.append(
            f"{scene['title']} · {score if score is not None else 'нет итоговой оценки'}"
        )
        lines.extend(scene.get("blockers", []))
    lines.extend(gate.get("limitations", []))
    lines.extend(report["limitations"])
    yield "Готовность к публикации", "\n".join(lines)
    original = report.get("originality")
    lines = [
        "Локальный поиск · " + ("есть сохранённый отчёт" if original else "нет отчёта")
    ]
    if original:
        lines.append(
            "Версии книги совпадают."
            if original.get("same_book_revisions")
            else "Версии изменились."
        )
    for name, service in (
        ("GPTZero", report.get("external")),
        ("Text.ru", report.get("text_ru")),
    ):
        service = service or {}
        last = service.get("latest") or next(iter(service.get("history") or []), None)
        lines.append(
            name
            + " · "
            + (
                ("последняя запись · " + str(last.get("status", "без статуса")))
                if last
                else "нет отчёта"
            )
        )
        if last and last.get("reason"):
            lines.append(str(last["reason"]))
    lines.append("Сверьте версии и ограничения сервисов в подробных данных проверки.")
    yield "Диагностика оригинальности и происхождения", "\n".join(lines)

    for chapter in report["chapters"]:
        current = next((r for r in chapter.get("reports", []) if r["current"]), None)
        if current:
            quality = (current.get("report") or {}).get("quality", {})
            lines = [f"{current['status']} · {current['model']}"]
            if current.get("error"):
                lines.append(current["error"])
            if "total" in quality:
                lines.append(f"Оценка главы · {quality['total']} из 100")
                lines.extend(
                    f"{key} · {v if v is not None else 'не применимо'}"
                    for key, v in quality["scores"].items()
                )
                for issue in quality["evidence"]:
                    lines.extend(
                        [
                            f"«{issue['quote']}»",
                            issue["explanation"],
                            issue["recommendation"],
                        ]
                    )
        else:
            lines = [str(chapter.get("error") or "Нет актуальной оценки главы.")]
        yield "Глава · " + chapter["title"], "\n".join(lines)

    for row in report["runs"]:
        lines = [
            f"Проверка {row['id']} · {row['status']}",
            f"Версия {row['revision_id']}",
        ]
        if row.get("error"):
            lines.append(row["error"])
        for score in row["scores"]:
            lines.append(
                f"{score['model']} · {score['total']} из 100 · {score['revision_id']}"
            )
        for issue in row["issues"]:
            lines.extend(
                [
                    f"{issue['criterion']} · {issue['severity']} · {issue['status']}",
                    f"«{issue['quote']}»",
                    issue["explanation"],
                    issue["recommendation"],
                ]
            )
        for change in row["changes"]:
            for side, title in (("before", "До"), ("after", "После")):
                score = change[side + "_score"]
                lines.append(
                    title + " · " + (str(score["total"]) if score else "нет оценки")
                )
            for pair in change["fragments"]:
                lines.append(f"«{pair['original']}» → «{pair['replacement']}»")
            for review in change["regressions"]:
                lines.append("Проверка регрессии · " + review["status"])
                lines.extend(review.get("reasons", []))
            if not change["after"]:
                lines.append("Создание новой версии этой правкой не подтверждено.")
        for decision in row["decisions"]:
            lines.append(
                f"{decision['at']} · {decision['action']} · {decision['reason']}"
            )
        yield "Сцена · " + row["title"], "\n".join(lines)


def document(report, format):
    parts = list(summary(report))
    # Compact JSON avoids turning each scalar into a separate document paragraph.
    # Split by section so the evidence remains navigable in long books.
    for key, value in report.items():
        entries = value if key in {"runs", "chapters"} and value else [value]
        for index, entry in enumerate(entries, 1):
            parts.append(
                (
                    f"Данные проверки · {key} · {index}",
                    json.dumps(
                        entry, ensure_ascii=False, indent=1 if format == "pdf" else None
                    ),
                )
            )

    def clean(text):
        # DOCX and EPUB require XML-compatible characters. Retain controls as escapes.
        text = re.sub(
            r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]",
            lambda m: f"\\u{ord(m[0]):04x}",
            text,
        )
        if format == "pdf":
            # Allow wrapping long fingerprints within the narrow manuscript page.
            text = re.sub(r"(\S{32})(?=\S)", r"\1" + "\u200b", text)
        return text

    try:
        response = render_book(
            clean("Литературное качество · " + report["title"]),
            [(clean(k), clean(v)) for k, v in parts],
            format,
        )
    except OSError as exc:
        if format != "pdf":
            raise
        raise HTTPException(503, "PDF-рендерер недоступен") from exc
    del response.headers["X-BookFactory-Quality"]
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Content-Disposition"] = (
        f'attachment; filename="lqe-report.{format}"'
    )
    return response
