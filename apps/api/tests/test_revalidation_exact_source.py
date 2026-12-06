"""Synthetic transport; verifier is replaced only to exercise scheduling policy."""
from copy import deepcopy
from types import SimpleNamespace

from sqlalchemy import select

from bookfactory import jobs, literature, revalidation, semantic_diff_guard
from test_private_workspace import site, login, P  # noqa: F401


def test_snapshot_revalidation_skips_only_exact_current_verified_source(site, monkeypatch):
    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P + '/projects', json={'title': 'Мир'}).json()['id']
    book = client.post(P + f'/projects/{project}/books', json={'title': 'Книга'}).json()['id']
    created = client.post(P + f'/projects/{project}/books/{book}/scenes', json={'title': 'Сцена', 'text': 'Текст'}).json()
    source = {'project_id': project, 'scene_id': created['id'], 'text': 'Текст', 'canon': ['unchanged']}
    state = {'source': source, 'verified': True}
    monkeypatch.setattr(jobs, 'scene_context', lambda *_: deepcopy(state['source']))
    monkeypatch.setattr(jobs, 'current_run_source', lambda db, run: deepcopy(state['source']))
    def verified(*_):
        if not state['verified']:
            raise ValueError('unverified_model')
        return SimpleNamespace(source=deepcopy(source)), {}
    monkeypatch.setattr(semantic_diff_guard, '_review', verified)
    with factory.begin() as db:
        scene = db.get(literature.Scene, created['id'])
        scene.accepted_revision_id = scene.revision_id
        db.add(literature.Validation(id='synthetic-report', project_id=project, scene_id=scene.id,
            revision_id=scene.revision_id, status='PASS', issues=[],
            coverage={'source_manifest_hash': literature.manifest_hash(source)}))
        db.flush()
        revalidation.enqueue_snapshot_change(db, project, 'alias:unrelated', 'alias')
        assert db.scalars(select(revalidation.Revalidation)).all() == []
        state['source'] = {**source, 'canon': ['changed']}
        revalidation.enqueue_snapshot_change(db, project, 'event:changed', 'world_event')
        assert len(db.scalars(select(revalidation.Revalidation)).all()) == 1
        state['source'] = source
        state['verified'] = False
        revalidation.enqueue_snapshot_change(db, project, 'alias:unverified', 'alias')
        assert len(db.scalars(select(revalidation.Revalidation)).all()) == 2
        assert scene.accepted_revision_id == created['revision_id']


def test_unverified_report_cannot_suppress_revalidation(site):
    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P + '/projects', json={'title': 'Мир'}).json()['id']
    book = client.post(P + f'/projects/{project}/books', json={'title': 'Книга'}).json()['id']
    created = client.post(P + f'/projects/{project}/books/{book}/scenes', json={'title': 'Сцена', 'text': 'Текст'}).json()
    with factory.begin() as db:
        scene = db.get(literature.Scene, created['id'])
        scene.accepted_revision_id = scene.revision_id
        current = jobs.scene_context(db, project, scene.id)
        db.add(literature.Validation(id='no-run-report', project_id=project, scene_id=scene.id,
            revision_id=scene.revision_id, status='PASS', issues=[],
            coverage={'source_manifest_hash': literature.manifest_hash(current)}))
        db.flush()
        revalidation.enqueue_snapshot_change(db, project, 'entity:synthetic', 'entity')
        assert len(db.scalars(select(revalidation.Revalidation)).all()) == 1


def test_real_source_unchanged_after_other_scene_accepted_without_facts(site, monkeypatch):
    """The scheduling and source builders are real; review verification is synthetic."""
    from bookfactory import branches
    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P + '/projects', json={'title': 'Мир'}).json()['id']
    book = client.post(P + f'/projects/{project}/books', json={'title': 'Книга'}).json()['id']
    first = client.post(P + f'/projects/{project}/books/{book}/scenes', json={'title': 'Первая', 'text': 'Утро.'}).json()
    second = client.post(P + f'/projects/{project}/books/{book}/scenes', json={'title': 'Вторая', 'text': 'День.'}).json()
    with factory.begin() as db:
        branch = branches.main_branch(db, project)
        scene = db.get(literature.Scene, first['id'])
        scene.accepted_revision_id = scene.revision_id
        db.get(branches.BranchHead, (branch.id, scene.id)).accepted_revision_id = scene.revision_id
        db.flush()
        source = jobs.scene_context(db, project, scene.id)
        old_report = literature.Validation(id='synthetic-first', project_id=project, scene_id=scene.id,
            revision_id=scene.revision_id, status='PASS', issues=[],
            coverage={'source_manifest_hash': literature.manifest_hash(source)})
        next_report = literature.Validation(id='synthetic-second', project_id=project, scene_id=second['id'],
            revision_id=second['revision_id'], status='PASS', issues=[], coverage={})
        db.add_all([old_report, next_report]); db.flush()
        other = db.get(literature.Scene, second['id'])
        other.accepted_revision_id = other.revision_id
        db.get(branches.BranchHead, (branch.id, other.id)).accepted_revision_id = other.revision_id
        commit = branches.CanonCommit(id='synthetic-empty', project_id=project, branch_id=branch.id,
            scene_id=other.id, revision_id=other.revision_id, validation_id=next_report.id, snapshot={}, fact_ids=[])
        db.add(commit); branch.canon_head_id = commit.id; db.flush()
        assert jobs.scene_context(db, project, scene.id) == source
        run = SimpleNamespace(kind='review', project_id=project, scene_id=scene.id, source=deepcopy(source))
        def verify(_db, _project, _scene, _revision, report_id):
            assert report_id == old_report.id
            return run, {}
        monkeypatch.setattr(semantic_diff_guard, '_review', verify)
        revalidation.enqueue_snapshot_change(db, project, 'commit:synthetic-empty', 'canon_commit')
        pending = db.scalars(select(revalidation.Revalidation)).all()
        assert [row.scene_id for row in pending] == [other.id]
        assert branch.canon_head_id == commit.id and scene.accepted_revision_id == first['revision_id']


def test_actual_revision_change_never_suppresses_revalidation(site):
    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P + '/projects', json={'title': 'Мир'}).json()['id']
    book = client.post(P + f'/projects/{project}/books', json={'title': 'Книга'}).json()['id']
    scene = client.post(P + f'/projects/{project}/books/{book}/scenes', json={'title': 'Сцена', 'text': 'Утро.'}).json()
    with factory.begin() as db:
        db.get(literature.Scene, scene['id']).accepted_revision_id = scene['revision_id']
    updated = client.put(P + f'/projects/{project}/scenes/{scene["id"]}',
        json={'text': 'Утром.', 'expected_revision_id': scene['revision_id']})
    assert updated.status_code == 200
    with factory.begin() as db:
        revalidation.enqueue_snapshot_change(db, project, 'revision:changed', 'entity')
        pending = db.scalars(select(revalidation.Revalidation)).all()
        assert len(pending) == 1 and pending[0].revision_id == scene['revision_id']


def test_production_identity_rejects_synthetic_and_google_routes():
    """No provider response is imitated or relabelled in this test."""
    from copy import deepcopy
    from pytest import raises
    source = {'project_id': 'p'}
    def run(provider):
        steps = [{'role': role, 'status': 'succeeded', 'target_revision_id': 'r', 'transport': 'test',
                  'source_manifest_hash': literature.manifest_hash(source), 'provider': provider,
                  'model': role, 'actual_model': role} for role in semantic_diff_guard.ROLES]
        return SimpleNamespace(source=source, steps=steps,
            routing={'bindings': {s['role']: {'provider':provider, 'model':s['model']} for s in steps}})
    for provider in ('ollama', 'gemini'):
        with raises(ValueError, match='unverified_model'):
            semantic_diff_guard._selected(deepcopy(run(provider)), 'r')
