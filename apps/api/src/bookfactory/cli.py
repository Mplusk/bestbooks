"""Operator commands for a self-hosted BookFactory installation."""
import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from sqlalchemy import delete, inspect, select, text

from . import main
from .auth import Credential
from .db import Base, SessionLocal
from .providers import Connection, adapter, configured, effective, get_binding, sync_one

def doctor():
    with SessionLocal() as db:
        db.execute(text("SELECT 1"))
        missing=sorted(set(Base.metadata.tables)-set(inspect(db.get_bind()).get_table_names()))
        damaged=0
        checked=0
        if "file_objects" not in missing:
            from .files import FileObject, storage_path
            for checksum,size in db.execute(select(FileObject.sha256,FileObject.size).distinct()):
                checked+=1
                try:
                    path=storage_path(checksum)
                    with path.open("rb") as file:
                        if path.stat().st_size != size or hashlib.file_digest(file,"sha256").hexdigest() != checksum:
                            damaged+=1
                except (OSError,ValueError):
                    damaged+=1
        result={"missing_tables":missing,"migrations":db.scalars(text("SELECT version_num FROM alembic_version")).all(),
                "owner":"maksim@kuchermg.ru","smtp_configured":all(os.getenv(k) for k in ("SMTP_HOST","SMTP_USER","SMTP_PASSWORD")),
                "master_key_configured":bool(os.getenv("APP_SECRET")),
                "blob_objects_checked":checked,"blob_objects_damaged":damaged,
                "model_connections":db.scalars(select(Connection.provider).where(Connection.enabled)).all()}
        print(json.dumps(result,ensure_ascii=False))
        return 1 if missing or damaged else 0

def test_live(mode):
    configured()
    report={"at":datetime.now(timezone.utc).isoformat(),"mode":mode,"models":[]}
    with SessionLocal() as db:
        kinds={"openai","gemini"} if mode=="mixed" else {mode}
        if not kinds.issubset(set(db.scalars(select(Connection.provider).where(Connection.enabled)))):
            report["status"]="SKIPPED_NOT_CONFIGURED"
        else:
            preset=effective(db)
            roles=["writer","extractor","continuity_reviewer","style_reviewer","editor"] if mode=="mixed" else ["writer"]
            for role in roles:
                binding=preset["bindings"].get(role)
                if not binding:
                    report["status"]="SKIPPED_ROUTING_INCOMPLETE"
                    break
                c,m,family=get_binding(db,binding)
                if c.provider not in kinds or (mode=="mixed" and c.provider!=("gemini" if role in {"extractor","continuity_reviewer","style_reviewer"} else "openai")):
                    report["status"]="SKIPPED_ROUTING_INCOMPATIBLE"
                    break
                report["models"].append(dict(role=role,provider=c.provider,model=m.model,family=family))
            if "status" not in report:
                source="Текст сцены: Анна вошла в пустой архив."
                for item in report["models"]:
                    binding=preset["bindings"][item["role"]]
                    c,_,_=get_binding(db,binding)
                    client=adapter(c)
                    try:
                        result=client.generate(item["model"],item["family"],
                            "Проверка подключения литературного редактора. Ответьте по-русски.",
                            source+"\nЗадача роли "+item["role"]+": добавьте одно короткое предложение.",256)
                        item["actual_model"]=result.model
                        item["response_id"]=result.response_id
                        source=result.text
                    finally:
                        client.close()
                report["status"]="NATIVE_TRANSPORT_PASSED"
    print(json.dumps(report,ensure_ascii=False))
    return 0

def run():
    parser=argparse.ArgumentParser(description="Служебные команды BookFactory")
    parser.add_argument("command",choices=["doctor","seed-demo","sync-models","test-live","revoke-sessions","evals"])
    parser.add_argument("--provider",choices=["openai","gemini","mixed"],default="mixed")
    parser.add_argument("--group",choices=["formal","development","holdout","correct","english"],default="formal")
    args=parser.parse_args()
    if args.command=="evals":
        from .evaluation import formal,evaluate
        print(json.dumps(formal() if args.group=="formal" else evaluate(args.group),ensure_ascii=False))
        return 0
    if args.command=="doctor":
        return doctor()
    if args.command=="test-live":
        return test_live(args.provider)
    if args.command=="sync-models":
        configured()
        with SessionLocal.begin() as db:
            rows=list(db.scalars(select(Connection).where(Connection.enabled).with_for_update()))
            for c in rows:
                c.due=0
        for c in rows:
            sync_one(c.id)
        return 0
    if args.command=="seed-demo":
        from .seed import seed_demo, load_fixture
        with SessionLocal.begin() as db:
            ids=seed_demo(db,load_fixture())
        print(json.dumps({"project_ids":ids}))
    elif args.command=="revoke-sessions":
        with SessionLocal.begin() as db:
            db.execute(delete(Credential))
        print("Сессии и ссылки отозваны.")
    return 0

if __name__=="__main__":
    sys.exit(run())

