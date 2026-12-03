"""Descriptive signals only. No authorship probability or automatic rewriting."""

import math
import re
from collections import Counter
from statistics import mean, pstdev

from sqlalchemy import JSON, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class Diagnostic(Base):
    __tablename__ = "literary_diagnostics"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    book_id: Mapped[str] = mapped_column(ForeignKey("literature_books.id"), index=True)
    checked_at: Mapped[str] = mapped_column(String(48))
    report: Mapped[dict] = mapped_column(JSON)


def signals(text, stats):
    words = re.findall(r"[^\W\d_]+", text.casefold())
    pairs = Counter(zip(words, words[1:]))
    preceding = Counter(words[:-1])
    # Empirical conditional entropy is biased down on small samples.
    repeated = sum(n for n in preceding.values() if n > 1)
    entropy = None
    if len(words) >= 100 and repeated >= 30:
        entropy = round(
            sum(n * math.log2(preceding[a] / n) for (a, _), n in pairs.items())
            / (len(words) - 1),
            4,
        )
    sizes = [len(line.split()) for line in text.splitlines() if line.strip()]
    markers = {}
    for kind, terms in {
        "formal": "в рамках|данный|данная|данное|в целях|в соответствии с|осуществлять|посредством",
        "explanatory": "иными словами|это означает|другими словами|дело в том, что|таким образом|следовательно",
    }.items():
        hits = list(re.finditer(r"\b(?:" + terms + r")\b", text, re.I))
        markers[kind] = dict(
            count=len(hits),
            examples=[
                dict(quote=m.group(), start=m.start(), end=m.end()) for m in hits[:20]
            ],
        )
    return dict(
        service="BookFactory",
        version="ru-origin-1",
        status="COMPLETE" if words else "NOT_RUN",
        conditional_entropy_bits=entropy,
        repeated_context_words=repeated,
        paragraph_length_cv=pstdev(sizes) / mean(sizes) if len(sizes) > 1 else None,
        syntax=stats.get("morphology", {"status": "UNAVAILABLE"}),
        burstiness=stats["burstiness"],
        markers=markers,
        limitations=[
            "Энтропия соседних слов описывает только этот образец и зависит от объёма. Для коротких выборок показатель скрыт.",
            "Морфологические последовательности приблизительны. Маркеры пояснений и формальности требуют чтения в контексте.",
            "Эти признаки не определяют происхождение текста и не используются при выставлении оценки.",
        ],
    )
