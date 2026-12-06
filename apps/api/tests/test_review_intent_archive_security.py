"""Synthetic cross-project archive isolation; no model is called."""
import pytest
from bookfactory import jobs, literature, stage_checkpoints
from test_private_workspace import P, site, login  # noqa:F401


@pytest.mark.parametrize('bad_scope', ['cross_project', 'orphan_link'])
def test_inconsistent_intent_blocks_export_of_every_affected_project(site, monkeypatch, bad_scope):
    client,mailbox,factory=site
    login(client,mailbox)
    projects=[]; scenes=[]
    for title in ('Первый','Второй'):
        project=client.post(P+'/projects',json={'title':title}).json()['id']
        book=client.post(P+f'/projects/{project}/books',json={'title':'Книга'}).json()['id']
        scene=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Сцена','text':'Текст.'}).json()
        projects.append(project); scenes.append(scene)
    first,second=projects
    source={'project_id':first,'scene_id':scenes[0]['id'],'scene_revision_id':scenes[0]['revision_id'],
            'text':'Текст.','branch_id':None}
    binding={'provider':'ollama','model':'model-a','family':'test'}
    routing={'sequence':['extractor','continuity_reviewer'],'bindings':{'continuity_reviewer':binding}}
    origin_id,current_id=literature.uid(),literature.uid()
    with factory.begin() as s:
        s.add(jobs.Run(id=origin_id,project_id=first,scene_id=scenes[0]['id'],kind='review',body_hash='a'*64,
                       status='running',stage=1,fence=1,source=source,routing=routing,steps=[]))
        q_source={'project_id':second,'scene_id':scenes[1]['id'],'scene_revision_id':scenes[1]['revision_id'],
                  'text':'Текст.','branch_id':None}
        s.add(jobs.Run(id=current_id,project_id=second,scene_id=scenes[1]['id'],kind='review',body_hash='b'*64,
                       status='queued',stage=0,source=q_source,routing={'sequence':[]},steps=[]))
    monkeypatch.setattr(jobs,'current_run_source',lambda _db,run:run.source)
    stage_checkpoints.prepare_review_attempt(origin_id,1,'continuity_reviewer',binding,'{}','prompt',{})
    assert client.get(P+f'/projects/{first}/archive-export?include_evidence=true').status_code == 200
    assert client.get(P+f'/projects/{second}/archive-export?include_evidence=true').status_code == 200
    with factory.begin() as s:
        plan=s.query(stage_checkpoints.StageAttemptPlan).filter_by(run_id=origin_id).one()
        # All FK targets exist. The mismatch is across owning projects, or an
        # origin plan does not belong to the origin Run.
        foreign_run = current_id if bad_scope == 'cross_project' else origin_id
        origin = origin_id if bad_scope == 'cross_project' else current_id
        s.add(stage_checkpoints.StageReuseIntent(id=literature.uid(),project_id=first,run_id=foreign_run,
              origin_run_id=origin,plan_id=plan.id,stage_index=1,intent={},intent_hash='0'*64))
    assert client.get(P+f'/projects/{first}/archive-export?include_evidence=true').status_code == 409
    assert client.get(P+f'/projects/{second}/archive-export?include_evidence=true').status_code == 409
