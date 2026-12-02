import logging
import time
from sqlalchemy import select
from .db import SessionLocal
from .jobs import Run,execute,log
from .providers import Connection,configured,now,sync_one

def dispatch():
    jobs=[]
    with SessionLocal.begin() as db:
        for r in db.scalars(select(Run).where(Run.status.in_(["running","pause_requested","cancel_requested"]),
                                              Run.lease<now()).with_for_update(skip_locked=True)):
            r.status,r.error,r.fence="unknown_remote_outcome","Прервана связь с исполнителем",r.fence+1
            log(db,r)
        for r in db.scalars(select(Run).where(Run.status=="queued",Run.due<=now()).order_by(Run.created_at)
                                           .limit(16).with_for_update(skip_locked=True)):
            jobs.append(r.id)
            r.due=now()+30
    for id in jobs:
        execute.apply_async(args=[id],retry=False)

def main():
    from concurrent.futures import ThreadPoolExecutor
    configured()
    with ThreadPoolExecutor(max_workers=2) as pool:
        active={}
        while True:
            try:
                dispatch()
                active={id:f for id,f in active.items() if not f.done()}
                with SessionLocal() as db:
                    ids=list(db.scalars(select(Connection.id).where(Connection.enabled,Connection.due<=now()).limit(20)))
                for id in ids:
                    if id not in active and len(active)<2:
                        active[id]=pool.submit(sync_one,id)
            except Exception as exc:
                logging.error("Dispatcher iteration failed (%s)",type(exc).__name__)
            time.sleep(3)

if __name__=="__main__":
    main()

