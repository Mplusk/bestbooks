"""Operator commands for a self-hosted BookFactory installation."""

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from sqlalchemy import delete, inspect, select, text

from . import main  # noqa: F401 - register every schema used by operator commands
from .auth import Credential
from .db import Base, SessionLocal
from .providers import Connection, configured, effective, get_binding, sync_one


def doctor():
    with SessionLocal() as db:
        db.execute(text("SELECT 1"))
        missing = sorted(set(Base.metadata.tables) - set(inspect(db.get_bind()).get_table_names()))
        damaged = 0
        checked = 0
        if "file_objects" not in missing:
            from .files import FileObject, storage_path

            for checksum, size in db.execute(select(FileObject.sha256, FileObject.size).distinct()):
                checked += 1
                try:
                    path = storage_path(checksum)
                    with path.open("rb") as file:
                        if (
                            path.stat().st_size != size
                            or hashlib.file_digest(file, "sha256").hexdigest() != checksum
                        ):
                            damaged += 1
                except (OSError, ValueError):
                    damaged += 1
        result = {
            "missing_tables": missing,
            "migrations": db.scalars(text("SELECT version_num FROM alembic_version")).all(),
            "owner": "maksim@kuchermg.ru",
            "smtp_configured": all(
                os.getenv(k) for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD")
            ),
            "master_key_configured": bool(os.getenv("APP_SECRET")),
            "blob_objects_checked": checked,
            "blob_objects_damaged": damaged,
            "model_connections": db.scalars(
                select(Connection.provider).where(Connection.enabled)
            ).all(),
        }
        print(json.dumps(result, ensure_ascii=False))
        return 1 if missing or damaged else 0


def test_live(mode):
    configured()
    report = {"at": datetime.now(timezone.utc).isoformat(), "mode": mode, "models": []}
    from . import jobs
    from .adapters import normalize_error
    from .permits import permit
    from .settings import snapshot

    with SessionLocal() as db:
        kinds = {"openai", "gemini"} if mode == "mixed" else {mode}
        if not kinds.issubset(
            set(db.scalars(select(Connection.provider).where(Connection.enabled)))
        ):
            report["status"] = "SKIPPED_NOT_CONFIGURED"
        else:
            profile = effective(db)
            configuration = snapshot(db)
            sequence = (
                "writer",
                "extractor",
                "continuity_reviewer",
                "style_reviewer",
                "editor",
                "extractor",
                "continuity_reviewer",
                "style_reviewer",
            )
            targets = {}
            for role in dict.fromkeys(sequence):
                binding = profile["bindings"].get(role)
                if not binding:
                    report["status"] = "SKIPPED_ROUTING_INCOMPLETE"
                    break
                try:
                    c, m, family = get_binding(db, binding)
                except Exception:
                    report["status"] = "SKIPPED_ROUTING_INCOMPATIBLE"
                    break
                if c.provider not in kinds:
                    report["status"] = "SKIPPED_ROUTING_INCOMPATIBLE"
                    break
                targets[role] = (
                    c,
                    {
                        **binding,
                        "family": family,
                        "input_limit": m.input_limit,
                        "catalog_output_limit": m.output_limit,
                        "output_limit": min(1024, binding.get("output_limit") or 1024),
                    },
                )
            if "status" not in report and mode == "mixed":
                authors = {targets[r][0].provider for r in ("writer", "editor")}
                reviewers = {
                    targets[r][0].provider
                    for r in ("extractor", "continuity_reviewer", "style_reviewer")
                }
                if authors & reviewers:
                    report["status"] = "SKIPPED_ROUTING_INCOMPATIBLE"
            if "status" not in report:
                source = {
                    "text": "Анна вошла в пустой архив.",
                    "canon": [],
                    "plan": "Анна кладёт чистую бумагу на стол.",
                    "style": "Короткая реалистическая сцена, до четырёх предложений, на русском языке.",
                }
                previous = []
                reviews = []
                try:
                    for role in sequence:
                        c, binding = targets[role]
                        with permit(configuration["limits"]["values"]["call_concurrency"]):
                            record = jobs.call(
                                binding,
                                c,
                                role,
                                source,
                                "Техническая проверка на синтетической сцене.",
                                reviews if role == "editor" else previous,
                                configuration,
                            )
                        report["models"].append(
                            {
                                k: record.get(k)
                                for k in (
                                    "role",
                                    "provider",
                                    "model",
                                    "actual_model",
                                    "response_id",
                                    "usage",
                                    "hops",
                                )
                            }
                        )
                        report["models"][-1]["family"] = binding["family"]
                        if role in {"writer", "editor"}:
                            if role == "writer":
                                source["text"] = record["output"]
                            elif record["output"]["edits"]:
                                from .lqe_edits import Edits, apply

                                issues = [f for review in reviews for f in review["findings"]
                                          if f["severity"] in {"major", "blocker"}]
                                source["text"] = apply(source["text"], Edits.model_validate(record["output"]).edits, issues, [])
                            previous, reviews = [], []
                        elif role == "extractor":
                            previous = [record["output"]]
                            if any(
                                not fact["quote"] or source["text"].count(fact["quote"]) != 1
                                for fact in record["output"]["facts"]
                            ):
                                raise jobs.ProviderError("invalid_extraction_evidence")
                        else:
                            reviews.append(record["output"])
                            if any(
                                not f["quote"] or source["text"].count(f["quote"]) != 1
                                for f in record["output"]["findings"]
                            ):
                                raise jobs.ProviderError("invalid_reviewer_evidence")
                    report["status"] = "NATIVE_EDITORIAL_SMOKE_PASSED"
                except Exception as exc:
                    report.update(status="FAILED", error=normalize_error(exc))
    print(json.dumps(report, ensure_ascii=False))
    return 1 if report["status"] == "FAILED" else 0


def run():
    parser = argparse.ArgumentParser(description="Служебные команды BookFactory")
    parser.add_argument(
        "command",
        choices=[
            "doctor",
            "seed-demo",
            "sync-models",
            "test-live",
            "revoke-sessions",
            "evals",
            "rewrap-provider-secrets",
            "attest-batch-worker-stopped",
            "attest-semantic-worker-stopped",
        ],
    )
    parser.add_argument("--provider", choices=["openai", "gemini", "mixed"], default="mixed")
    parser.add_argument('--task-id')
    parser.add_argument('--attestation')
    parser.add_argument('--confirm-all-workers-terminated', action='store_true')
    parser.add_argument(
        "--group",
        choices=["formal", "development", "holdout", "correct", "english"],
        default="formal",
    )
    args = parser.parse_args()
    if args.command == 'attest-semantic-worker-stopped':
        from .semantic_pair_tasks import attest_stopped_worker
        if not args.task_id or not args.attestation or not args.confirm_all_workers_terminated:
            parser.error('Укажите --task-id, --attestation и --confirm-all-workers-terminated')
        with SessionLocal.begin() as db:
            row=attest_stopped_worker(db,args.task_id,args.attestation,True)
            result={'task_id':row.task_id,'release_id':row.id,'outcome':'unknown_remote_outcome'}
        print(json.dumps(result,ensure_ascii=False))
        return 0
    if args.command == 'attest-batch-worker-stopped':
        from .batch_disclosure import attest_stopped_worker
        if not args.task_id or not args.attestation or not args.confirm_all_workers_terminated:
            parser.error('Укажите --task-id, --attestation и --confirm-all-workers-terminated')
        with SessionLocal.begin() as db:
            row = attest_stopped_worker(db,args.task_id,args.attestation,True)
            result = {'task_id':row.task_id,'release_id':row.id,'outcome':'unknown_remote_outcome'}
        print(json.dumps(result,ensure_ascii=False))
        return 0
    if args.command == "rewrap-provider-secrets":
        from .provider_keys import rewrap

        with SessionLocal.begin() as db:
            count = rewrap(db)
        print(json.dumps({"rewrapped_connections": count}))
        return 0
    if args.command == "evals":
        from .evaluation import formal, evaluate

        print(
            json.dumps(
                formal() if args.group == "formal" else evaluate(args.group), ensure_ascii=False
            )
        )
        return 0
    if args.command == "doctor":
        return doctor()
    if args.command == "test-live":
        return test_live(args.provider)
    if args.command == "sync-models":
        configured()
        with SessionLocal.begin() as db:
            rows = list(db.scalars(select(Connection).where(Connection.enabled).with_for_update()))
            for c in rows:
                c.due = 0
        for c in rows:
            sync_one(c.id)
        return 0
    if args.command == "seed-demo":
        from .seed import seed_demo, load_fixture

        with SessionLocal.begin() as db:
            ids = seed_demo(db, load_fixture())
        print(json.dumps({"project_ids": ids}))
    elif args.command == "revoke-sessions":
        with SessionLocal.begin() as db:
            db.execute(delete(Credential))
        print("Сессии и ссылки отозваны.")
    return 0


if __name__ == "__main__":
    sys.exit(run())
