"""Synthetic workers; neither provider nor Google is called."""
import copy
import json
import pytest
from contextlib import nullcontext
from types import SimpleNamespace
from sqlalchemy import select, update
from bookfactory import jobs, literature, providers, permits, capabilities, stage_checkpoints, review_reuse, voice_signals
from bookfactory.adapters import Result
from test_private_workspace import site  # noqa:F401
from test_stage_checkpoints import setup_run
from semantic_test_identity import permit_test_identities


@pytest.mark.parametrize('case', ['success', 'changed_source', 'changed_origin', 'disabled', 'google_later', 'google_fallback', 'marker_missing', 'marker_corrupt', 'intent_corrupt'])
def test_review_resume_avoids_even_token_counter_and_preserves_provenance(site, monkeypatch, case):
    factory, old_id, source = setup_run(site, monkeypatch)
    monkeypatch.setattr(review_reuse, 'REVIEW_REUSE_ENABLED', True)
    permit_test_identities(monkeypatch)
    binding = {'provider':'ollama', 'model':'model-a', 'family':'test', 'credential_generation':1}
    extracted = {'role':'extractor', 'status':'succeeded', 'revision_id':source['scene_revision_id'],
                 'provider':'deepseek', 'model':'model-b', 'actual_model':'model-b', 'transport':'test',
                 'output':{'facts':[]}, 'extraction':{'ids':[], 'rejected':[]}}
    style = {'role':'style_reviewer', 'status':'succeeded', 'provider':'gigachat',
             'model':'model-c', 'actual_model':'model-c', 'transport':'test', 'output':{'findings':[]}}
    calls = []
    class Transport:
        attempt_log = []
        def count_tokens(self,*_): calls.append('count'); return 1
        def generate(self, model, family, *args, **kwargs):
            calls.append('generate')
            body = {'findings': [], 'summary': 'ok', 'extraction_coverage': {'status':'PASS', 'reason':'ok'},
                    'plan_compliance': {'status':'PASS', 'reason':'ok', 'quote':'Текст сцены.'}}
            return Result(json.dumps(body), model, 'fixture', {})
        def close(self): pass
    connection = SimpleNamespace(provider='ollama', generation=1, id='fixture')
    monkeypatch.setattr(jobs, 'adapter', lambda _connection: Transport())
    monkeypatch.setattr(jobs, 'get_binding', lambda _db, _binding: (connection,None,'test'))
    monkeypatch.setattr(providers, 'require_operation', lambda *args, **kwargs: None)
    monkeypatch.setattr(capabilities, 'observe', lambda *args, **kwargs: None)
    monkeypatch.setattr(jobs, 'heartbeat', lambda *args: nullcontext())
    monkeypatch.setattr(permits, 'permit', lambda *args: nullcontext())
    monkeypatch.setattr(voice_signals, 'frozen_reference_current', lambda *args: True)
    monkeypatch.setattr(voice_signals, 'previous_examples_current', lambda *args: True)
    monkeypatch.setattr(jobs, 'valid_reused_extraction', lambda db, run, step: step.get('origin_run_id') == old_id)
    with factory.begin() as s:
        old = s.get(jobs.Run, old_id)
        old.status = 'queued'
        later = {'provider':'gigachat','model':'model-c'}
        if case == 'google_later': later['provider'] = 'gemini'
        if case == 'google_fallback': later['fallbacks'] = [{'provider':'gemini','model':'google-backup'}]
        old.routing = {**old.routing, 'preset':'custom', 'bindings':{'continuity_reviewer':binding,
            'extractor':{'provider':'deepseek','model':'model-b'}, 'style_reviewer':later}}
        old.steps = [extracted]
    jobs.execute.run(old_id)
    assert calls == ['count','generate']
    with factory.begin() as s:
        old = s.get(jobs.Run,old_id)
        assert old.stage == 2 and old.steps[-1]['transport'] == 'test'
        old.status = 'succeeded'; old.error = None
        cp = s.scalar(select(stage_checkpoints.StageCheckpoint).where(stage_checkpoints.StageCheckpoint.run_id==old_id))
        plan_id = cp.commitment['plan_id']
        marker = {'origin_run_id':old_id,'plan_id':plan_id,'stage_index':1}
        reused_extractor = {**extracted, 'status':'reused','origin_run_id':old_id,
                            'reused_for_manifest_hash':literature.manifest_hash(source)}
        new = jobs.Run(id=literature.uid(),project_id=old.project_id,scene_id=old.scene_id,kind='review',
                       body_hash='z'*64,request_key='worker-reuse',status='queued',stage=1,fence=0,retry_of=old_id,source=copy.deepcopy(old.source),
                       routing={**copy.deepcopy(old.routing),'review_reuse':marker},steps=[reused_extractor])
        s.add(new); s.flush(); review_reuse.create_intent(s,new,marker); new_id=new.id
    if case == 'disabled':
        monkeypatch.setattr(review_reuse, 'REVIEW_REUSE_ENABLED', False)
    elif case in {'changed_source', 'changed_origin', 'marker_missing', 'marker_corrupt', 'intent_corrupt'}:
        with factory.begin() as s:
            run = s.get(jobs.Run,new_id)
            if case == 'changed_source': run.source = {**run.source,'text':'Подменённый текст.'}
            elif case == 'changed_origin': run.steps = [{**run.steps[0],'origin_run_id':'other'}]
            elif case == 'marker_missing': run.routing = {k:v for k,v in run.routing.items() if k != 'review_reuse'}
            elif case == 'marker_corrupt': run.routing = {**run.routing,'review_reuse':{**marker,'plan_id':'other'}}
            else: s.execute(update(stage_checkpoints.StageReuseIntent).where(stage_checkpoints.StageReuseIntent.run_id==new_id).values(intent_hash='0'*64))
    calls.clear()
    jobs.execute.run(new_id)
    assert calls == []
    with factory() as s:
        run = s.get(jobs.Run,new_id)
        if case != 'success':
            assert run.stage == 1 and run.status != 'succeeded'
            assert s.scalar(select(stage_checkpoints.StageReuseDecision).where(stage_checkpoints.StageReuseDecision.run_id==new_id)) is None
            return
        assert run.stage == 2, (run.status,run.error,run.steps)
        step = run.steps[-1]
        assert step['status'] == 'reused' and step['transport'] == 'test'
        assert step['origin_run_id'] == old_id and step['reuse_decision_id']
        assert review_reuse.valid_materialized(s,run,'continuity_reviewer',step)
        assert s.get(literature.Validation,step['validation_id'])
        # A future style checkpoint may depend on both predecessors, but only
        # after the continuity reuse decision is independently verified.
        origin = s.get(jobs.Run,old_id)
        style_plan = {'role':'style_reviewer', 'predecessor_snapshot':copy.deepcopy(origin.steps[:2])}
        assert review_reuse._verified_predecessor(s,run,origin,style_plan)
        changed = {**step, 'origin_record_hash':'0'*64}
        run.steps = [run.steps[0], changed]
        assert not review_reuse._verified_predecessor(s,run,origin,style_plan)
        run.steps = [run.steps[0], step]
        run.steps = [*run.steps, style]
        assert jobs.recent_verified_reviews(s, run) == [step, style]
        damaged = {**step, 'output': {'findings':[{'quote':'подмена'}]}}
        run.steps = [run.steps[0], damaged, style]
        assert jobs.recent_verified_reviews(s, run) == [style]
        run.steps = [run.steps[0], step]
        revision = s.get(literature.Revision, source['scene_revision_id'])
        selected = {'extractor':run.steps[0], 'continuity_reviewer':step, 'style_reviewer':style}
        assert literature.independent_scene_review(s,run,revision,selected,run.steps)
        selected['continuity_reviewer'] = {**step, 'output':{'findings':[], 'summary':'tampered'}}
        assert not literature.independent_scene_review(s,run,revision,selected,run.steps)
