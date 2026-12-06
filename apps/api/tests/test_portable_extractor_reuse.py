"""Synthetic extraction provenance only; no provider or Google API calls."""
import copy
import json
import pytest
from bookfactory import jobs, literature, portable_extractor_reuse
from bookfactory.adapters import Result
from test_job_model_trace import trace_job  # noqa:F401
from test_private_workspace import site  # noqa:F401


def test_story_event_extractor_proof_is_exact_and_remains_non_authorizing(trace_job,monkeypatch):
    _,factory,project,_,old_id,_=trace_job
    class TestAdapter:
        attempt_log=[]
        def count_tokens(self,*_): return 1
        def generate(self,model,family,*args,**kwargs):
            data={'facts':[{'subject':'Тим','predicate':'story_event','value':'увидел рассвет',
                            'quote':'Рассвет.','modality':'narrated_observation','holder':None,'basis_event_id':None}]}
            return Result(json.dumps(data,ensure_ascii=False),'version-'+model,'synthetic',{})
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _:TestAdapter())
    jobs.execute.run(old_id)
    real_identity=jobs.reusable_extractor_identity
    # Test-only identity simulation; stored response retains transport=test.
    monkeypatch.setattr(jobs,'reusable_extractor_identity',lambda _run,step: step.get('transport')=='test')
    with factory.begin() as s:
        old=s.get(jobs.Run,old_id)
        assert old.steps[0]['transport']=='test' and old.steps[0]['output']['facts'][0]['predicate']=='story_event'
        old.status='succeeded'
        current=jobs.Run(id=literature.uid(),project_id=project,scene_id=old.scene_id,kind='review',
                         body_hash='x'*64,status='queued',source=copy.deepcopy(old.source),
                         routing=copy.deepcopy(old.routing),instructions=old.instructions,steps=[])
        s.add(current); s.flush()
        original=jobs._reusable_extraction(s,old,current,allow_story_event=True)
        assert original and jobs.reusable_extraction(s,old,current) is None
        copied=dict(original,status='reused',origin_run_id=old.id,
                    reused_for_manifest_hash=literature.manifest_hash(current.source))
        proof=portable_extractor_reuse.capture(s,current,copied)
        revision=s.get(literature.Revision,current.source['scene_revision_id'])
        assert portable_extractor_reuse.verify(proof,project,revision)
        assert proof['record']['transport']=='test' and proof['facts'][0]['predicate']=='story_event'
        for field in ('source','fact','quote','route','model','origin','status'):
            altered=copy.deepcopy(proof)
            if field=='source': altered['origin_source']['text']='Подмена.'
            if field=='fact': altered['facts'][0]['value']='подмена'
            if field=='quote': altered['facts'][0]['start_offset']=1
            if field=='route': altered['origin_routing']['bindings']['extractor']['model']='other'
            if field=='model': altered['record']['source_hash']='0'*64
            if field=='origin': altered['reused_record']['origin_run_id']='other'
            if field=='status': altered['origin_steps_status'][0]['status']='unknown_remote_outcome'
            with pytest.raises(ValueError): portable_extractor_reuse.verify(altered,project,revision)
        with monkeypatch.context() as guards:
            guards.setattr(jobs,'reusable_extractor_identity',real_identity)
            with pytest.raises(ValueError): portable_extractor_reuse.verify(proof,project,revision)
