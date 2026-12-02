"""Measure isolated author API latency. Requires an explicitly dedicated staging database."""

import concurrent.futures
import json
import math
import os
import time
from uuid import uuid4

import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from bookfactory import auth, literature, main
from bookfactory.branches import Branch, BranchHead
from bookfactory.db import Base, get_db
from bookfactory.auth import Credential, digest
from bookfactory.providers import uid
from bookfactory.retrieval import IndexBuild, Chunk


def p95(items):
    return round(sorted(items)[math.ceil(len(items) * 0.95) - 1] * 1000, 1)


def run():
    address = os.environ["BOOKFACTORY_TEST_POSTGRES"]
    admin = sa.create_engine(address)
    schema = "bf_perf_" + uuid4().hex
    with admin.begin() as conn:
        conn.execute(sa.schema.CreateSchema(schema))
    engine = sa.create_engine(
        address, connect_args={"options": "-csearch_path=" + schema + ",public"}, pool_size=8
    )
    factory = sessionmaker(engine, expire_on_commit=False)
    try:
        with engine.begin() as db:
            Base.metadata.create_all(db, checkfirst=False)
        with factory.begin() as db:
            p = literature.Project(
                id=uid(), title="Нагрузочная серия", description="Изолированное измерение"
            )
            db.add(p)
            db.flush()
            branch = Branch(id=uid(), project_id=p.id, title="Основная", is_main=True)
            db.add(branch)
            db.flush()
            build = IndexBuild(
                id=uid(),
                project_id=p.id,
                branch_id=branch.id,
                snapshot={},
                binding={},
                status="ready",
            )
            db.add(build)
            db.flush()
            scenes = []
            import hashlib

            for b in range(20):
                book = literature.Book(id=uid(), project_id=p.id, title="Том " + str(b), order=b)
                db.add(book)
                db.flush()
                headers = []
                revisions = []
                heads = []
                for i in range(50):
                    num = b * 50 + i
                    scene_id, rev = uid(), uid()
                    prose = (
                        ("слово архив корабль история письмо ключ полка лампа окно тетрадь ") * 299
                        + "утро наступило и смотритель увидел запись в журнале номер "
                        + str(num)
                    )
                    headers.append(
                        dict(
                            id=scene_id,
                            project_id=p.id,
                            book_id=book.id,
                            title="Сцена " + str(num),
                            order=i,
                            revision_id=rev,
                            accepted_revision_id=rev,
                        )
                    )
                    revisions.append(
                        dict(
                            id=rev,
                            scene_id=scene_id,
                            text=prose,
                            sha256=hashlib.sha256(prose.encode()).hexdigest(),
                            source="human",
                        )
                    )
                    heads.append(
                        dict(
                            branch_id=branch.id,
                            scene_id=scene_id,
                            accepted_revision_id=rev,
                            draft_revision_id=rev,
                        )
                    )
                    scenes.append((scene_id, rev))
                db.execute(sa.insert(literature.Scene), headers)
                db.execute(sa.insert(literature.Revision), revisions)
                db.execute(sa.insert(BranchHead), heads)
            for batch in range(20):
                db.execute(
                    sa.insert(literature.Fact),
                    [
                        dict(
                            id=uid(),
                            project_id=p.id,
                            subject=f"Карточка {i % 500}",
                            predicate="наблюдение",
                            value=f"номер {batch * 5000 + i}",
                            status="proposal",
                        )
                        for i in range(5000)
                    ],
                )
            for j in range(10):
                db.execute(
                    sa.insert(Chunk),
                    [
                        dict(
                            id=uid(),
                            build_id=build.id,
                            scene_id=scenes[i % 1000][0],
                            revision_id=scenes[i % 1000][1],
                            start_offset=j * 50 + i // 1000,
                            content="Короткий фрагмент из архива",
                        )
                        for i in range(5000)
                    ],
                )
            keys = [os.urandom(32).hex()[:43] for _ in range(5)]
            for key in keys:
                db.add(
                    Credential(
                        digest=digest(key),
                        purpose="session",
                        expires=int(time.time()) + 500,
                        touched=int(time.time()),
                    )
                )

        def db_session():
            with factory() as db:
                yield db

        main.app.dependency_overrides[get_db] = db_session

        def visitor(index):
            latency = {"read": [], "save": [], "fts": []}
            with TestClient(
                main.app,
                base_url="https://testserver",
                headers={"Origin": "https://testserver", "X-CSRF-Token": auth.csrf(keys[index])},
            ) as c:
                c.cookies.set(auth.COOKIE, keys[index], domain="testserver.local", path="/")
                s, rev = scenes[index]
                path = f"/api/v1/projects/{p.id}/scenes/{s}"
                for n in range(8):
                    start = time.perf_counter()
                    response = c.get(path)
                    response.raise_for_status()
                    latency["read"].append(time.perf_counter() - start)
                    value = response.json()
                    start = time.perf_counter()
                    response = c.put(
                        path,
                        json={
                            "expected_revision_id": value["revision_id"],
                            "text": value["text"] + ".",
                        },
                    )
                    response.raise_for_status()
                    latency["save"].append(time.perf_counter() - start)
                    start = time.perf_counter()
                    response = c.get(
                        f"/api/v1/projects/{p.id}/retrieval",
                        params={"q": "смотритель", "branch_id": branch.id},
                    )
                    response.raise_for_status()
                    latency["fts"].append(time.perf_counter() - start)
            return latency

        with concurrent.futures.ThreadPoolExecutor(5) as pool:
            timings = list(pool.map(visitor, range(5)))
        report = {
            "books": 20,
            "scenes": 1000,
            "words": 3000000,
            "facts": 100000,
            "chunks": 50000,
            "sessions": 5,
            "measurements_per_operation": 40,
            "transport": "in-process HTTP, staging PostgreSQL",
        }
        report["p95_ms"] = {kind: p95([t for v in timings for t in v[kind]]) for kind in timings[0]}
        return report
    finally:
        main.app.dependency_overrides.pop(get_db, None)
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(sa.schema.DropSchema(schema, cascade=True))
        admin.dispose()


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False))
