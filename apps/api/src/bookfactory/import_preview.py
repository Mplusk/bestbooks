"""Inspect a manuscript before committing any changes to its text."""

import asyncio
import os
import re
import sys
from collections import Counter
from pathlib import Path
from fastapi import HTTPException


async def read_docx(data):
    import subprocess

    def read():
        safe_env = {
            k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "LANG", "LC_ALL") if k in os.environ
        }
        try:
            result = subprocess.run(
                [sys.executable, "-I", str(Path(__file__).with_name("import_worker.py"))],
                input=data,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=120,
                env=safe_env,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except subprocess.TimeoutExpired as exc:
            raise HTTPException(422, "Превышено время разбора DOCX") from exc
        if result.returncode:
            raise HTTPException(422, "DOCX не прошёл проверку формата, ресурсов или безопасности")
        return result.stdout.decode("utf-8")

    return await asyncio.to_thread(read)


def inspect_text(text):
    lines = text.splitlines()
    headings = [
        {"line": i, "title": line[:250]}
        for i, line in enumerate(lines, 1)
        if re.match(
            r"^\s*(?:#{1,4}\s+|(?:глава|часть|chapter|part)\s+(?:\d+|[IVXL]+)\b)", line, re.I
        )
    ]
    counts = Counter(p.strip() for p in text.split("\n\n") if len(p.strip()) >= 50)
    duplicates = sum(n - 1 for n in counts.values() if n > 1)
    ru = len(re.findall(r"[А-Яа-яЁё]", text[:50000]))
    en = len(re.findall(r"[A-Za-z]", text[:50000]))
    names = Counter(re.findall(r"(?<![.!?]\s)\b[А-ЯЁ][а-яё]{2,}\b", text[:75000]))
    candidates = [name for name, count in names.most_common(50) if count >= 3]
    return {
        "headings": headings[:500],
        "duplicate_paragraphs": duplicates,
        "language_guess": "ru" if ru > en else "en" if en else "unknown",
        "possible_names": candidates[:12],
    }
