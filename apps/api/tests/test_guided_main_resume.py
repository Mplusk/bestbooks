"""Synthetic persistence tests; no real providers are contacted."""

import copy
import pytest
from sqlalchemy import func, select

from bookfactory import literature, branches, campaigns, jobs
from test_campaigns import client, configured_test_route  # noqa: F401


def seed(client):
    p = client.post('/api/v1/projects', json={'title': 'Мир'}).json()
    base = '/api/v1/projects/' + p['id']
    book = client.post(base + '/books', json={'title': 'Книга'}).json()
    root = base + '/books/' + book['id']
    scenes = [client.post(root + '/scenes', json={'title': str(i), 'text': f'Текст {i}'}).json() for i in range(2)]
    chapter = client.post(root + '/chapters', json={'title': 'Глава'}).json()
    with client.factory.begin() as db:
        main = branches.main_branch(db, p['id'])
        scene = db.get(literature.Scene, scenes[0]['id'])
        head = db.get(branches.BranchHead, (main.id, scene.id))
        head.accepted_revision_id = scene.revision_id
        scene.accepted_revision_id = scene.revision_id
        coverage = {'kind':'final_validation', 'not_run':[], 'branch_id':None}
        report = literature.Validation(id=literature.uid(), project_id=p['id'], scene_id=scene.id,
                                       revision_id=scene.revision_id, status='PASS', coverage=coverage, issues=[])
        db.add(report); db.flush()
        output = {'id':report.id, 'status':'PASS', 'scene_id':scene.id, 'revision_id':scene.revision_id,
                  'coverage':coverage, 'issues':[]}
        route_snapshot = campaigns._campaign_route_snapshot(db,p['id'],book['id'])
        campaign = campaigns.Campaign(id=literature.uid(), project_id=p['id'], chapter_id=chapter['id'],
            request_key='campaign', body_hash='hash', scene_ids=[s['id'] for s in scenes], kind='write',
            config_snapshot={'campaign_workflow_mode':'guided','book_routing':route_snapshot}, status='paused_review', cursor=0)
        run = jobs.Run(id=literature.uid(), project_id=p['id'], scene_id=scene.id, kind='write',
            request_key=f'campaign:{campaign.id}:0', body_hash='hash', status='succeeded',
            source={'scene_revision_id':scene.revision_id}, routing=route_snapshot['route'], instructions='',
            steps=[{'role':'final_validate', 'status':'PASS', 'output':output}])
        campaign.job_id=run.id
        commit = branches.CanonCommit(id=literature.uid(), project_id=p['id'], branch_id=main.id,
            scene_id=scene.id, revision_id=scene.revision_id, validation_id=report.id,
            snapshot={scene.id:{'draft_revision_id':scene.revision_id, 'accepted_revision_id':scene.revision_id}}, fact_ids=[])
        db.add_all([campaign, run, commit]); db.flush(); main.canon_head_id=commit.id
        return {'campaign':campaign.id, 'run':run.id, 'commit':commit.id, 'report':report.id, 'book':book['id'],
                'scene':scene.id, 'project':p['id'], 'branch':main.id}


def test_guided_resumes_exact_accepted_result_once_without_calls_or_canon_changes(client, monkeypatch):
    ids=seed(client)
    calls=[]
    monkeypatch.setattr(jobs, 'start', lambda *args, **kwargs: calls.append(True))
    # This test isolates acceptance provenance; model identity is tested by
    # require_current_scene_review_method's own synthetic verification suite.
    verified=[]
    monkeypatch.setattr(literature, 'require_current_scene_review_method', lambda *args: verified.append(True))
    with client.factory() as db:
        count=db.scalar(select(func.count()).select_from(branches.CanonCommit))
        original=copy.deepcopy(db.get(jobs.Run, ids['run']).steps)
    url='/api/v1/campaigns/' + ids['campaign'] + '/resume'
    response=client.post(url)
    assert response.status_code == 200 and response.json()['cursor'] == 1
    assert response.json()['status'] == 'queued' and verified == [True] and not calls
    assert client.post(url).status_code == 409
    with client.factory() as db:
        assert db.scalar(select(func.count()).select_from(branches.CanonCommit)) == count
        assert db.get(branches.Branch, ids['branch']).canon_head_id == ids['commit']
        assert db.get(jobs.Run, ids['run']).steps == original


@pytest.mark.parametrize('damage', ['report', 'commit_report', 'commit_unlinked', 'unknown', 'exhausted',
                                    'run_scope', 'missing_job', 'revision', 'head', 'history'])
def test_guided_refuses_unbound_or_uncertain_acceptance(client, monkeypatch, damage):
    ids=seed(client)
    monkeypatch.setattr(literature, 'require_current_scene_review_method', lambda *args: None)
    with client.factory.begin() as db:
        campaign=db.get(campaigns.Campaign, ids['campaign'])
        run=db.get(jobs.Run, ids['run'])
        commit=db.get(branches.CanonCommit, ids['commit'])
        if damage == 'report':
            steps=copy.deepcopy(run.steps); steps[0]['output']['coverage']['kind']='other'; run.steps=steps
        if damage == 'commit_report': commit.validation_id='other'
        if damage == 'commit_unlinked': db.get(branches.Branch, ids['branch']).canon_head_id='missing'
        if damage == 'unknown': run.error='unknown_remote_outcome'
        if damage == 'exhausted': run.steps=[{'role':'writer','status':'failed','error':'attempt_budget_exhausted'}, *run.steps]
        if damage == 'run_scope': run.request_key='other'
        if damage == 'missing_job': campaign.job_id=None
        if damage == 'revision': db.get(literature.Scene, ids['scene']).accepted_revision_id='other'
        if damage == 'head': db.get(branches.BranchHead, (ids['branch'], ids['scene'])).draft_revision_id='other'
        if damage == 'history': commit.snapshot={}
    response=client.post('/api/v1/campaigns/' + ids['campaign'] + '/resume')
    assert response.status_code == 409
    with client.factory() as db:
        assert db.get(campaigns.Campaign, ids['campaign']).cursor == 0


def test_guided_refuses_failed_independent_verification(client, monkeypatch):
    from fastapi import HTTPException

    ids = seed(client)
    def reject(*args):
        raise HTTPException(409, 'Независимая проверка не подтверждена')
    monkeypatch.setattr(literature, 'require_current_scene_review_method', reject)
    response = client.post('/api/v1/campaigns/' + ids['campaign'] + '/resume')
    assert response.status_code == 409
    with client.factory() as db:
        assert db.get(campaigns.Campaign, ids['campaign']).cursor == 0


def test_guided_calls_real_verifier_and_rejects_missing_model_provenance(client):
    ids = seed(client)
    response = client.post('/api/v1/campaigns/' + ids['campaign'] + '/resume')
    assert response.status_code == 409
    assert 'независимая проверка' in response.json()['detail'].lower()
    with client.factory() as db:
        assert db.get(campaigns.Campaign, ids['campaign']).cursor == 0


@pytest.mark.parametrize('simulate_test_identities', [False, True])
def test_http_accept_then_resume_with_unmocked_verifier_and_synthetic_traces(client, monkeypatch, simulate_test_identities):
    """Fixtures retain transport=test; only identity guards are simulated in the positive path."""
    if simulate_test_identities:
        from semantic_test_identity import permit_test_identities
        permit_test_identities(monkeypatch)
    ids = seed(client)
    with client.factory.begin() as db:
        scene = db.get(literature.Scene, ids['scene'])
        run = db.get(jobs.Run, ids['run'])
        report = db.get(literature.Validation, ids['report'])
        main = db.get(branches.Branch, ids['branch'])
        head = db.get(branches.BranchHead, (ids['branch'], ids['scene']))
        campaign = db.get(campaigns.Campaign, ids['campaign'])
        # Reset the seed's pre-accepted state so the regular HTTP accept route
        # creates the commit which the resume route subsequently follows.
        scene.accepted_revision_id = None
        head.accepted_revision_id = None
        main.canon_head_id = None
        db.delete(db.get(branches.CanonCommit, ids['commit']))
        db.flush()
        source = jobs.scene_context(db, ids['project'], ids['scene'])
        source_hash = literature.manifest_hash(source)
        revision_id = scene.revision_id
        coverage = {'kind': 'final_validation', 'not_run': [], 'branch_id': None,
                    'base_canon_head_id': None, 'independent_review': 'PASS',
                    'scene_review_method': 'two-actual-reviewers-v1',
                    'source_manifest_hash': source_hash, 'canon_fact_ids': []}
        report.coverage = coverage
        report.issues = []
        run.kind = campaign.kind = 'review'
        run.source = source
        bindings, steps = {}, []
        for role, provider, name in (
            ('extractor', 'openai', 'fixture-extractor'),
            ('continuity_reviewer', 'openai', 'fixture-critic-a'),
            ('style_reviewer', 'deepseek', 'fixture-critic-b'),
        ):
            bindings[role] = {'provider': provider, 'model': name}
            step = {'role': role, 'status': 'succeeded', 'provider': provider,
                    'model': name, 'actual_model': name, 'transport': 'test',
                    'target_revision_id': revision_id, 'source_manifest_hash': source_hash,
                    'output': {'facts': []} if role == 'extractor' else {'findings': []}}
            if role == 'extractor':
                step['extraction'] = {'ids': [], 'rejected': []}
            steps.append(step)
        route_snapshot, route = configured_test_route(db, ids['project'], ids['book'], bindings)
        campaign.config_snapshot = {**campaign.config_snapshot, 'book_routing': route_snapshot}
        run.routing = route
        run.steps = [*steps, {'role': 'final_validate', 'status': 'PASS', 'output': {
            'id': report.id, 'status': 'PASS', 'scene_id': scene.id,
            'revision_id': revision_id, 'coverage': coverage, 'issues': []}}]
    url = f"/api/v1/projects/{ids['project']}/scenes/{ids['scene']}/accept"
    response = client.post(url, json={'expected_revision_id': revision_id,
                                    'check_id': ids['report'], 'expected_canon_head_id': None})
    if not simulate_test_identities:
        assert response.status_code == 409, response.text
        return
    assert response.status_code == 200, response.text
    resumed = client.post('/api/v1/campaigns/' + ids['campaign'] + '/resume')
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()['cursor'] == 1 and resumed.json()['status'] == 'queued'


def test_guided_preserves_valid_acceptance_under_later_other_scene_commit(client, monkeypatch):
    ids = seed(client)
    monkeypatch.setattr(literature, 'require_current_scene_review_method', lambda *args: None)
    with client.factory.begin() as db:
        campaign = db.get(campaigns.Campaign, ids['campaign'])
        sid = campaign.scene_ids[1]
        scene = db.get(literature.Scene, sid)
        earlier = db.get(branches.CanonCommit, ids['commit'])
        later = branches.CanonCommit(id=literature.uid(), project_id=ids['project'],
            branch_id=ids['branch'], parent_id=earlier.id, scene_id=sid,
            revision_id=scene.revision_id, validation_id=ids['report'],
            snapshot=copy.deepcopy(earlier.snapshot), fact_ids=[])
        db.add(later)
        db.flush()
        db.get(branches.Branch, ids['branch']).canon_head_id = later.id
    response = client.post('/api/v1/campaigns/' + ids['campaign'] + '/resume')
    assert response.status_code == 200 and response.json()['cursor'] == 1
