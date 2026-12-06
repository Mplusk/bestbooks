"""Portable archives must not silently lose live batch checkpoints."""

import pytest
from bookfactory import campaigns, jobs, literature
from bookfactory.stage_checkpoints import StageReuseDecision
from bookfactory.semantic_pair_tasks import SemanticPairTask
from test_private_workspace import site, login, P  # noqa: F401


@pytest.mark.parametrize('status,pins,job_id,cursor,expected', [
    ('queued', [], None, 0, 409),
    ('running', [], 'synthetic-run', 0, 409),
    ('paused_review', [], None, 0, 409),
    ('needs_audit', [{'run_id': 'synthetic'}], None, 1, 409),
    ('cancelled', [{'run_id': 'synthetic'}], None, 1, 409),
    ('cancelled', [], None, 0, 200),
])
def test_batch_export_does_not_drop_evidence(site, status, pins, job_id, cursor, expected):
    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P + '/projects', json={'title': 'Тест'}).json()['id']
    other = client.post(P + '/projects', json={'title': 'Другой'}).json()['id']
    book = client.post(P + f'/projects/{project}/books', json={'title': 'Книга'}).json()['id']
    chapter = client.post(P + f'/projects/{project}/books/{book}/chapters', json={'title': 'Глава'}).json()['id']
    branch = client.post(P + f'/projects/{project}/branches', json={'title': 'Черновики'}).json()['id']
    with factory.begin() as db:
        db.add(campaigns.Campaign(id=literature.uid(), project_id=project, chapter_id=chapter,
            request_key='synthetic', body_hash='synthetic', scene_ids=[], kind='write', status=status,
            branch_id=branch, job_id=job_id, cursor=cursor,
            config_snapshot={'campaign_workflow_mode': 'batch_draft', 'batch_pins': pins}))
    for suffix in ('', '?include_evidence=true'):
        response = client.get(P + f'/projects/{project}/archive-export' + suffix)
        assert response.status_code == expected
        if expected == 409:
            assert 'пакетной кампании' in response.text
    assert client.get(P + f'/projects/{other}/archive-export').status_code == 200


def test_export_rejects_unlinked_stage_reuse_even_with_evidence(site):
    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P + '/projects', json={'title': 'Тест'}).json()['id']
    with factory.begin() as db:
        run = jobs.Run(id=literature.uid(), project_id=project, scene_id=None, kind='review',
                       body_hash='synthetic', status='paused_user', source={}, routing={}, steps=[])
        db.add(run)
        db.flush()
        db.add(StageReuseDecision(project_id=project, run_id=run.id, stage_index=0,
                                  decision={'test': True}, decision_hash='0' * 64))
    for suffix in ('', '?include_evidence=true'):
        response = client.get(P + f'/projects/{project}/archive-export' + suffix)
        assert response.status_code == 409


def test_export_fails_closed_for_unknown_campaign_state(site):
    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P + '/projects', json={'title': 'Тест'}).json()['id']
    book = client.post(P + f'/projects/{project}/books', json={'title': 'Книга'}).json()['id']
    chapter = client.post(P + f'/projects/{project}/books/{book}/chapters', json={'title': 'Глава'}).json()['id']
    with factory.begin() as db:
        db.add(campaigns.Campaign(id=literature.uid(), project_id=project, chapter_id=chapter,
            request_key='future', body_hash='synthetic', scene_ids=[], kind='write', status='queued',
            config_snapshot={'campaign_workflow_mode': 'future_mode'}))
    response = client.get(P + f'/projects/{project}/archive-export')
    assert response.status_code == 409 and 'не распознано' in response.text


def test_export_detects_cross_project_stage_reuse(site):
    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P + '/projects', json={'title': 'Тест'}).json()['id']
    other = client.post(P + '/projects', json={'title': 'Другой'}).json()['id']
    with factory.begin() as db:
        run = jobs.Run(id=literature.uid(), project_id=project, scene_id=None, kind='review',
                       body_hash='synthetic', status='paused_user', source={}, routing={}, steps=[])
        db.add(run)
        db.flush()
        db.add(StageReuseDecision(project_id=other, run_id=run.id, stage_index=0,
                                  decision={'test': True}, decision_hash='0' * 64))
    for pid in (project, other):
        response = client.get(P + f'/projects/{pid}/archive-export?include_evidence=true')
        assert response.status_code == 409


def test_export_detects_cross_project_semantic_pair(site):
    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P + '/projects', json={'title': 'Тест'}).json()['id']
    other = client.post(P + '/projects', json={'title': 'Другой'}).json()['id']
    book = client.post(P + f'/projects/{project}/books', json={'title': 'Книга'}).json()['id']
    scene = client.post(P + f'/projects/{project}/books/{book}/scenes', json={'title': 'Сцена', 'text': 'Текст'}).json()['id']
    with factory.begin() as db:
        db.add(SemanticPairTask(id=literature.uid(), project_id=other, scene_id=scene, request_key='synthetic',
            body_hash='0' * 64, status='queued', snapshot={'project_id':other, 'scene_id':scene}, routes={}, configuration={}, attempts=[], result=None,
            error=None, created_at=1, due=0, lease=0, fence=0))
    for pid in (project, other):
        response = client.get(P + f'/projects/{pid}/archive-export?include_evidence=true')
        assert response.status_code == 409, response.text


def test_export_detects_cross_project_batch_branch(site):
    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P + '/projects', json={'title': 'Тест'}).json()['id']
    other = client.post(P + '/projects', json={'title': 'Другой'}).json()['id']
    book = client.post(P + f'/projects/{other}/books', json={'title': 'Книга'}).json()['id']
    chapter = client.post(P + f'/projects/{other}/books/{book}/chapters', json={'title': 'Глава'}).json()['id']
    branch = client.post(P + f'/projects/{project}/branches', json={'title': 'Ветка'}).json()['id']
    with factory.begin() as db:
        db.add(campaigns.Campaign(id=literature.uid(), project_id=other, chapter_id=chapter, branch_id=branch,
            request_key='synthetic', body_hash='synthetic', scene_ids=[], kind='write', status='cancelled', cursor=0,
            config_snapshot={'campaign_workflow_mode': 'batch_draft', 'batch_pins': []}))
    for pid in (project, other):
        response = client.get(P + f'/projects/{pid}/archive-export?include_evidence=true')
        assert response.status_code == 409 and 'пакетной кампании' in response.text
