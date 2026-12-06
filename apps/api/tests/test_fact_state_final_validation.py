"""Exercise final scene validation with test-labelled synthetic model answers."""
from sqlalchemy.orm import Session
import hashlib
import pytest
from bookfactory import jobs, literature, semantic, extraction_quotes, fact_state_review as state
from test_restore_original_ids import client_for


@pytest.mark.parametrize('change',['none','missing','quote','model','input_hash'])
def test_final_validation_requires_both_bound_state_verdicts(tmp_path,monkeypatch,change):
    monkeypatch.setattr(literature,'independent_scene_review',lambda *_:True)
    monkeypatch.setattr(state,'scene_step_identity',lambda _,__,step:step)
    monkeypatch.setattr(state,'distinct_scene_reviewers',lambda a,b:a['transport']==b['transport']=='test'
                        and a['actual_model']!=b['actual_model'])
    client,engine=client_for(tmp_path/(change+'.db'))
    try:
        project=client.post('/api/v1/projects',json={'title':'Synthetic'}).json()['id']
        book=client.post(f'/api/v1/projects/{project}/books',json={'title':'B'}).json()['id']
        text='Кот вошёл в лес.'
        scene=client.post(f'/api/v1/projects/{project}/books/{book}/scenes',json={'title':'S','text':text}).json()
        with Session(engine,expire_on_commit=False) as db:
            db.add_all([semantic.Entity(id=literature.uid(),project_id=project,kind='character',name='Кот',aliases=[]),
                        semantic.Entity(id=literature.uid(),project_id=project,kind='place',name='Лес',aliases=[])])
            for kind in ('style','plan'):
                document=literature.PlanningDocument(id=literature.uid(),project_id=project,kind=kind,
                    title=kind,content='Тест',sha256=literature.digest('Тест'),approved_at=literature.now())
                db.add(document)
            db.flush()
            db.add(semantic.SceneScope(project_id=project,scene_id=scene['id'],plan_id=document.id,
                at=1,reading_order=1,layer='reality')); db.commit()
            source=jobs.scene_context(db,project,scene['id'])
            raw={'subject':'Кот','predicate':'location','value':'Лес','quote':text,
                 'modality':'narrated_observation','holder':None,'basis_event_id':None}
            extraction=literature.save_ai_extractions(db,project,scene['id'],scene['revision_id'],[raw])
            candidate=state.item(raw); source_hash=literature.manifest_hash(source)
            common={'status':'succeeded','target_revision_id':scene['revision_id'],
                    'source_manifest_hash':source_hash,'transport':'test'}
            extractor=dict(common,role='extractor',provider='ollama',model='extractor',actual_model='extractor',
                           output={'facts':[raw]},provider_output={'facts':[{**raw,'source_quote_id':'s1'}]},
                           extractor_input_version=2,quote_selection_method=extraction_quotes.METHOD,
                           source_hash=hashlib.sha256(jobs.extractor_payload(source,'',quote_selection=True).encode()).hexdigest(),
                           extraction=extraction)
            if change=='input_hash': extractor['source_hash']='0'*64
            steps=[extractor]; routes={'extractor':{'provider':'ollama','model':'extractor'}}
            for role,model in (('continuity_reviewer','model-a'),('style_reviewer','model-b')):
                routes[role]={'provider':'ollama','model':model}
                verdict={'item_hash':candidate['item_hash'],'quote':text,'status':'PASS',
                         'identity_reason':'identity','entailment_reason':'content','temporal_reason':'time'}
                if role=='style_reviewer' and change=='quote': verdict['quote']='Подмена'
                rows=[] if role=='style_reviewer' and change=='missing' else [verdict]
                actual='model-a' if role=='style_reviewer' and change=='model' else model
                output={'findings':[],'fact_state_assessments':rows}
                if role=='continuity_reviewer':
                    output.update(plan_compliance={'status':'PASS','reason':'synthetic','quote':text},
                                  extraction_coverage={'status':'PASS','reason':'synthetic'})
                steps.append(dict(common,role=role,provider='ollama',model=model,actual_model=actual,
                    fact_state_review_method=state.METHOD,fact_state_items_hash=literature.manifest_hash([candidate]),
                    output=output))
            run=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene['id'],kind='review',
                body_hash='synthetic',status='running',source=source,instructions='',steps=steps,
                routing={'bindings':routes,'story_event_world_snapshot':semantic.world_snapshot(db,project),
                         'fact_state_review_method':state.METHOD})
            db.add(run)
            result=literature.final_validate(db,project,scene['id'],scene['revision_id'],source,steps,run)
            if change=='none':
                assert result['status']=='PASS',repr(result.get('coverage')) + repr(result.get('issues'))
                assert result['coverage']['fact_states'][0]['fact_id']==extraction['ids'][0]
            else:
                assert result['status']!='PASS'
                assert not result['coverage'].get('fact_states')
                assert extraction['ids'][0] not in result['coverage']['canon_fact_ids']
    finally: client.close(); engine.dispose()
