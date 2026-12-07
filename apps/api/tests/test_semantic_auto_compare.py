"""Semantic auto scheduling on isolated data. No provider is contacted."""
import copy
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4
import pytest
from sqlalchemy import select
from bookfactory import jobs, literature, semantic_auto_compare as auto, semantic_pair_tasks as pairs
from bookfactory.branches import Branch,BranchHead,CanonCommit
from bookfactory.campaigns import Chapter
from bookfactory.chapter_audits import ChapterAudit
from bookfactory.lqe_chapters import KIND
from test_private_workspace import site  # noqa:F401
from test_postgres_integration import postgres  # noqa:F401


def seed(factory):
    with factory.begin() as db:
        project=literature.Project(id=str(uuid4()),title='Synthetic project');db.add(project);db.flush()
        book=literature.Book(id=str(uuid4()),project_id=project.id,title='Synthetic book');db.add(book);db.flush()
        scene=literature.Scene(id=str(uuid4()),project_id=project.id,book_id=book.id,title='Synthetic scene');db.add(scene);db.flush()
        before=literature.Revision(id=str(uuid4()),scene_id=scene.id,text='A'*100,sha256=literature.digest('A'*100))
        after=literature.Revision(id=str(uuid4()),scene_id=scene.id,parent_id=before.id,text='A'*99+'B',sha256=literature.digest('A'*99+'B'))
        db.add_all([before,after]);db.flush();scene.accepted_revision_id=before.id;scene.revision_id=after.id
        branch=Branch(id=str(uuid4()),project_id=project.id,title='main',is_main=True,parent_snapshot={})
        db.add(branch);db.flush()
        db.add(BranchHead(branch_id=branch.id,scene_id=scene.id,draft_revision_id=after.id,accepted_revision_id=before.id))
        final_coverage={'kind':'final_validation','branch_id':None}
        old=literature.Validation(id=str(uuid4()),project_id=project.id,scene_id=scene.id,revision_id=before.id,status='PASS',coverage=final_coverage,issues=[])
        new=literature.Validation(id=str(uuid4()),project_id=project.id,scene_id=scene.id,revision_id=after.id,status='PASS',coverage=final_coverage,issues=[])
        db.add_all([old,new]);db.flush()
        commit=CanonCommit(id=str(uuid4()),project_id=project.id,branch_id=branch.id,scene_id=scene.id,
            revision_id=before.id,validation_id=old.id,snapshot={},fact_ids=[],literary_provenance_v=1)
        db.add(commit);db.flush();branch.canon_head_id=commit.id
        chapter=Chapter(id=str(uuid4()),project_id=project.id,book_id=book.id,title='Neighbor')
        db.add(chapter);db.flush()
        db.add(ChapterAudit(id=str(uuid4()),project_id=project.id,chapter_id=chapter.id,branch_id=branch.id,
            status='PASS',binding={},manifest={'kind':KIND,'canon_head_id':commit.id,'scenes':[{'scene_id':'different'}]},
            manifest_sha256='test',report={}))
        for role in ('continuity_reviewer','style_reviewer'):
            db.add(literature.Validation(id=str(uuid4()),project_id=project.id,scene_id=scene.id,
                revision_id=after.id,status='INCONCLUSIVE',coverage={'role':role,'branch_id':None},issues=[]))
        return {'project':project.id,'scene':scene.id,'before':before.id,'after':after.id,
                'old_report':old.id,'new_report':new.id,'branch':branch.id}


def test_selects_only_direct_small_revision_and_existing_neighbor(site,monkeypatch):
    _,_,factory=site; ids=seed(factory)
    _install_synthetic_routes(monkeypatch)
    monkeypatch.setattr(auto,'_potential_audit',lambda *_:True)
    with factory() as db:
        selected=auto._candidate(db,ids['scene'],ids['after'])
        assert selected and selected[2].before_report_id==ids['old_report'] and selected[2].after_report_id==ids['new_report']
        assert not db.new and not db.dirty and not db.deleted
    with factory.begin() as db:
        revision=db.get(literature.Revision,ids['after']);revision.text='Z'*100;revision.sha256=literature.digest(revision.text)
    with factory() as db: assert auto._candidate(db,ids['scene'],ids['after']) is None


@pytest.mark.parametrize('status',['PASS','FAIL','INCONCLUSIVE'])
def test_candidate_rejects_competing_reports_and_unknown_pair(site,status,monkeypatch):
    _,_,factory=site; ids=seed(factory)
    _install_synthetic_routes(monkeypatch)
    with factory() as db: assert auto._candidate(db,ids['scene'],ids['after']) is not None
    with factory.begin() as db:
        db.add(literature.Validation(id=str(uuid4()),project_id=ids['project'],scene_id=ids['scene'],
            revision_id=ids['after'],status=status,coverage={'kind':'final_validation','branch_id':None},issues=[]))
    with factory() as db: assert auto._candidate(db,ids['scene'],ids['after']) is None
    with factory.begin() as db:
        for row in db.scalars(select(literature.Validation).where(literature.Validation.revision_id==ids['after'])):
            if row.id!=ids['new_report']: db.delete(row)
        body={'before_revision_id':ids['before'],'after_revision_id':ids['after']}
        db.add(pairs.SemanticPairTask(id=str(uuid4()),project_id=ids['project'],scene_id=ids['scene'],
            request_key='manual',body_hash='synthetic',snapshot={'project_id':ids['project'],'scene_id':ids['scene'],**body},
            routes={},configuration={},attempts=[],result=None,status='unknown_remote_outcome',error='unknown',created_at=1,due=0,lease=0,fence=1))
    with factory() as db: assert auto._candidate(db,ids['scene'],ids['after']) is None


def test_candidate_needs_neighbor_and_unchanged_accepted_head(site):
    _,_,factory=site; ids=seed(factory)
    with factory.begin() as db:
        audit=db.scalar(select(ChapterAudit));audit.status='FAIL'
    with factory() as db: assert auto._candidate(db,ids['scene'],ids['after']) is None
    with factory.begin() as db:
        db.scalar(select(ChapterAudit)).status='PASS'
        db.get(BranchHead,(ids['branch'],ids['scene'])).accepted_revision_id=ids['after']
    with factory() as db: assert auto._candidate(db,ids['scene'],ids['after']) is None


def test_synthetic_neighbor_pass_is_not_provider_evidence(site):
    _,_,factory=site; ids=seed(factory)
    with factory() as db:
        scene=db.get(literature.Scene,ids['scene']);branch=db.get(Branch,ids['branch'])
        assert not auto._potential_audit(db,scene,branch)
        assert auto._candidate(db,ids['scene'],ids['after']) is None


def test_candidate_does_not_schedule_when_reviewed_facts_already_differ(site,monkeypatch):
    _,_,factory=site; ids=seed(factory)
    monkeypatch.setattr(auto,'_potential_audit',lambda *_:True)
    monkeypatch.setattr(pairs,'_source',lambda *_: (None,None,None,{
        'fact_review_source':{'method':'semantic-fact-assessments-v1'}}))
    with factory() as db:
        assert auto._candidate(db,ids['scene'],ids['after']) is None
        assert not db.new and not db.dirty


def test_revision_impact_shows_only_current_automatic_comparison_for_the_exact_pair(site, monkeypatch):
    from test_private_workspace import login
    from bookfactory.semantic_fact_review import NO_DIFF_METHOD

    client, mailbox, factory = site
    login(client, mailbox)
    ids = seed(factory)
    task_id = str(uuid4())
    snapshot = {'before_revision_id': ids['before'], 'after_revision_id': ids['after']}
    with factory.begin() as db:
        db.add(pairs.SemanticPairTask(id=task_id, project_id=ids['project'], scene_id=ids['scene'],
            request_key=auto.KEY_PREFIX + 'fixture', body_hash='synthetic',
            snapshot={**snapshot, 'project_id': ids['project'], 'scene_id': ids['scene']},
            routes={}, configuration={}, attempts=[], result=None, status='queued', created_at=1, due=0, lease=0, fence=0))
    item = {'agreement': 'no_difference_supported_by_two_models'}
    assessment = {'method': NO_DIFF_METHOD, 'items': [item]}
    result = {'method': 'semantic-fact-advisory-v1', 'assessment': assessment}
    view = {'status': 'succeeded', 'is_current': True, 'result': result}
    # Stub only the existing current-evidence verifier. The HTTP projection is
    # read-only and never treats test data as a receipt from a provider.
    monkeypatch.setattr(pairs, '_current_view', lambda db, row: view if row.id == task_id else None)
    path = f"/api/v1/projects/{ids['project']}/scenes/{ids['scene']}/revision-impact"
    response = client.get(path, params=snapshot)
    assert response.status_code == 200
    assert response.json()['automatic_comparison'] == 'no_difference_supported'
    assert response.json()['can_reuse_checks'] is False
    assert client.get(path, params={**snapshot, 'after_revision_id': ids['before']}).json()['automatic_comparison'] is None
    item['agreement'] = 'both_supported_unverified'
    assert client.get(path, params=snapshot).json()['automatic_comparison'] == 'unconfirmed'
    item['agreement'] = 'no_difference_supported_by_two_models'
    view['result'] = assessment
    assert client.get(path, params=snapshot).json()['automatic_comparison'] == 'unconfirmed'
    view['result'] = result
    view['is_current'] = False
    assert client.get(path, params=snapshot).json()['automatic_comparison'] == 'stale'
    with factory() as db:
        assert db.get(pairs.SemanticPairTask, task_id).status == 'queued'
        assert db.get(literature.Scene, ids['scene']).accepted_revision_id == ids['before']


def test_strict_five_percent_boundary_never_queues(site):
    _,_,factory=site; ids=seed(factory)
    with factory.begin() as db:
        revision=db.get(literature.Revision,ids['after'])
        revision.text='A'*95+'B'*5;revision.sha256=literature.digest(revision.text)
    with factory() as db: assert auto._candidate(db,ids['scene'],ids['after']) is None


def test_disabled_or_sqlite_never_queues(site,monkeypatch):
    _,_,factory=site; seed(factory)
    monkeypatch.setattr(auto,'ENABLED',False)
    monkeypatch.setattr(pairs,'start',lambda *_a,**_k:pytest.fail('Disabled scheduler must not create tasks'))
    with factory() as db: assert auto.tick(db) is None
    if factory.kw['bind'].dialect.name=='sqlite':
        monkeypatch.setattr(auto,'ENABLED',True);monkeypatch.setattr(pairs,'SEMANTIC_FACT_REVIEW_ENABLED',True)
        with factory() as db: assert auto.tick(db) is None


@pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'),reason='Requires disposable PostgreSQL')
def test_pg_fake_pass_reports_do_not_create_task(postgres,monkeypatch):
    """The real source verifier rejects fabricated PASS reports before any call."""
    from test_semantic_source_guard_postgres import install
    install(postgres,monkeypatch);ids=seed(postgres)
    monkeypatch.setattr(auto,'ENABLED',True);monkeypatch.setattr(pairs,'SEMANTIC_FACT_REVIEW_ENABLED',True)
    monkeypatch.setattr(auto,'_potential_audit',lambda *_:True)
    monkeypatch.setattr(jobs,'call',lambda *_a,**_k:pytest.fail('Unverified data must not reach a model'))
    with postgres() as db: auto.tick(db)
    with postgres() as db:
        assert not db.scalars(select(pairs.SemanticPairTask)).all()
        assert db.get(literature.Scene,ids['scene']).accepted_revision_id==ids['before']


def _install_synthetic_routes(monkeypatch):
    # Test-only shortcut for an otherwise fully verified neighboring audit;
    # it never attests that a provider or a real audit exists.
    monkeypatch.setattr(auto,'_potential_audit',lambda *_:True)
    monkeypatch.setattr(pairs,'_routes',lambda *_:{'continuity_reviewer':{'provider':'ollama','model':'synthetic-one'},
                                                   'style_reviewer':{'provider':'deepseek','model':'synthetic-two'}})
    def source(db,project,scene,before,after,branch,fact_reports=None):
        return db.get(literature.Scene,scene),db.get(literature.Revision,before),db.get(literature.Revision,after),{
            'project_id':project,'scene_id':scene,'before_revision_id':before,'after_revision_id':after,
            'branch_id':branch,'fact_review_source':{'method':'semantic-fact-no-difference-v1',
                'before_report_id':fact_reports[0],'after_report_id':fact_reports[1]},
            'fixture':'synthetic, never provider evidence'}
    monkeypatch.setattr(pairs,'_source',source)


@pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'),reason='Requires disposable PostgreSQL')
def test_pg_two_schedulers_queue_once_and_unknown_pair_never_replayed(postgres,monkeypatch):
    """Only source-building and routes are synthetic; PG guard/transactions are real."""
    from test_semantic_source_guard_postgres import install
    install(postgres,monkeypatch);ids=seed(postgres)
    monkeypatch.setattr(auto,'ENABLED',True);monkeypatch.setattr(pairs,'SEMANTIC_FACT_REVIEW_ENABLED',True)
    monkeypatch.setattr(jobs,'call',lambda *_a,**_k:pytest.fail('Scheduler must never call a model'))
    _install_synthetic_routes(monkeypatch)
    barrier=Barrier(2,timeout=10)
    def run():
        with postgres() as db:
            barrier.wait()
            return auto.tick(db)
    with ThreadPoolExecutor(max_workers=2) as pool:
        result=list(pool.map(lambda _i:run(),range(2)))
    with postgres() as db:
        rows=db.scalars(select(pairs.SemanticPairTask)).all()
        assert len(rows)==1 and rows[0].status=='queued' and rows[0].attempts==[]
        assert rows[0].request_key.startswith(auto.KEY_PREFIX)
        task_id=rows[0].id
    assert ids['scene'] in result
    with postgres.begin() as db:
        task=db.get(pairs.SemanticPairTask,task_id);task.status='unknown_remote_outcome';task.error='unknown'
    later=jobs.now()+auto.INTERVAL_SECONDS+1
    monkeypatch.setattr(jobs,'now',lambda:later)
    with postgres() as db: auto.tick(db)
    with postgres() as db:
        rows=db.scalars(select(pairs.SemanticPairTask)).all()
        assert len(rows)==1 and rows[0].status=='unknown_remote_outcome'
        assert db.get(literature.Scene,ids['scene']).accepted_revision_id==ids['before']


@pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'),reason='Requires disposable PostgreSQL')
def test_pg_global_rate_limit_and_active_queue(postgres,monkeypatch):
    from test_semantic_source_guard_postgres import install
    install(postgres,monkeypatch);seed(postgres);seed(postgres);seed(postgres)
    monkeypatch.setattr(auto,'ENABLED',True);monkeypatch.setattr(pairs,'SEMANTIC_FACT_REVIEW_ENABLED',True)
    monkeypatch.setattr(jobs,'call',lambda *_a,**_k:pytest.fail('No model call during scheduling'))
    _install_synthetic_routes(monkeypatch)
    clock=[1000000];monkeypatch.setattr(jobs,'now',lambda:clock[0])
    with postgres() as db: auto.tick(db)
    clock[0]+=61
    # A queued or running automatic task blocks a second one globally.
    with postgres() as db: auto.tick(db)
    with postgres.begin() as db:
        rows=db.scalars(select(pairs.SemanticPairTask)).all();assert len(rows)==1
        rows[0].status='failed'
    # After an old task is finished, creation is possible once per interval.
    with postgres() as db: auto.tick(db)
    with postgres() as db: assert len(db.scalars(select(pairs.SemanticPairTask)).all())==2
    with postgres.begin() as db:
        for row in db.scalars(select(pairs.SemanticPairTask)): row.status='failed'
    with postgres() as db: auto.tick(db)
    with postgres() as db: assert len(db.scalars(select(pairs.SemanticPairTask)).all())==2
    clock[0]+=61
    with postgres() as db: auto.tick(db)
    with postgres() as db: assert len(db.scalars(select(pairs.SemanticPairTask)).all())==3
