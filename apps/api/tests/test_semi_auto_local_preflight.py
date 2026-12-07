"""Synthetic local/route fixtures; no model, canon promotion, or Google calls."""
import copy
from types import SimpleNamespace
from bookfactory import campaigns, jobs, literature, qualification, scene_pipeline_preflight as local, scene_stage_evidence
from test_private_workspace import P, login, site  # noqa:F401


def test_local_preflight_is_checked_without_treating_it_as_provider(site,monkeypatch):
    client,mailbox,factory=site
    login(client,mailbox)
    project=client.post(P+'/projects',json={'title':'Мир'}).json()['id']
    book=client.post(P+f'/projects/{project}/books',json={'title':'Книга'}).json()['id']
    scene=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Сцена','text':'Кот нашёл письмо.'}).json()
    changed=client.put(P+f'/projects/{project}/scenes/{scene["id"]}',
                       json={'text':'Кот унёс письмо.','expected_revision_id':scene['revision_id']})
    assert changed.status_code==200
    new_revision=changed.json()['revision_id']
    source={'project_id':project,'scene_id':scene['id'],'scene_revision_id':scene['revision_id'],
            'text':scene['text'],'protected':[]}
    sequence=['writer','scene_local_preflight','extractor','continuity_reviewer','style_reviewer']
    routes={role:{'provider':provider,'model':role,'resolved':role} for role,provider in
        [('writer','ollama'),('extractor','ollama'),('continuity_reviewer','deepseek'),('style_reviewer','openai')]}
    config={'bindings':routes}
    bindings={role:{'provider':route['provider'],'model':route['model']} for role,route in routes.items()}
    steps=[]
    for index,role in enumerate(sequence):
        if role=='scene_local_preflight': steps.append(local.build(source,project,scene['id'],index)); continue
        steps.append({'role':role,'stage_index':index,'status':'succeeded','provider':bindings[role]['provider'],
                      'model':role,'actual_model':role,'transport':'provider'})
    steps.append({'role':'final_validate','status':'PASS'})
    run=SimpleNamespace(id='synthetic-run',status='succeeded',project_id=project,scene_id=scene['id'],source=source,
                        routing={'qualification_hash':qualification.manifest_hash(config),'sequence':sequence,'bindings':bindings},steps=steps)
    monkeypatch.setattr(qualification,'configuration',lambda *_:config)
    monkeypatch.setattr(qualification,'current',lambda *_:{'status':'qualified'})
    with factory() as db:
        assert local.verified_for_automatic_acceptance(db,run,steps[1])
        assert qualification.qualifies_for_automatic_acceptance(db,run,book)
        assert campaigns.provider_steps_verified(run,db)
        assert not campaigns.provider_steps_verified(run)  # no DB revision proof
        for field,value in [('output_hash','0'*64),('transport','provider'),('stage_index',2),('status','failed')]:
            altered=copy.deepcopy(run); altered.steps[1][field]=value
            assert not local.verified_for_automatic_acceptance(db,altered,altered.steps[1])
            assert not qualification.qualifies_for_automatic_acceptance(db,altered,book)
            assert not campaigns.provider_steps_verified(altered,db)
        altered=copy.deepcopy(run); altered.source['text']='Подменённый текст.'
        assert not campaigns.provider_steps_verified(altered,db)
        altered=copy.deepcopy(run)
        altered.source.update(scene_revision_id=new_revision,text='Кот унёс письмо.')
        assert not local.verified_for_automatic_acceptance(db,altered,altered.steps[1])
        assert not qualification.qualifies_for_automatic_acceptance(db,altered,book)
        assert not campaigns.provider_steps_verified(altered,db)
        altered=copy.deepcopy(run); altered.routing['sequence'][2]='style_reviewer'
        assert not campaigns.provider_steps_verified(altered,db)
        altered=copy.deepcopy(run); altered.steps.append(copy.deepcopy(altered.steps[1]))
        assert not campaigns.provider_steps_verified(altered,db)
        altered=copy.deepcopy(run); altered.steps[2]['transport']='test'
        assert not campaigns.provider_steps_verified(altered,db)
        altered=copy.deepcopy(run); altered.routing['local_checkpoint_method']='unknown'
        assert not campaigns.provider_steps_verified(altered,db)
        altered.routing['local_checkpoint_method']='scene-local-checkpoint-v1'
        monkeypatch.setattr(scene_stage_evidence,'ENABLED',True)
        assert not campaigns.provider_steps_verified(altered,db)
        db.add(jobs.Run(id=run.id,project_id=project,scene_id=scene['id'],kind='write',body_hash='synthetic',
                        status='succeeded',source=copy.deepcopy(source),routing=copy.deepcopy(run.routing),steps=copy.deepcopy(steps)))
        db.flush()
        db.add(local.SceneLocalCheckpoint(project_id=project,run_id=run.id,stage_index=1,
               record=copy.deepcopy(run.steps[1]),record_hash=literature.manifest_hash(run.steps[1])))
        db.flush()
        assert campaigns.provider_steps_verified(altered,db)
