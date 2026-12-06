"""Inert archive handling; no provider identity is fabricated here."""
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from bookfactory import jobs, literature, semantic_diff_guard
from bookfactory.semantic_pair_tasks import SemanticPairTask
from test_restore_original_ids import client_for, post_archive


def test_missing_review_remains_stale_after_id_preserving_archive(tmp_path):
    source, source_engine = client_for(tmp_path / 'guard-source.db')
    target, target_engine = client_for(tmp_path / 'guard-target.db')
    source_factory = sessionmaker(source_engine, expire_on_commit=False)
    target_factory = sessionmaker(target_engine, expire_on_commit=False)
    try:
        project = source.post('/api/v1/projects', json={'title': 'Мир'}).json()['id']
        book = source.post(f'/api/v1/projects/{project}/books', json={'title': 'Книга'}).json()['id']
        text = 'Тим сохранил письмо. ' + 'x' * 100
        scene = source.post(f'/api/v1/projects/{project}/books/{book}/scenes',
                            json={'title': 'Сцена', 'text': text}).json()
        updated = source.put(f'/api/v1/projects/{project}/scenes/{scene["id"]}',
                             json={'text': text[:-1] + 'y', 'expected_revision_id': scene['revision_id']}).json()
        def assess(factory):
            with factory() as db:
                before = db.get(literature.Revision, scene['revision_id'])
                after = db.get(literature.Revision, updated['revision_id'])
                return semantic_diff_guard.assess(db, project, scene['id'], before, after,
                                                  'missing-before-report', 'missing-after-report')
        original = assess(source_factory)
        assert original['status'] == 'stale' and original['reason'] == 'review_missing_or_not_passed'
        archive = source.get(f'/api/v1/projects/{project}/archive-export?include_evidence=true')
        assert archive.status_code == 200, archive.text
        restored = post_archive(target, archive.content)
        assert restored.status_code == 201, restored.text
        assert assess(target_factory) == original
        with target_factory() as db:
            assert db.scalars(select(jobs.Run.id)).all() == []
            assert db.scalars(select(SemanticPairTask.id)).all() == []
    finally:
        source.close(); target.close(); source_engine.dispose(); target_engine.dispose()
