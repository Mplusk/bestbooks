"""Offline human calibration and opt-in provider runs. No labels enter model inputs."""

import argparse
import json
import os
from collections import Counter, defaultdict
from hashlib import sha256
from itertools import combinations, product
from pathlib import Path
from statistics import mean
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator

from . import lqe_quality
from .lqe_metrics import KEYS, Criterion, Severity

Name = Annotated[str, Field(min_length=1, max_length=150)]
Hash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Score = Annotated[int, Field(ge=0, le=100)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=False)


def digest(obj):
    return sha256(
        json.dumps(
            obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()


class Case(Strict):
    id: Name
    split: Literal["development", "holdout"]
    genre: Name
    audience: Name
    context: str
    text: str = Field(min_length=1)

    def fingerprint(self):
        return digest(self.model_dump())

    def source(self):
        return {
            "text": self.text,
            "genre": self.genre,
            "audience": self.audience,
            "context": self.context,
        }


class Mark(Strict):
    criterion: Criterion
    severity: Severity
    quote: str = Field(min_length=1)
    explanation: str = Field(min_length=1)


class Decision(Strict):
    candidate_sha256: Hash
    accepted: bool
    worsened: bool


class Gold(Strict):
    case_id: Name
    fingerprint: Hash
    reviewer: Name
    human_review_confirmed: Literal[True]
    reviewed_at: Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]
    scores: dict[Criterion, Score | None]
    findings: list[Mark]
    decisions: list[Decision]

    @field_validator("human_review_confirmed", mode="before")
    @classmethod
    def require_confirmation(cls, value):
        if value is not True:
            raise ValueError("Нужна явная отметка о человеческой проверке")
        return value


class Observation(Strict):
    case_id: Name
    fingerprint: Hash
    run_id: Name
    provider: Name
    model: Name
    configuration: Hash
    transport: Literal["native", "test"]
    output: dict | None
    error: str | None


def require(condition):
    if not condition:
        raise ValueError("Проверьте идентификаторы, версии, полноту разметки и цитаты")


def template(case):
    return {
        "case_id": case.id,
        "fingerprint": case.fingerprint(),
        "reviewer": "",
        "human_review_confirmed": False,
        "reviewed_at": "",
        "scores": dict.fromkeys(KEYS),
        "findings": [],
        "decisions": [],
    }


def annotations(cases, rows):
    from datetime import date

    result = {}
    for item in rows:
        case = cases[item.case_id]
        date.fromisoformat(item.reviewed_at)
        require(
            item.case_id not in result
            and item.fingerprint == case.fingerprint()
            and item.reviewer.strip()
        )
        require(
            set(item.scores) == set(KEYS)
            and all(
                item.scores[k] is not None
                for k in KEYS
                if k not in {"dialogue", "emotion", "characters"}
            )
        )
        require(
            len({d.candidate_sha256 for d in item.decisions}) == len(item.decisions)
        )
        require(
            len({(m.criterion, m.quote) for m in item.findings}) == len(item.findings)
        )
        for mark in item.findings:
            require(
                mark.explanation.strip()
                and mark.quote.strip()
                and item.scores[mark.criterion] is not None
                and case.text.find(mark.quote) >= 0
                and case.text.find(mark.quote) == case.text.rfind(mark.quote)
            )
        result[item.case_id] = item
    return result


def matches(text, gold, pred):
    # One-to-one maximum matching. Prioritise critical references on ties.
    edges = []
    for g in gold:
        start = text.index(g.quote)
        end = start + len(g.quote)
        candidates = []
        for i, p in enumerate(pred):
            intersection = min(end, p["end"]) - max(start, p["start"])
            union = max(end, p["end"]) - min(start, p["start"])
            if g.criterion == p["criterion"] and 2 * intersection >= union:
                candidates.append((intersection / union, i))
        edges.append([i for _, i in sorted(candidates, reverse=True)])
    owners = {}

    def augment(g, seen):
        for i in edges[g]:
            if i in seen:
                continue
            seen.add(i)
            if i not in owners or augment(owners[i], seen):
                owners[i] = g
                return True
        return False

    for i in sorted(range(len(gold)), key=lambda i: gold[i].severity != "CRITICAL"):
        augment(i, set())
    return owners


def rate(a, b):
    return a / b if b else None


def avg(values):
    return mean(values) if values else None


def differences(left, right):
    return [
        abs(left[k] - right[k])
        for k in KEYS
        if left[k] is not None and right[k] is not None
    ]


def summarize(corpus, gold, observations, split):
    cases = {c.id: c for c in corpus}
    require(len(cases) == len(corpus) and len({c.text for c in corpus}) == len(corpus))
    labels = annotations(cases, gold)
    ids = {c.id for c in corpus if c.split == split}
    require(ids)
    seen = set()
    groups = defaultdict(list)
    for o in observations:
        require(
            o.run_id not in seen
            and o.fingerprint == cases[o.case_id].fingerprint()
            and (o.output is None) != (o.error is None)
        )
        seen.add(o.run_id)
        if o.case_id in ids:
            groups[(o.transport, o.configuration, o.provider, o.model)].append(o)
    decisions = [d for i in ids & labels.keys() for d in labels[i].decisions]
    report = {
        "split": split,
        "corpus_sha256": digest([c.model_dump() for c in corpus]),
        "cases": len(ids),
        "human_labels": len(ids & labels.keys()),
        "unlabelled": sorted(ids - labels.keys()),
        "label_source": "self_attested" if ids & labels.keys() else "absent",
        "edit_decisions": len(decisions),
        "author_acceptance_rate": rate(
            sum(d.accepted for d in decisions), len(decisions)
        ),
        "regression_rate": rate(sum(d.worsened for d in decisions), len(decisions)),
        "models": [],
        "agreement": [],
    }
    vectors = {}
    for key, rows in sorted(groups.items()):
        transport, config, provider, model = key
        vectors[key] = defaultdict(list)
        counts = Counter()
        errors = Counter()
        human_diffs = defaultdict(list)
        for o in rows:
            if o.error:
                errors["unavailable"] += 1
                continue
            try:
                scored = lqe_quality.assess(cases[o.case_id].text, o.output, {})
            except ValueError:
                errors["invalid_or_incomplete"] += 1
                continue
            scores = scored["scores"]
            vectors[key][o.case_id].append(scores)
            if o.case_id not in labels:
                continue
            g = labels[o.case_id]
            counts["labelled_runs"] += 1
            pred = scored["evidence"]
            matched = matches(cases[o.case_id].text, g.findings, pred)
            counts.update(
                predicted=len(pred),
                reference=len(g.findings),
                matched=len(matched),
                critical=sum(f.severity == "CRITICAL" for f in g.findings),
                critical_detected=sum(
                    g.findings[j].severity == "CRITICAL"
                    and pred[i]["severity"] == "CRITICAL"
                    for i, j in matched.items()
                ),
            )
            for k in KEYS:
                if scores[k] is not None and g.scores[k] is not None:
                    human_diffs[k].append(scores[k] - g.scores[k])
                elif scores[k] != g.scores[k]:
                    counts["applicability_disagreements"] += 1
        pairs = [
            (a, b) for runs in vectors[key].values() for a, b in combinations(runs, 2)
        ]
        missing = sorted(ids - vectors[key].keys())
        status = (
            "TEST_ONLY"
            if transport == "test"
            else "NO_HUMAN_LABELS"
            if not ids & labels.keys()
            else "PARTIAL"
            if errors or missing or ids - labels.keys()
            else "MEASURED"
        )
        report["models"].append(
            {
                "provider": provider,
                "model": model,
                "configuration": config,
                "transport": transport,
                "status": status,
                "attempts": len(rows),
                "failures": dict(errors),
                "missing_cases": missing,
                "counts": dict(counts),
                "precision": rate(counts["matched"], counts["predicted"]),
                "false_finding_rate": rate(
                    counts["predicted"] - counts["matched"], counts["predicted"]
                ),
                "recall": rate(counts["matched"], counts["reference"]),
                "missed_critical_rate": rate(
                    counts["critical"] - counts["critical_detected"], counts["critical"]
                ),
                "human_by_criterion": {
                    k: {
                        "n": len(human_diffs[k]),
                        "bias": avg(human_diffs[k]),
                        "mae": avg([abs(v) for v in human_diffs[k]]),
                    }
                    for k in KEYS
                },
                "repeat_pairs": len(pairs),
                "repeat_mae": avg([v for a, b in pairs for v in differences(a, b)]),
            }
        )
    for a, b in combinations(sorted(groups), 2):
        if a[:2] != b[:2]:
            continue
        common = sorted(vectors[a].keys() & vectors[b].keys())
        pairs = [p for i in common for p in product(vectors[a][i], vectors[b][i])]
        report["agreement"].append(
            {
                "transport": a[0],
                "configuration": a[1],
                "models": [a[2:], b[2:]],
                "common_cases": len(common),
                "pairs": len(pairs),
                "mae": avg([v for x, y in pairs for v in differences(x, y)]),
            }
        )
    return report


def collect(cases, role, project_id, repeats):
    from uuid import uuid4

    from . import jobs, providers, settings
    from .db import SessionLocal
    from .permits import permit

    with SessionLocal() as db:
        binding = providers.effective(db, project_id)["bindings"][role]
        conn, model, family = providers.get_binding(db, binding)
        providers.require_operation(conn, model, family, role, operation="structured")
        target = dict(
            binding,
            family=family,
            input_limit=model.input_limit,
            catalog_output_limit=model.output_limit,
        )
        config = settings.snapshot(db)
        for case in cases:
            for _ in range(repeats):
                row = {
                    "case_id": case.id,
                    "fingerprint": case.fingerprint(),
                    "run_id": str(uuid4()),
                    "provider": conn.provider,
                    "model": model.model,
                    "configuration": digest(config),
                    "transport": "native",
                    "output": None,
                    "error": None,
                }
                try:
                    with permit(config["limits"]["values"]["call_concurrency"]):
                        result = jobs.call(
                            target, conn, "quality", case.source(), "", [], config
                        )
                    row.update(
                        output=result["output"],
                        model=result.get("actual_model") or model.model,
                    )
                except Exception:  # noqa: BLE001 - provider SDK errors may contain private text
                    row["error"] = "provider_or_transport"
                yield Observation.model_validate(row).model_dump()


def default_corpus():
    if os.getenv("BOOKFACTORY_EVAL_DIR"):
        return Path(os.environ["BOOKFACTORY_EVAL_DIR"]) / "lqe-v1.json"
    return next(
        parent / "evals/lqe-v1.json"
        for parent in Path(__file__).resolve().parents
        if (parent / "evals/lqe-v1.json").is_file()
    )


def load(path, cls):
    def unique(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs))
        return result

    payload = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)
    return TypeAdapter(list[cls]).validate_python(payload)


def main():
    parser = argparse.ArgumentParser(
        description="Проверка качества LQE на размеченном корпусе"
    )
    parser.add_argument("--corpus", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("template")
    live = commands.add_parser("collect")
    live.add_argument("--send-to-provider", action="store_true", required=True)
    live.add_argument("--role", default="style_reviewer")
    live.add_argument("--project-id")
    live.add_argument("--repeat", type=int, choices=range(1, 6), default=1)
    live.add_argument("--split", choices=["development", "holdout"], required=True)
    report = commands.add_parser("report")
    report.add_argument("--labels", type=Path)
    report.add_argument("--runs", type=Path, nargs="+", required=True)
    report.add_argument("--split", choices=["development", "holdout"], required=True)
    args = parser.parse_args()
    try:
        cases = load(args.corpus or default_corpus(), Case)
        require(
            cases
            and len({c.id for c in cases}) == len(cases)
            and len({c.text for c in cases}) == len(cases)
        )
        if args.command == "template":
            result = [template(c) for c in cases]
        elif args.command == "collect":
            result = list(
                collect(
                    [c for c in cases if c.split == args.split],
                    args.role,
                    args.project_id,
                    args.repeat,
                )
            )
        else:
            result = summarize(
                cases,
                load(args.labels, Gold) if args.labels else [],
                [o for path in args.runs for o in load(path, Observation)],
                args.split,
            )
    except (ValueError, KeyError, OSError, StopIteration):
        parser.error(
            "Проверьте формат файлов, версии текстов, наличие разметки и настройки моделей"
        )
    print(json.dumps(result, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
