"""Scoped retrieval must not expose future or foreign-layer anchored prose."""

import os

from sqlalchemy.orm import Session

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import assertion_anchors, branches, literature, retrieval, semantic


def test_scoped_retrieval_excludes_whole_unsafe_revision(isolated_engine):
    with Session(isolated_engine, expire_on_commit=False) as db:
        project = literature.create_project(literature.ProjectCreate(title="Мир"), db)["id"]
        book = literature.create_book(project, literature.BookCreate(title="Книга"), db)["id"]
        unsafe = literature.create_scene(project, book, literature.SceneCreate(
            title="Будущее", text="Ключ лежал. Позже ключ открыл дверь."
        ), db)
        safe = literature.create_scene(project, book, literature.SceneCreate(
            title="Прошлое", text="Ключ лежал рядом с домом."
        ), db)
        main = branches.main_branch(db, project)
        for item in (unsafe, safe):
            head = db.get(branches.BranchHead, (main.id, item['id']))
            head.accepted_revision_id = item['revision_id']
            db.add(semantic.SceneScope(project_id=project, scene_id=item['id'], at=10,
                                       reading_order=1, calendar_id='story', layer='reality'))
        facts = literature.save_ai_extractions(db, project, unsafe['id'], unsafe['revision_id'], [{
            'subject': 'ключ', 'predicate': 'opened', 'value': 'дверь',
            'quote': 'Позже ключ открыл дверь.', 'modality': 'narrated_observation',
            'holder': None, 'basis_event_id': None,
        }])
        fact = db.get(literature.Fact, facts['ids'][0])
        revision = db.get(literature.Revision, unsafe['revision_id'])
        anchor = assertion_anchors.AssertionTimeAnchor(
            project_id=project, scene_id=unsafe['id'], revision_id=revision.id, fact_id=fact.id,
            fingerprint=assertion_anchors.assertion_fingerprint(fact, revision),
            at=30, calendar_id='story', layer='reality', justification='Позже', version=1,
        )
        db.add(anchor)
        # A later extraction can create a new accepted fact with the same
        # evidence fingerprint while the anchor still points to the old proposal.
        repeated = literature.save_ai_extractions(db, project, unsafe['id'], unsafe['revision_id'], [{
            'subject': 'ключ', 'predicate': 'opened', 'value': 'дверь',
            'quote': 'Позже ключ открыл дверь.', 'modality': 'narrated_observation',
            'holder': None, 'basis_event_id': None,
        }])
        db.get(literature.Fact, repeated['ids'][0]).status = 'accepted'
        db.commit()
        other = branches.create_branch(project, branches.CreateBranch(title='Другая'), db)['id']

        def find(branch, clock, **kwargs):
            return retrieval.matched(db, project, branch, 'Ключ', clock=clock, reader=2, **kwargs)

        # Filtering must happen in SQL before LIMIT; an unsafe match cannot
        # consume the only slot and suppress an otherwise safe scene.
        limited = retrieval.matched(db, project, main.id, 'Ключ', limit=1, clock=20, reader=2)
        assert [x['scene_id'] for x in limited] == [safe['id']]
        assert {x['scene_id'] for x in find(main.id, 30)} == {safe['id'], unsafe['id']}
        assert [x['scene_id'] for x in find(other, 40)] == [safe['id']]
        # Unscoped search is owner-facing and can still search all accepted text.
        assert {x['scene_id'] for x in retrieval.matched(db, project, main.id, 'Ключ')} == {
            safe['id'], unsafe['id']
        }
        anchor.calendar_id = 'different-calendar'
        db.commit()
        assert [x['scene_id'] for x in find(main.id, 40)] == [safe['id']]
        anchor.calendar_id = 'story'
        anchor.layer = 'dream'
        db.commit()
        assert [x['scene_id'] for x in find(main.id, 40)] == [safe['id']]
        anchor.layer = 'reality'
        missing = literature.save_ai_extractions(db, project, unsafe['id'], unsafe['revision_id'], [{
            'subject': 'ключ', 'predicate': 'location', 'value': 'рядом',
            'quote': 'Ключ лежал.', 'modality': 'narrated_observation',
            'holder': None, 'basis_event_id': None,
        }])
        missing_fact = db.get(literature.Fact, missing['ids'][0])
        missing_fact.status = 'accepted'
        db.commit()
        assert [x['scene_id'] for x in find(main.id, 40)] == [safe['id']]
        # Even a decorative observation may describe a later event in the
        # returned prose, so an uncovered one still hides the entire scene.
        missing_fact.predicate = 'decorative_detail'
        db.commit()
        assert [x['scene_id'] for x in find(main.id, 40)] == [safe['id']]
        missing_fact.status = 'superseded'
        db.commit()
        assert {x['scene_id'] for x in find(main.id, 40)} == {safe['id'], unsafe['id']}
        # A damaged original anchor proof cannot be used to expose the scene.
        fact.quote_sha256 = '0' * 64
        db.commit()
        assert [x['scene_id'] for x in find(main.id, 40)] == [safe['id']]
