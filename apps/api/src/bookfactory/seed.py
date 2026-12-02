"""Explicit demo seed; never executed on import or startup."""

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
    path = (
        Path(configured)
        if configured
        else Path(__file__).resolve().parents[4] / "fixtures" / "demo" / "series.json"
    )
    return SeedSeries.model_validate_json(path.read_bytes())


def seed_demo(db: Session, data: SeedSeries) -> list[str]:
    from .campaigns import Chapter, ChapterScene
    from .semantic import Entity, SceneScope, WorldEvent

    p = Project(id=uid(), title=data.title, description=data.description, status="active")
    db.add(p)
    db.flush()
    all_scenes = []
    for book_index, book in enumerate(data.books):
        b = Book(
            id=uid(),
            project_id=p.id,
            title=book.title,
            description=book.description,
            order=book_index,
        )
        db.add(b)
        db.flush()
        chapter = None
        for scene_index, item in enumerate(book.scenes):
            if scene_index % 2 == 0:
                chapter = Chapter(
                    id=uid(),
                    project_id=p.id,
                    book_id=b.id,
                    title=f"Глава {scene_index // 2 + 1}",
                    order=scene_index // 2,
                )
                db.add(chapter)
                db.flush()
            s = Scene(id=uid(), project_id=p.id, book_id=b.id, title=item.title, order=scene_index)
            r = Revision(
                id=uid(), scene_id=s.id, text=item.text, sha256=digest(item.text), source="import"
            )
            s.revision_id = r.id
            db.add(s)
            db.flush()
            db.add(r)
            db.add(ChapterScene(chapter_id=chapter.id, scene_id=s.id, order=scene_index % 2))
            all_scenes.append(s)
    facts = [
        ("Мир", "правило", "Сверхъестественные способности отсутствуют"),
        ("Лина", "роль", "следователь"),
        ("Марк", "роль", "реставратор"),
        ("Нора", "роль", "телеграфист"),
        ("Ключ", "свойство", "уникальный стеклянный ключ"),
    ]
    for subject, predicate, value in facts:
        db.add(
            Fact(
                project_id=p.id,
                subject=subject,
                predicate=predicate,
                value=value,
                source_type="author_declaration",
                status="proposal",
            )
        )
    entities = {}
    for name, kind, description in [
        ("Лина", "character", "следователь"),
        ("Марк", "character", "реставратор"),
        ("Нора", "character", "телеграфист"),
        ("Стеклянный ключ", "item", "уникальный ключ"),
        ("Список судов", "thread", "сквозной поиск документов"),
    ]:
        entity = Entity(id=uid(), project_id=p.id, name=name, kind=kind, description=description)
        db.add(entity)
        entities[name] = entity
    db.flush()
    events = [
        (
            "Стеклянный ключ",
            "holder",
            "Марк",
            1,
            None,
            "Марк вынул из жестяной коробки стеклянный ключ.",
        ),
        ("Стеклянный ключ", "holder", "Нора", 2, None, "Марк попросил Нору взять ключ"),
        ("Стеклянный ключ", "knows", "существование ключа", 2, "Нора", "впервые показал ей ключ"),
        ("Стеклянный ключ", "holder", "неизвестно", 4, None, "Конверт и стеклянный ключ исчезли."),
        (
            "Марк",
            "health",
            "перелом правого предплечья",
            4,
            None,
            "врач позднее подтвердил перелом правого предплечья",
        ),
        (
            "Стеклянный ключ",
            "knows",
            "существование ключа",
            4,
            "Лина",
            "Лина впервые узнала о существовании ключа",
        ),
        ("Стеклянный ключ", "holder", "Марк", 6, None, "Нора вернула ключ Марку"),
        (
            "Стеклянный ключ",
            "holder",
            "архив",
            12,
            None,
            "Нора расписалась в приёме, а архивист убрал его в отдельный футляр",
        ),
        ("Список судов", "opened", "поиск продолжается", 1, None, "дело о пропавших реестрах"),
    ]
    for entity_name, predicate, value, at, holder, source in events:
        db.add(
            WorldEvent(
                project_id=p.id,
                entity_id=entities[entity_name].id,
                predicate=predicate,
                value=value,
                at=at,
                reading_order=at,
                layer="reality",
                holder_id=entities[holder].id if holder else None,
                source=source,
                basis_id=None,
            )
        )
    for index, scene in enumerate(all_scenes, start=1):
        db.add(
            SceneScope(
                project_id=p.id,
                scene_id=scene.id,
                at=index,
                reading_order=index,
                layer="reality",
                pov_id=None,
                plan_id=None,
            )
        )
    db.flush()
    from .branches import main_branch

    main_branch(db, p.id)
    from .demo_inputs import enrich_demo

    enrich_demo(db, p.id, data)
    other = Project(
        id=uid(),
        title="Демонстрация изоляции: другой мир",
        description="Независимый мир с персонажем по имени Марк.",
        status="active",
    )
    db.add(other)
    db.flush()
    db.add(Entity(project_id=other.id, name="Марк", kind="character", description="картограф"))
    db.add(
        Fact(
            project_id=other.id,
            subject="Марк",
            predicate="роль",
            value="картограф",
            source_type="author_declaration",
            status="proposal",
        )
    )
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
