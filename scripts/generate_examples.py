import os, io, zipfile
from pathlib import Path

os.environ["DATABASE_URL"] = "sqlite://"
from sqlalchemy import create_engine, event
from sqlalchemy.pool import StaticPool
from sqlalchemy.orm import sessionmaker
from fastapi import FastAPI
from fastapi.testclient import TestClient
from bookfactory import main  # noqa: F401 - initialize project models and routes
from bookfactory.db import Base, get_db
from bookfactory.seed import load_fixture, seed_demo
from bookfactory.literature import router
from bookfactory.transfers import render_book
from docx import Document

fixture = load_fixture()
out = Path("test-results/examples")
out.mkdir(parents=True, exist_ok=True)
engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)


@event.listens_for(engine, "connect")
def fk(conn, rec):
    conn.execute("PRAGMA foreign_keys=ON")


Base.metadata.create_all(engine)
factory = sessionmaker(engine, expire_on_commit=False)
with factory.begin() as db:
    ids = seed_demo(db, fixture)
app = FastAPI()
app.include_router(router, prefix="/api/v1")


def db_override():
    with factory() as db:
        yield db


app.dependency_overrides[get_db] = db_override
with TestClient(app) as c:
    z = c.get("/api/v1/projects/" + ids[0] + "/archive-export")
    assert z.status_code == 200, z.text
    (out / "demo-project.zip").write_bytes(z.content)
    restored = c.post(
        "/api/v1/archives/import", files={"file": ("demo.zip", z.content, "application/zip")}
    )
    assert restored.status_code == 201, restored.text
    print("Restore:", restored.json()["content_hash_verified"])
for i, book in enumerate(fixture.model_dump()["books"], start=1):
    parts = [(s["title"], s["text"]) for s in book["scenes"]]
    for fmt in ("txt", "md", "docx", "epub"):
        raw = render_book(
            book["title"],
            parts,
            fmt,
            chapters=[f"Глава {j // 2 + 1}" if j % 2 == 0 else None for j in range(len(parts))],
        ).body
        (out / f"book-{i}.{fmt}").write_bytes(raw)
        if fmt == "docx":
            doc = Document(io.BytesIO(raw))
            paragraphs = [p.text for p in doc.paragraphs]
            headings = [p.text for p in doc.paragraphs if p.style.name == "Heading 2"]
            for title, text in parts:
                assert title in paragraphs and text.split("\n")[0] in paragraphs
            assert headings == [title for title, _ in parts]
            assert "Оглавление" in paragraphs
            assert [p.text for p in doc.paragraphs if p.style.name == "Heading 1"] == [
                "Оглавление",
                "Глава 1",
                "Глава 2",
                "Глава 3",
            ]
        if fmt == "epub":
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                assert (
                    z.infolist()[0].filename == "mimetype"
                    and z.infolist()[0].compress_type == zipfile.ZIP_STORED
                )
                nav = z.read("OEBPS/nav.xhtml").decode("utf-8")
                assert all(f"Глава {number}" in nav for number in (1, 2, 3))
                positions = [nav.index(title) for title, _ in parts]
                assert positions == sorted(positions)
                for j, (title, text) in enumerate(parts):
                    page = z.read(f"OEBPS/scene-{j}.xhtml").decode()
                    assert title in page and text[:50] in page
    print("Book", i, ": 6 scenes, TXT/MD/DOCX/EPUB verified")
print(out.resolve())
