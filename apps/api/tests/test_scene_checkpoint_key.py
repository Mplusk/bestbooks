"""Deterministic input indexes are advisory and never authorize reuse."""
import copy
import hashlib
import json
from types import SimpleNamespace
import pytest
from bookfactory import literature, scene_checkpoint_key as keys, scene_stage_evidence as evidence
from test_private_workspace import site  # noqa:F401


def scene_plan():
    binding={'provider':'ollama','model':'writer-v1','resolved_model':'writer-v1',
             'credential_generation':3,'fallbacks':[]}
    source={'project_id':'project','scene_id':'scene','scene_revision_id':'rev','branch_id':'branch',
            'text':'Синтетический текст','canon':['факт']}
    routing={'sequence':['writer'],'bindings':{'writer':binding},
             'configuration':{'policies':{'mode':'guided'}},'software_version':'v1'}
    payload='{"query":"тест"}'; prompt='Пиши'; schema={'type':'object'}
    plan={'method':'scene-stage-plan-v1','project_id':'project','run_id':'first','scene_id':'scene',
          'revision_id':'rev','stage_index':0,'fence':1,'role':'writer','intent_id':'i1','intent_hash':'f'*64,
          'source':source,'routing':routing,'binding':binding,'accepted_revision_id':'accepted',
          'predecessor_snapshot':[{'role':'previous','output':'проверено'}],
          'payload':payload,'prompt':prompt,'schema':schema,'request_builder_sha256':'a'*64,
          **evidence._hashes(payload,prompt,schema)}
    intent={'project_id':'project','scene_id':'scene','run_id':'first',
            'branch_ancestry':{'branch_id':'branch','canon_head_id':'canon','parent_snapshot':{'x':'y'}}}
    return plan,intent


def test_scene_input_hash_tracks_every_protected_input_and_ignores_only_attempt_identity():
    plan,intent=scene_plan(); original=keys.scene_input_hash(plan,intent)
    same={**plan,'run_id':'second','fence':99,'intent_id':'i2','intent_hash':'e'*64}
    assert keys.scene_input_hash(same,{**intent,'run_id':'second'})==original
    for field in ('source','routing','binding','accepted_revision_id','predecessor_snapshot','request_builder_sha256'):
        changed=copy.deepcopy(plan)
        if field=='source': changed[field]['text']+='!'
        elif field=='routing': changed[field]['configuration']['policies']['mode']='batch'
        elif field=='binding':
            changed[field]['credential_generation']=4
            changed['routing']['bindings']['writer']=copy.deepcopy(changed[field])
        elif field=='accepted_revision_id': changed[field]='other'
        elif field=='predecessor_snapshot': changed[field][0]['output']='другое'
        else: changed[field]='b'*64
        assert keys.scene_input_hash(changed,intent)!=original,field
    changed=copy.deepcopy(intent); changed['branch_ancestry']['canon_head_id']='other'
    assert keys.scene_input_hash(plan,changed)!=original
    for field in ('payload','prompt'):
        changed=copy.deepcopy(plan); changed[field]+='!'
        changed.update(evidence._hashes(changed['payload'],changed['prompt'],changed['schema']))
        assert keys.scene_input_hash(changed,intent)!=original
    changed=copy.deepcopy(plan);changed['schema']={'type':'string'}
    changed.update(evidence._hashes(changed['payload'],changed['prompt'],changed['schema']))
    assert keys.scene_input_hash(changed,intent)!=original


def test_scene_input_hash_rejects_malformed_context_and_does_not_authorize_google():
    plan,intent=scene_plan()
    bad=copy.deepcopy(plan);bad['payload']='подмена'
    with pytest.raises(ValueError): keys.scene_input_hash(bad,intent)
    bad=copy.deepcopy(plan);bad['source']['scene_id']='other'
    with pytest.raises(ValueError): keys.scene_input_hash(bad,intent)
    bad=copy.deepcopy(plan);bad['binding']['provider']='gemini'
    with pytest.raises(ValueError): keys.scene_input_hash(bad,intent)
    bad=copy.deepcopy(plan);bad['source']['branch_id']='other'
    with pytest.raises(ValueError): keys.scene_input_hash(bad,intent)
    bad=copy.deepcopy(plan);bad['routing']['bindings']['writer']['fallbacks']=[{'provider':'gemini','model':'g'}]
    with pytest.raises(ValueError): keys.scene_input_hash(bad,intent)


def test_legacy_review_input_hash_keeps_review_content_key_and_domain_separation():
    from bookfactory.stage_checkpoints import review_content_key
    plan={'method':'review-stage-plan-v1','project_id':'p','scene_id':'s','revision_id':'r','stage_index':1,
          'role':'continuity_reviewer','source_manifest_hash':'source','routing_hash':'routing',
          'binding_hash':'binding','request_hash':'request','prompt_hash':'prompt','schema_hash':None,
          'predecessor_hashes':['previous'],'request_builder_sha256':'builder','run_id':'first','fence':1}
    original=keys.review_input_hash(plan)
    assert original!=review_content_key(plan)
    assert original==keys.review_input_hash({**plan,'run_id':'second','fence':42})
    for key in ('revision_id','source_manifest_hash','routing_hash','binding_hash','request_hash',
                'prompt_hash','schema_hash','predecessor_hashes','request_builder_sha256'):
        assert keys.review_input_hash({**plan,key:'different'})!=original


def test_read_only_review_search_never_promotes_test_transport(site, monkeypatch):
    """Synthetic receipts stay transport=test, even with a scoped identity shim."""
    from sqlalchemy import select, update
    from bookfactory import jobs, review_reuse, stage_checkpoints as checkpoints
    from test_stage_checkpoints import setup_run
    from test_private_workspace import P
    from semantic_test_identity import permit_test_identities
    permit_test_identities(monkeypatch)
    monkeypatch.setattr(review_reuse,'REVIEW_REUSE_ENABLED',True)
    factory,target_id,source=setup_run(site,monkeypatch)
    client,_,_=site
    binding={'provider':'ollama','model':'model-a','family':'test','credential_generation':1,'fallbacks':[]}
    predecessor={'role':'extractor','status':'succeeded','output':{'facts':[]},'extraction':{'ids':[],'rejected':[]}}
    with factory.begin() as db:
        target=db.get(jobs.Run,target_id)
        target.routing={'sequence':['extractor','continuity_reviewer','style_reviewer'],
                        'bindings':{'continuity_reviewer':binding}}
        target.steps=[predecessor]
        second=jobs.Run(id=literature.uid(),project_id=target.project_id,scene_id=target.scene_id,
            kind='review',body_hash='b'*64,status='running',stage=1,fence=4,
            source=copy.deepcopy(target.source),routing=copy.deepcopy(target.routing),steps=[copy.deepcopy(predecessor)])
        db.add(second);db.flush();second_id=second.id
    payload,prompt,schema='{}','system',{'type':'object'}
    for run_id in (target_id,second_id):
        checkpoints.prepare_review_attempt(run_id,4,'continuity_reviewer',binding,payload,prompt,schema)
        checkpoints.confirm_review_dispatch(run_id,4,payload,prompt,schema)
        with factory.begin() as db:
            run=db.get(jobs.Run,run_id)
            record={'role':'continuity_reviewer','stage_index':1,'attempt_fence':4,'status':'succeeded',
                'output':{'findings':[],'summary':'ok'},'provider':'ollama','model':'model-a',
                'actual_model':'model-a','transport':'test',
                'source_hash':hashlib.sha256(payload.encode()).hexdigest(),
                'prompt_sha256':hashlib.sha256(prompt.encode()).hexdigest(),
                'schema_sha256':hashlib.sha256(json.dumps(schema,sort_keys=True).encode()).hexdigest()}
            record['validation_id']=literature.save_ai_review(db,run.project_id,run.scene_id,
                source['scene_revision_id'],record['role'],record['output'])
            run.steps=[predecessor,record]
            assert checkpoints.finish_review_attempt(db,run,4,record)
            run.status='succeeded'
    with factory() as db:
        plans=db.scalars(select(checkpoints.StageAttemptPlan).where(checkpoints.StageAttemptPlan.run_id.in_([target_id,second_id]))).all()
        assert len(plans)==2 and keys.review_input_hash(plans[0].plan)==keys.review_input_hash(plans[1].plan)
    before=client.get(P+f'/jobs/{target_id}/review-input-matches/1')
    assert before.status_code==200,before.text
    assert before.json()['matches']==[]  # Production path cannot trust test receipts.
    with monkeypatch.context() as scoped:
        scoped.setattr(checkpoints,'_searchable_transport',lambda value:value=='test')
        found=client.get(P+f'/jobs/{target_id}/review-input-matches/1')
        assert found.status_code==200,found.text
        assert found.json()['matches']==[{'run_id':second_id,'stage_index':1,'role':'continuity_reviewer'}]
        assert found.json()['input_hash']==before.json()['input_hash']
        with factory.begin() as db:
            db.execute(update(checkpoints.StageAttemptPlan).where(checkpoints.StageAttemptPlan.run_id==second_id)
                       .values(plan_hash='0'*64))
        assert client.get(P+f'/jobs/{target_id}/review-input-matches/1').json()['matches']==[]
    assert client.get(P+f'/jobs/{target_id}/review-input-matches/0').status_code==409
