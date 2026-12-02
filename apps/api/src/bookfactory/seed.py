"""Explicit demo seed; never executed on import or startup."""
import json
import os
from pathlib import Path

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .literature import Book, Fact, Project, Revision, Scene, digest, uid


class SeedScene(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    text: str = Field(min_length=1, max_length=25000)


class SeedBook(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: str = ""
    scenes: list[SeedScene] = Field(min_length=1, max_length=100)


class SeedSeries(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: str = ""
    books: list[SeedBook] = Field(min_length=1, max_length=10)


def load_fixture() -> SeedSeries:
    configured = os.getenv("BOOKFACTORY_DEMO_FIXTURE")
    path = Path(configured) if configured else Path(__file__).resolve().parents[4] / "fixtures" / "demo" / "series.json"
    return SeedSeries.model_validate_json(path.read_bytes())


def seed_demo(db: Session, data: SeedSeries) -> list[str]:
    p = Project(id=uid(), title=data.title, description=data.description, status="active")
    db.add(p); db.flush()
    for book_index, book in enumerate(data.books):
        b = Book(id=uid(), project_id=p.id, title=book.title, description=book.description, order=book_index)
        db.add(b); db.flush()
        for scene_index, item in enumerate(book.scenes):
            s = Scene(id=uid(), project_id=p.id, book_id=b.id, title=item.title, order=scene_index)
            r = Revision(id=uid(), scene_id=s.id, text=item.text, sha256=digest(item.text), source="import")
            s.revision_id = r.id
            db.add(s); db.flush(); db.add(r)
    facts = [("Мир", "правило", "Сверхъестественные способности отсутствуют"),
             ("Лина", "роль", "следователь"), ("Марк", "роль", "реставратор"),
             ("Нора", "роль", "телеграфист"), ("Ключ", "свойство", "уникальный стеклянный ключ")]
    for subject, predicate, value in facts:
        db.add(Fact(project_id=p.id, subject=subject, predicate=predicate, value=value,
                    source_type="author_declaration", status="proposal"))
    db.flush()
    from .branches import main_branch
    main_branch(db, p.id)
    other = Project(id=uid(), title="Демонстрация изоляции: другой мир", description="Независимый мир с персонажем по имени Марк.", status="active")
    db.add(other); db.flush()
    db.add(Fact(project_id=other.id, subject="Марк", predicate="роль", value="картограф", source_type="author_declaration", status="proposal"))
    db.flush()
    return [p.id, other.id]


def main():
    from .db import SessionLocal
    fixture = load_fixture()
    with SessionLocal.begin() as db:
        ids = seed_demo(db, fixture)
    print("Созданы демонстрационные проекты:", ", ".join(ids))


if __name__ == "__main__":
    main()
