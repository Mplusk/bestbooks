"""Narrow HTTP path with synthetic review evidence, no provider calls."""
from copy import deepcopy
from types import SimpleNamespace
from sqlalchemy import select
from bookfactory import literature, branches, jobs, revalidation, semantic_diff_guard, lqe_independent
from test_private_workspace import site, login, P  # noqa:F401


def test_small_edit_accepts_without_replacing_facts_or_rechecking_unchanged_neighbor(site, monkeypatch, tmp_path):
    client, mailbox, factory=site
    login(client,mailbox)
    project=client.post(P+'/projects',json={'title':'Мир'}).json()['id']
    book=client.post(P+f'/projects/{project}/books',json={'title':'Книга'}).json()['id']
    first=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Первая','text':'Утро.'}).json()
    original='Письмо лежало на столе. '+'x'*100
    second=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Вторая','text':original}).json()
    with factory.begin() as db:
        branch=branches.main_branch(db,project)
        for item in (first,second):
            row=db.get(literature.Scene,item['id']);row.accepted_revision_id=row.revision_id
            db.get(branches.BranchHead,(branch.id,row.id)).accepted_revision_id=row.revision_id
        db.flush()
        source=jobs.scene_context(db,project,first['id'])
        old_report=literature.Validation(id='synthetic-prior',project_id=project,scene_id=first['id'],
            revision_id=first['revision_id'],status='PASS',issues=[],coverage={'source_manifest_hash':literature.manifest_hash(source)})
        baseline_report=literature.Validation(id='synthetic-baseline',project_id=project,scene_id=second['id'],
            revision_id=second['revision_id'],status='PASS',issues=[],coverage={})
        db.add_all([old_report,baseline_report]);db.flush()
        snapshot={item['id']:{'draft_revision_id':item['revision_id'],'accepted_revision_id':item['revision_id']}
                  for item in (first,second)}
        commit=branches.CanonCommit(id='synthetic-baseline-commit',project_id=project,branch_id=branch.id,
            scene_id=second['id'],revision_id=second['revision_id'],validation_id=baseline_report.id,snapshot=snapshot,fact_ids=[])
        db.add(commit);branch.canon_head_id=commit.id;db.flush()
    changed=client.put(P+f'/projects/{project}/scenes/{second["id"]}',json={'text':original[:-1]+'y',
        'expected_revision_id':second['revision_id']}).json()
    with factory.begin() as db:
        current=jobs.scene_context(db,project,second['id'])
        report=literature.Validation(id='synthetic-new',project_id=project,scene_id=second['id'],
            revision_id=changed['revision_id'],status='PASS',issues=[],coverage={
                'kind':'final_validation','branch_id':None,'not_run':[],'canon_fact_ids':[],
                'base_canon_head_id':'synthetic-baseline-commit','source_manifest_hash':literature.manifest_hash(current)})
        db.add(report)
    monkeypatch.setattr(literature,'require_current_scene_review_method',lambda *_:None)
    monkeypatch.setattr(lqe_independent,'require_latest_for_acceptance',lambda *_:None)
    run=SimpleNamespace(kind='review',project_id=project,scene_id=first['id'],source=deepcopy(source))
    monkeypatch.setattr(semantic_diff_guard,'_review',lambda *_:(run,{}))
    monkeypatch.setattr(revalidation,'_routing_is_current',lambda *_:True)
    response=client.post(P+f'/projects/{project}/scenes/{second["id"]}/accept',json={
        'expected_revision_id':changed['revision_id'],'check_id':'synthetic-new','expected_canon_head_id':'synthetic-baseline-commit'})
    assert response.status_code==200, response.text
    with factory() as db:
        pending=db.scalars(select(revalidation.Revalidation)).all()
        assert [row.scene_id for row in pending]==[second['id']]
        assert db.get(literature.Scene,first['id']).accepted_revision_id==first['revision_id']
        assert db.get(literature.Scene,second['id']).accepted_revision_id==changed['revision_id']
        assert db.scalars(select(literature.Fact)).all()==[]
        latest=db.get(branches.CanonCommit,branches.main_branch(db,project).canon_head_id)
        assert latest.fact_ids==[] and latest.revision_id==changed['revision_id']
    archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert archive.status_code==200, archive.text
    from sqlalchemy.orm import Session
    from test_restore_original_ids import client_for, post_archive
    restored,engine=client_for(tmp_path/'restored-small-edit.db')
    try:
        imported=post_archive(restored,archive.content)
        assert imported.status_code==201, imported.text
        with Session(engine) as db:
            assert db.get(literature.Scene,first['id']).accepted_revision_id==first['revision_id']
            assert db.get(literature.Scene,second['id']).accepted_revision_id==changed['revision_id']
            assert db.scalars(select(literature.Fact)).all()==[]
    finally:
        restored.close();engine.dispose()


def test_missing_old_fact_blocks_acceptance_and_preserves_canon(site, monkeypatch):
    client,mailbox,factory=site
    login(client,mailbox)
    project=client.post(P+'/projects',json={'title':'Мир'}).json()['id']
    book=client.post(P+f'/projects/{project}/books',json={'title':'Книга'}).json()['id']
    text='Письмо лежало на столе. '+'x'*100
    scene=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Сцена','text':text}).json()
    with factory.begin() as db:
        branch=branches.main_branch(db,project)
        row=db.get(literature.Scene,scene['id']);row.accepted_revision_id=row.revision_id
        db.get(branches.BranchHead,(branch.id,row.id)).accepted_revision_id=row.revision_id
        db.add(literature.Fact(id='existing-fact',project_id=project,source_revision_id=row.revision_id,
            subject='Письмо',predicate='location',value='стол',source_type='model_extraction',status='accepted',
            quote='Письмо лежало на столе.',modality='narrated_observation'))
    updated=client.put(P+f'/projects/{project}/scenes/{scene["id"]}',json={'text':text[:-1]+'y',
        'expected_revision_id':scene['revision_id']}).json()
    with factory.begin() as db:
        source=jobs.scene_context(db,project,scene['id'])
        db.add(literature.Validation(id='synthetic-incomplete',project_id=project,scene_id=scene['id'],
            revision_id=updated['revision_id'],status='PASS',issues=[],coverage={'kind':'final_validation',
                'branch_id':None,'not_run':[],'canon_fact_ids':[],'base_canon_head_id':None,
                'source_manifest_hash':literature.manifest_hash(source)}))
    monkeypatch.setattr(literature,'require_current_scene_review_method',lambda *_:None)
    monkeypatch.setattr(lqe_independent,'require_latest_for_acceptance',lambda *_:None)
    response=client.post(P+f'/projects/{project}/scenes/{scene["id"]}/accept',json={
        'expected_revision_id':updated['revision_id'],'check_id':'synthetic-incomplete','expected_canon_head_id':None})
    assert response.status_code==409
    assert 'Изменённые или удалённые факты' in response.json()['detail']
    with factory() as db:
        fact=db.get(literature.Fact,'existing-fact')
        assert fact.status=='accepted' and fact.source_revision_id==scene['revision_id']
        assert db.get(literature.Scene,scene['id']).accepted_revision_id==scene['revision_id']


def test_matching_proposal_cannot_replace_accepted_fact_without_portable_link(site, monkeypatch):
    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P+'/projects', json={'title': 'Мир'}).json()['id']
    book = client.post(P+f'/projects/{project}/books', json={'title': 'Книга'}).json()['id']
    text = 'Письмо лежало на столе. ' + 'x'*100
    scene = client.post(P+f'/projects/{project}/books/{book}/scenes', json={
        'title': 'Сцена', 'text': text}).json()
    with factory.begin() as db:
        branch = branches.main_branch(db, project)
        row = db.get(literature.Scene, scene['id'])
        row.accepted_revision_id = row.revision_id
        db.get(branches.BranchHead, (branch.id, row.id)).accepted_revision_id = row.revision_id
        db.add(literature.Fact(id='existing-fact', project_id=project, source_revision_id=row.revision_id,
            subject='Письмо', predicate='location', value='стол', source_type='model_extraction',
            status='accepted', quote='Письмо лежало на столе.', modality='narrated_observation'))
    updated = client.put(P+f'/projects/{project}/scenes/{scene["id"]}', json={
        'text': text[:-1]+'y', 'expected_revision_id': scene['revision_id']}).json()
    with factory.begin() as db:
        source = jobs.scene_context(db, project, scene['id'])
        db.add(literature.Fact(id='matching-proposal', project_id=project,
            source_revision_id=updated['revision_id'], subject='Письмо', predicate='location',
            value='стол', source_type='model_extraction', status='proposal',
            quote='Письмо лежало на столе.', modality='narrated_observation'))
        db.add(literature.Validation(id='synthetic-matching', project_id=project,
            scene_id=scene['id'], revision_id=updated['revision_id'], status='PASS', issues=[],
            coverage={'kind':'final_validation', 'branch_id':None, 'not_run':[],
                'canon_fact_ids':['matching-proposal'], 'base_canon_head_id':None,
                'source_manifest_hash':literature.manifest_hash(source)}))
    # Test records only; no provider verification is claimed.
    monkeypatch.setattr(literature, 'require_current_scene_review_method', lambda *_: None)
    monkeypatch.setattr(lqe_independent, 'require_latest_for_acceptance', lambda *_: None)
    response = client.post(P+f'/projects/{project}/scenes/{scene["id"]}/accept', json={
        'expected_revision_id':updated['revision_id'], 'check_id':'synthetic-matching',
        'expected_canon_head_id':None})
    assert response.status_code == 409
    assert 'Принятые факты сохранены' in response.json()['detail']
    with factory() as db:
        assert db.get(literature.Fact, 'existing-fact').status == 'accepted'
        assert db.get(literature.Fact, 'matching-proposal').status == 'proposal'
        assert db.get(literature.Scene, scene['id']).accepted_revision_id == scene['revision_id']
