"""Descriptive LQE statistics and evidence-based scores. Neither grants publication."""

import re
from collections import Counter
from functools import lru_cache
from hashlib import sha256
from statistics import mean, median, pstdev
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field

Criterion = Literal[
    "narrative",
    "style",
    "vocabulary",
    "dialogue",
    "emotion",
    "cliches",
    "plot",
    "characters",
    "originality",
    "audience",
]
Severity = Literal["INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL"]
KEYS = get_args(Criterion)
DEFAULT_WEIGHTS = dict(zip(KEYS, (12, 12, 7, 10, 10, 8, 16, 12, 7, 6), strict=True))
DEFAULT_THRESHOLDS = dict(
    zip(KEYS, (85, 85, 80, 85, 85, 85, 95, 90, 85, 95), strict=True)
)
DEDUCTIONS = {"INFO": 0, "LOW": 2, "MEDIUM": 7, "HIGH": 20, "CRITICAL": 100}
LEVELS = (
    (95, "Отличное качество"),
    (90, "Высокое качество"),
    (85, "Хорошее качество"),
    (80, "Допустимое качество"),
    (70, "Требуется редактура"),
    (50, "Существенные проблемы"),
    (0, "Неудовлетворительное качество"),
)


class Finding(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True)
    criterion: Criterion
    severity: Severity
    quote: str = Field(min_length=1)
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    explanation: str = Field(min_length=1)
    recommendation: str = Field(min_length=1)


def _valid_score(value):
    return type(value) is int and 0 <= value <= 100


def validate_thresholds(thresholds):
    if (
        not isinstance(thresholds, dict)
        or set(thresholds) != set(KEYS)
        or not all(_valid_score(v) for v in thresholds.values())
    ):
        raise ValueError("Нужны десять целых значений от 0 до 100")
    return {k: thresholds[k] for k in KEYS}


def validate_weights(weights):
    result = validate_thresholds(weights)
    if not sum(result.values()):
        raise ValueError("Сумма весов должна быть положительной")
    return result


def weighted_score(scores, weights=DEFAULT_WEIGHTS):
    """None is reserved for reviewed, explicitly inapplicable criteria."""
    weights = validate_weights(weights)
    if (
        not isinstance(scores, dict)
        or set(scores) != set(KEYS)
        or any(v is not None and not _valid_score(v) for v in scores.values())
    ):
        raise ValueError("Ожидаются оценки по всем десяти критериям")
    active = [k for k in KEYS if scores[k] is not None]
    denominator = sum(weights[k] for k in active)
    if not denominator:
        raise ValueError("Нет применимых критериев с положительным весом")
    return sum(weights[k] * scores[k] for k in active) / denominator


def score_text(
    text,
    findings,
    not_applicable=None,
    weights=DEFAULT_WEIGHTS,
    thresholds=DEFAULT_THRESHOLDS,
    minimum=90,
):
    """Score a completed review. The caller verifies coverage and reviewer identity."""
    weights = validate_weights(weights)
    thresholds = validate_thresholds(thresholds)
    na = {} if not_applicable is None else not_applicable
    if (
        not isinstance(na, dict)
        or set(na) - set(KEYS)
        or any(not isinstance(v, str) or not v.strip() for v in na.values())
    ):
        raise ValueError("Укажите причину неприменимости каждого исключённого критерия")
    if not _valid_score(minimum) or not isinstance(text, str) or not text.strip():
        raise ValueError("Проверьте текст и минимальный итоговый балл")
    if findings is None or not isinstance(findings, (tuple, list)):
        raise ValueError("Нужен список замечаний")
    scores = {k: None if k in na else 100 for k in KEYS}
    blockers, evidence, seen = [], [], set()
    for item in findings:
        f = Finding.model_validate(
            item.model_dump() if isinstance(item, BaseModel) else item
        )
        key = f.criterion, f.start, f.end, f.explanation.strip()
        if (
            key in seen
            or f.criterion in na
            or not f.quote.strip()
            or not f.explanation.strip()
            or not f.recommendation.strip()
            or f.end > len(text)
            or text[f.start : f.end] != f.quote
        ):
            raise ValueError(
                "Замечание повторяется, не обосновано или не соответствует тексту"
            )
        seen.add(key)
        digest = sha256(f.quote.encode()).hexdigest()
        if "quote_sha256" in f.model_extra and f.model_extra["quote_sha256"] != digest:
            raise ValueError("Контрольная сумма цитаты не совпадает")
        penalty = DEDUCTIONS[f.severity]
        scores[f.criterion] = max(0, scores[f.criterion] - penalty)
        evidence.append({**f.model_dump(), "quote_sha256": digest, "penalty": penalty})
        if f.severity in ("HIGH", "CRITICAL"):
            blockers.append(f"{f.severity}:{f.criterion}:{f.start}")
    total = weighted_score(scores, weights)
    blockers.extend(
        k for k in KEYS if scores[k] is not None and scores[k] < thresholds[k]
    )
    if total < minimum:
        blockers.append("total")
    denominator = sum(weights[k] for k in KEYS if k not in na)
    return {
        "rubric": "lqe-deductions-v1",
        "scores": scores,
        "total": total,
        "level": next(label for floor, label in LEVELS if total >= floor),
        "effective_weights": {
            k: 0 if k in na else weights[k] / denominator for k in KEYS
        },
        "blockers": blockers,
        "evidence": evidence,
        "weights": weights,
        "thresholds": thresholds,
        "minimum": minimum,
        "not_applicable": na,
        "text_sha256": sha256(text.encode()).hexdigest(),
        "status_by_criterion": {
            k: "NOT_APPLICABLE" if k in na else "SCORED" for k in KEYS
        },
    }


_WORD = re.compile(r"[^\W\d_]+(?:[-’'][^\W\d_]+)*")
_SENTENCE = re.compile(r"[^.!?…\r\n]+[.!?…]*")
_VOWEL = re.compile("[аеёиоуыэюя]")
_LIMIT = 30


def _top(counter, minimum=1):
    return {k: n for k, n in counter.most_common(_LIMIT) if n >= minimum}


def _mattr(words, size):
    if not words:
        return None
    counts = Counter(words[:size])
    total = len(counts)
    for i in range(size, len(words)):
        old = words[i - size]
        counts[old] -= 1
        if not counts[old]:
            del counts[old]
        counts[words[i]] += 1
        total += len(counts)
    return total / (len(words) - size + 1) / size


@lru_cache(maxsize=1)
def _morph():
    try:
        import pymorphy3

        return pymorphy3.MorphAnalyzer(lang="ru")
    except (ImportError, OSError, ValueError):
        return None


def _morphology(sentences):
    analyzer = _morph()
    if analyzer is None:
        return {
            "status": "UNAVAILABLE",
            "reason": "Нужен pymorphy3 со словарём русского языка",
        }

    @lru_cache(maxsize=8192)
    def parse(word):
        best = analyzer.parse(word)[0]
        return best.normal_form, best.tag.POS or "UNKNOWN"

    lemmas, pos, patterns = Counter(), Counter(), Counter()
    for sentence in sentences:
        tags = []
        for word in sentence:
            lemma, tag = parse(word)
            lemmas[lemma] += 1
            pos[tag] += 1
            tags.append(tag)
        patterns[" ".join(tags)] += 1
    return {
        "status": "ESTIMATE",
        "method": "pymorphy3_ru_first_parse",
        "lemmas": _top(lemmas),
        "parts_of_speech": dict(pos),
        "adverbs": pos["ADVB"],
        "repeated_pos_patterns": _top(patterns, 2),
    }


def analyze_text(text: str) -> dict:
    """Bound frequency output. Counts are observations, never automatic deductions."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    sentences, questions, exclamations = [], 0, 0
    for match in _SENTENCE.finditer(text):
        sentence = match.group()
        tokens = _WORD.findall(sentence.casefold())
        if tokens:
            sentences.append(tokens)
            questions += "?" in sentence
            exclamations += "!" in sentence
    words = [w for sent in sentences for w in sent]
    lengths = [len(sent) for sent in sentences]
    window = min(len(words), 50)
    avg = mean(lengths) if lengths else None
    sd = pstdev(lengths) if lengths else None
    dialogue = [line for line in lines if line.startswith(("—", "–", "«", "- "))]
    spoken = sum(len(_WORD.findall(line)) for line in dialogue)
    repeated = {}
    for n in range(2, 6):
        counts = Counter(
            " ".join(s[i : i + n]) for s in sentences for i in range(len(s) - n + 1)
        )
        repeated[str(n)] = _top(counts, 2)
    russian = words and all(re.fullmatch("[а-яё’'-]+", w) for w in words)
    syllables = sum(len(_VOWEL.findall(w)) for w in words) if russian else None
    return {
        "method": "lqe-descriptive-v1",
        "frequency_limit": _LIMIT,
        "words": len(words),
        "sentences": len(lengths),
        "paragraphs": len(lines),
        "mean_sentence_words": avg,
        "median_sentence_words": median(lengths) if lengths else None,
        "sentence_sd": sd,
        "sentence_length_histogram": {str(k): v for k, v in Counter(lengths).items()},
        "burstiness": (sd - avg) / (sd + avg) if len(lengths) > 1 else None,
        "questions": questions,
        "exclamations": exclamations,
        "dialogue_paragraphs": len(dialogue),
        "dialogue_line_word_fraction": spoken / len(words) if words else None,
        "word_frequency": _top(Counter(words)),
        "unique_words": len(set(words)),
        "mattr": _mattr(words, window),
        "mattr_window": window,
        "repeated_openings": _top(Counter(s[0] for s in sentences), 2),
        "repeated_bigrams_at_start": _top(
            Counter(" ".join(s[:2]) for s in sentences if len(s) > 1), 2
        ),
        "repeated_ngrams": repeated,
        "russian_flesch_estimate": 206.835 - 1.3 * avg - 60.1 * syllables / len(words)
        if russian
        else None,
        "morphology": _morphology(sentences)
        if russian
        else {"status": "UNAVAILABLE", "reason": "Нужен русский текст"},
        "not_checked": ["perplexity", "spelling", "punctuation", "epithets", "syntax"],
    }
