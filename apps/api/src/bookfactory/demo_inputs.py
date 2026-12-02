"""Curated inputs for the original demonstration manuscript; never run at startup."""

from sqlalchemy import select
from .literature import Book, PlanningDocument, Project, Revision, Scene, digest, now, uid
from .semantic import Entity, SceneScope, WorldEvent
from .style import StyleCard
from .providers import now as epoch

CONTRACTS = [
    ("Лина", "Дать Лине первое поручение в порту. Сохранить тайну ключа за пределами её знания."),
    (
        "Марк",
        "Показать передачу единственного стеклянного ключа от Марка Норе. Отделить передачу от права собственности.",
    ),
    (
        "Лина",
        "Проверить складскую опись со свидетелем. Оставить вывод о местонахождении бумаг открытым.",
    ),
    ("Нора", "Показать возвращение ключа Марку, падение и травму. Установить, кто видел передачу."),
    (
        "Лина",
        "Осмотреть лестницу и карман. Отделить доказательства потери от догадки о том, кто нашёл ключ.",
    ),
    (
        "Лина",
        "Проверить свидетельство посыльного и вернуть найденный ключ по прослеживаемой цепочке.",
    ),
    (
        "Лина",
        "Продолжить розыск по журналу отправления. Сопоставить время записей, сохраняя различие между гипотезой и фактом.",
    ),
    (
        "Нора",
        "Восстановить обстоятельства старого разговора. Выделить сомнения в воспоминании свидетеля.",
    ),
    (
        "Нора",
        "Проверить телеграмму и регистрационный номер. Зафиксировать происхождение сведений о ящике.",
    ),
    (
        "Марк",
        "Отграничить сон о двух ключах от бодрствования. Сохранить ограничение травмированной руки.",
    ),
    (
        "Лина",
        "Сопоставить имя с архивными образцами. Не выдавать вероятное чтение знака за уверенное.",
    ),
    (
        "Нора",
        "Установить назначение найденного списка и передать ключ на хранение. Отметить судьбу отсутствующего листа.",
    ),
]


def enrich_demo(db, project_id, fixture):
    project = db.get(Project, project_id)
    if not project or project.title != fixture.title:
        return False
    books = list(
        db.scalars(select(Book).where(Book.project_id == project_id).order_by(Book.order, Book.id))
    )
    if [b.title for b in books] != [b.title for b in fixture.books]:
        return False
    scenes = []
    for book, expected in zip(books, fixture.books):
        records = list(
            db.scalars(
                select(Scene)
                .where(Scene.project_id == project_id, Scene.book_id == book.id)
                .order_by(Scene.order, Scene.id)
            )
        )
        if len(records) != len(expected.scenes):
            return False
        for scene, original in zip(records, expected.scenes):
            revision = db.get(Revision, scene.revision_id)
            if (
                not revision
                or revision.sha256 != digest(original.text)
                or scene.title != original.title
            ):
                return False
        scenes.extend(records)
    if len(scenes) != len(CONTRACTS):
        return False
    entities = {
        e.name: e for e in db.scalars(select(Entity).where(Entity.project_id == project_id))
    }
    if set(name for name, _ in CONTRACTS) - set(entities):
        return False
    card = db.scalar(
        select(StyleCard).where(StyleCard.project_id == project_id, StyleCard.scope == "series")
    )
    if not card:
        db.add(
            StyleCard(
                project_id=project_id,
                scope="series",
                target_id=project_id,
                title="Голос северного порта",
                fields={
                    "language": "русский",
                    "tense": "прошедшее",
                    "person": "третье лицо",
                    "tone": "сдержанный, внимательный к деталям",
                    "pov": "одна точка зрения на сцену",
                    "preferred": "проверяемое наблюдение, материальные подробности",
                    "avoid": "всеведущие пояснения, выдуманное раскрытие тайны",
                },
                locks=["language"],
                samples=[],
                created_at=epoch(),
                approved_at=epoch(),
            )
        )
    for scene, (name, goal) in zip(scenes, CONTRACTS):
        frame = db.get(SceneScope, scene.id)
        if not frame:
            continue
        if not frame.pov_id:
            frame.pov_id = entities[name].id
        if not frame.plan_id:
            plan = PlanningDocument(
                id=uid(),
                project_id=project_id,
                kind="plan",
                title=scene.title,
                content=goal,
                sha256=digest(goal),
                approved_at=now(),
            )
            db.add(plan)
            db.flush()
            frame.plan_id = plan.id
    secret = entities.get("Существование стеклянного ключа")
    if not secret:
        secret = Entity(
            id=uid(),
            project_id=project_id,
            name="Существование стеклянного ключа",
            kind="secret",
            description="Знание о вещи отделено от права держать её.",
        )
        db.add(secret)
        db.flush()
        for predicate, at, holder in [
            ("revealed", 1, None),
            ("knows", 2, "Нора"),
            ("knows", 4, "Лина"),
        ]:
            db.add(
                WorldEvent(
                    project_id=project_id,
                    entity_id=secret.id,
                    predicate=predicate,
                    value="Стеклянный ключ существует",
                    at=at,
                    reading_order=at,
                    holder_id=entities[holder].id if holder else None,
                    layer="reality",
                    source="Демонстрационная рукопись · " + scenes[at - 1].title,
                )
            )
        db.add(
            WorldEvent(
                project_id=project_id,
                entity_id=entities["Стеклянный ключ"].id,
                predicate="lost",
                value="неизвестно",
                at=5,
                reading_order=5,
                layer="reality",
                source="Демонстрационная рукопись · " + scenes[4].title,
            )
        )
        db.add(
            WorldEvent(
                project_id=project_id,
                entity_id=entities["Марк"].id,
                predicate="belief",
                value="В архивной комнате два ключа",
                at=10,
                reading_order=10,
                layer="dream",
                holder_id=entities["Марк"].id,
                source="Демонстрационная рукопись · " + scenes[9].title,
            )
        )
    db.flush()
    return True
