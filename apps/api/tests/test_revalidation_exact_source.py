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
    monkeypatch.setattr(revalidation, '_routing_is_current', lambda *_: True)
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
        monkeypatch.setattr(revalidation, '_routing_is_current', lambda *_: True)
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


def test_small_edit_to_other_scene_with_no_visible_facts_preserves_identical_input(site, monkeypatch):
    """Only exact input equality is reused, not semantic equivalence of the edit."""
    from bookfactory import branches
    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P + '/projects', json={'title': 'Мир'}).json()['id']
    book = client.post(P + f'/projects/{project}/books', json={'title': 'Книга'}).json()['id']
    first = client.post(P + f'/projects/{project}/books/{book}/scenes', json={'title': 'Первая', 'text': 'Утро.'}).json()
    second_text='Письмо лежало на столе. ' + 'x'*100
    second = client.post(P + f'/projects/{project}/books/{book}/scenes', json={'title': 'Вторая', 'text': second_text}).json()
    with factory.begin() as db:
        branch=branches.main_branch(db, project)
        for item in (first,second):
            row=db.get(literature.Scene,item['id']);row.accepted_revision_id=row.revision_id
            db.get(branches.BranchHead,(branch.id,row.id)).accepted_revision_id=row.revision_id
        db.flush()
        source=jobs.scene_context(db,project,first['id'])
        db.add(literature.Validation(id='synthetic-prior',project_id=project,scene_id=first['id'],
            revision_id=first['revision_id'],status='PASS',issues=[],coverage={'source_manifest_hash':literature.manifest_hash(source)}))
    updated=client.put(P+f'/projects/{project}/scenes/{second["id"]}',json={'text':second_text[:-1]+'y',
        'expected_revision_id':second['revision_id']})
    assert updated.status_code==200
    with factory.begin() as db:
        branch=branches.main_branch(db,project);other=db.get(literature.Scene,second['id'])
        other.accepted_revision_id=other.revision_id
        db.get(branches.BranchHead,(branch.id,other.id)).accepted_revision_id=other.revision_id
        new_report=literature.Validation(id='synthetic-new',project_id=project,scene_id=other.id,
            revision_id=other.revision_id,status='PASS',issues=[],coverage={})
        db.add(new_report);db.flush()
        commit=branches.CanonCommit(id='synthetic-edit',project_id=project,branch_id=branch.id,scene_id=other.id,
            revision_id=other.revision_id,validation_id=new_report.id,snapshot={},fact_ids=[])
        db.add(commit);branch.canon_head_id=commit.id;db.flush()
        assert jobs.scene_context(db,project,first['id'])==source
        run=SimpleNamespace(kind='review',project_id=project,scene_id=first['id'],source=deepcopy(source))
        monkeypatch.setattr(semantic_diff_guard,'_review',lambda *_:(run,{}))
        monkeypatch.setattr(revalidation,'_routing_is_current',lambda *_:True)
        revalidation.enqueue_snapshot_change(db,project,'commit:synthetic-edit','canon_commit')
        pending=db.scalars(select(revalidation.Revalidation)).all()
        assert [row.scene_id for row in pending]==[other.id]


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


def test_frozen_routing_and_settings_must_match_current(monkeypatch):
    """All values are synthetic: no provider or network is contacted."""
    from bookfactory import capabilities, providers, settings, voice_signals
    roles = jobs.PIPELINES['review']
    configured = {role:{'connection_id':role, 'model':role, 'family':'f', 'fallbacks':[]} for role in roles}
    profile = {'version': 1, 'preset':'custom', 'sources':{role:'workspace' for role in roles}, 'bindings':configured}
    configuration = {'prompts':{'writer':'one'}, 'policies':{}, 'limits':{}}
    frozen = {role:{**data, 'provider':'ollama', 'credential_generation':1, 'input_limit':100,
        'shared_window':None, 'capability_revision':None, 'catalog_output_limit':100,
        'resolved_model':role} for role,data in configured.items()}
    run = SimpleNamespace(kind='review', instructions='', routing={'version':1, 'preset':'custom',
        'sources':profile['sources'], 'bindings':frozen, 'sequence':roles, 'configuration':deepcopy(configuration),
        'software_version':'development'})
    scene = SimpleNamespace(id='s',book_id='b')
    monkeypatch.setenv('APP_VERSION','development')
    monkeypatch.setattr(providers,'effective',lambda *_:profile)
    monkeypatch.setattr(providers,'lock_model_catalogs',lambda *_:None,raising=False)
    monkeypatch.setattr(settings,'snapshot',lambda *_:configuration)
    connection=SimpleNamespace(provider='ollama',generation=1,id='c')
    monkeypatch.setattr(providers,'get_binding',lambda _db,target:(connection,SimpleNamespace(model=target['model'],input_limit=100,output_limit=100,probes={'resolved/f':target['model']}),'f'))
    monkeypatch.setattr(providers,'require_operation',lambda *_:None)
    monkeypatch.setattr(capabilities,'manual',lambda *_:None)
    monkeypatch.setattr(voice_signals,'accepted_reference',lambda *_:None)
    monkeypatch.setattr(voice_signals,'build_review_voice_context',lambda *_:None)
    from contextlib import nullcontext
    class DB:
        no_autoflush = nullcontext()
        dirty = new = deleted = ()
        def get_bind(self): return SimpleNamespace(dialect=SimpleNamespace(name='sqlite'))
        def scalar(self, *_): return object()
    db=DB()
    assert revalidation._routing_is_current(db,'p',scene,run,{})
    configuration['prompts']['writer']='changed'
    assert not revalidation._routing_is_current(db,'p',scene,run,{})
    configuration['prompts']['writer']='one'
    profile['bindings']['extractor']['model']='different'
    assert not revalidation._routing_is_current(db,'p',scene,run,{})
    profile['bindings']['extractor']['model']='extractor'
    connection.generation=2
    assert not revalidation._routing_is_current(db,'p',scene,run,{})
    connection.generation=1
    class BusyConfig(DB):
        def get_bind(self): return SimpleNamespace(dialect=SimpleNamespace(name='postgresql'))
        def scalar(self, *_): return False
    assert not revalidation._routing_is_current(BusyConfig(),'p',scene,run,{})
    class BusyCatalog(DB):
        def scalar(self, *_): return None
    assert not revalidation._routing_is_current(BusyCatalog(),'p',scene,run,{})
    dirty_connection=providers.Connection(id='dirty',provider='ollama',name='x',secret='',generation=1,enabled=True)
    class DirtyDB(DB):
        dirty=(dirty_connection,)
    assert not revalidation._routing_is_current(DirtyDB(),'p',scene,run,{})
    assert dirty_connection.generation==1


def test_real_settings_and_model_records_allow_exact_match(site, monkeypatch):
    """Use actual settings, routing and context; no model is called."""
    from bookfactory import providers, settings
    client, mailbox, factory=site
    login(client,mailbox)
    project=client.post(P+'/projects',json={'title':'Мир'}).json()['id']
    book=client.post(P+f'/projects/{project}/books',json={'title':'Книга'}).json()['id']
    scene=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Сцена','text':'Утро.'}).json()
    monkeypatch.setenv('APP_VERSION','development')
    # The shared helper is deliberately a no-op on SQLite; production on
    # PostgreSQL uses the real row/advisory locks covered by the PG test.
    monkeypatch.setattr(providers,'lock_model_catalogs',lambda *_:None,raising=False)
    monkeypatch.setattr(providers,'require_operation',lambda *_:None)
    with factory.begin() as db:
        conn=providers.Connection(id='synthetic-connection',provider='ollama',name='test',secret='',enabled=True,generation=1)
        db.add(conn);db.flush()
        targets={role:{'connection_id':conn.id,'model':role,'family':'chatCompletions','fallbacks':[]}
                 for role in jobs.PIPELINES['review']}
        for role in targets:
            db.add(providers.Catalog(connection_id=conn.id,model=role,name=role,raw={},methods=[],state='available',
                input_limit=100,output_limit=100,probes={'resolved/chatCompletions':role}))
        db.add(providers.Profile(scope='workspace',preset='custom',bindings=targets));db.flush()
        row=db.get(literature.Scene,scene['id']); source=jobs.scene_context(db,project,row.id)
        profile=providers.effective(db,project,book)
        frozen={role:{**target,'provider':'ollama','credential_generation':1,'input_limit':100,'shared_window':None,
            'capability_revision':None,'catalog_output_limit':100,'resolved_model':role} for role,target in targets.items()}
        run=SimpleNamespace(kind='review',instructions='',routing={**profile,'bindings':frozen,
            'sequence':jobs.PIPELINES['review'],'configuration':settings.snapshot(db),'software_version':'development'})
        assert revalidation._routing_is_current(db,project,row,run,source)
        db.add(providers.Profile(scope='workspace',preset='custom',bindings={**targets,'extractor':{**targets['extractor'],'model':'new'}}));db.flush()
        assert not revalidation._routing_is_current(db,project,row,run,source)
