"""Chapter limits use immutable scene ancestry on the working branch."""

from sqlalchemy import select

from . import literature as lit
from .branches import BranchHead, get_branch, main_branch
from .lqe_edits import distance, policy, words


def chain(db, scene_id, revision_id):
    rows = {}
    while True:
        rev = db.get(lit.Revision, revision_id)
        if not rev or rev.scene_id != scene_id or rev.id in rows:
            raise ValueError("Не удалось подтвердить историю главы")
        if rows and not rev.text.strip():
            break  # Initial generation from a blank scene costs no edit round.
        rows[rev.id] = rev
        if rev.source not in {"ai", "reviewed_edit"} or not rev.parent_id:
            break
        revision_id = rev.parent_id
    return list(rows.values())


def measure(db, run, candidate=None):
    """Preview an additional edit, or recheck the already staged head under lock."""
    from .campaigns import Chapter, ChapterScene

    chapter_id = db.scalar(
        select(ChapterScene.chapter_id).where(ChapterScene.scene_id == run.scene_id)
    )
    if not chapter_id:
        return None
    chapter = db.get(Chapter, chapter_id)
    if not chapter or chapter.project_id != run.project_id:
        raise ValueError("Не удалось подтвердить главу проекта")
    bid = run.source.get("branch_id")
    branch = (
        get_branch(db, run.project_id, bid, writable=True)
        if bid
        else main_branch(db, run.project_id)
    )
    members = db.scalars(
        select(ChapterScene.scene_id)
        .where(ChapterScene.chapter_id == chapter_id)
        .order_by(ChapterScene.order, ChapterScene.scene_id)
    ).all()
    preview = candidate is not None
    rounds = int(preview)
    initial = previous = changed = step = 0
    sources = []
    for sid in members:
        scene = db.get(lit.Scene, sid, populate_existing=True)
        head = db.get(BranchHead, (branch.id, sid), populate_existing=True)
        if (
            not scene
            or scene.project_id != run.project_id
            or scene.book_id != chapter.book_id
            or not head
            or not head.draft_revision_id
            or (branch.is_main and scene.revision_id != head.draft_revision_id)
            or (
                sid == run.scene_id
                and head.draft_revision_id != run.source["scene_revision_id"]
            )
        ):
            raise ValueError("Не удалось подтвердить версии всех сцен главы в ветке")
        rows = chain(db, sid, head.draft_revision_id)
        rounds += sum(row.source == "ai" for row in rows[:-1])
        sources.append({"scene_id": sid, "baseline": rows[-1].id, "head": rows[0].id})
        first = words(rows[-1].text)
        old = new = words(rows[0].text)
        if sid == run.scene_id:
            if preview:
                new = words(candidate)
            elif len(rows) > 1 and rows[0].source == "ai":
                old = words(rows[1].text)
            else:
                raise ValueError("Не найдена предыдущая версия автоматической правки")
            step = distance(old, new)
        previous += len(old)
        initial += len(first)
        if first != new:
            changed += distance(first, new)
    if not initial or not previous or run.scene_id not in members:
        raise ValueError("Недостаточно текста для проверки главы")
    values = policy(run)
    limits = {
        "rounds": values.get("repair_rounds", 3),
        "step_percent": values.get("lqe_step_percent", 15),
        "cumulative_percent": values.get("lqe_total_percent", 30),
    }
    result = {
        "chapter_id": chapter_id,
        "branch_id": branch.id,
        "sources": sources,
        "rounds": rounds,
        "step_percent": 100 * step / previous,
        "cumulative_percent": 100 * changed / initial,
        "limits": limits,
        "reasons": [],
    }
    for key, label, unit in (
        ("rounds", "число автоматических правок", ""),
        ("step_percent", "доля изменений за шаг", "%"),
        ("cumulative_percent", "изменения относительно исходника", "%"),
    ):
        if result[key] > limits[key]:
            result["reasons"].append(
                f"Глава «{chapter.title}», {label} {result[key]:.4g}{unit} "
                f"превышает лимит {limits[key]}{unit}. Нужна авторская редактура."
            )
    return result
