"""Synthetic local evidence, no provider calls and no executable reuse path."""
import copy
import hashlib
import json
from types import SimpleNamespace
from sqlalchemy import select
from bookfactory import jobs, literature, review_reuse
from bookfactory.stage_checkpoints import StageAttemptPlan, StageAttemptDispatch, prepare_review_attempt, confirm_review_dispatch, finish_review_attempt
from test_stage_checkpoints import setup_run
from test_private_workspace import site  # noqa: F401
from semantic_test_identity import permit_test_identities
from bookfactory.stage_checkpoints import review_content_key


def test_origin_identity_checks_actual_model_against_frozen_route(monkeypatch):
    run = SimpleNamespace(routing={'bindings':{'continuity_reviewer':{'model':'expected'}}})
    monkeypatch.setattr(literature, 'scene_step_identity', lambda *_: {'actual_model':'other'})
    assert review_reuse.origin_identity(run, 'continuity_reviewer', {}) is None
    monkeypatch.setattr(literature, 'scene_step_identity', lambda *_: {'actual_model':'expected'})
    assert review_reuse.origin_identity(run, 'continuity_reviewer', {})['actual_model'] == 'expected'


def test_review_content_key_tracks_inputs_without_attempt_identity():
    plan = {'method':'review-stage-plan-v1', 'project_id':'p', 'scene_id':'s', 'revision_id':'r',
            'stage_index':1, 'role':'continuity_reviewer', 'source_manifest_hash':'source',
            'routing_hash':'routing', 'binding_hash':'binding', 'request_hash':'request',
            'prompt_hash':'prompt', 'schema_hash':None, 'predecessor_hashes':['previous'],
            'request_builder_sha256':'builder', 'run_id':'first', 'fence':1}
    key = review_content_key(plan)
    assert key == review_content_key({**plan, 'run_id':'second', 'fence':99})
    for field in ('project_id','scene_id','revision_id','stage_index','role','source_manifest_hash',
                  'routing_hash','binding_hash','request_hash','prompt_hash','schema_hash',
                  'predecessor_hashes','request_builder_sha256'):
        assert review_content_key({**plan, field:'changed'}) != key


def test_candidate_requires_exact_request_and_live_origin(site, monkeypatch):
    permit_test_identities(monkeypatch)
    factory, old_id, source = setup_run(site, monkeypatch)
    binding = {'provider':'ollama', 'model':'model-a', 'family':'test', 'credential_generation':1}
    extractor = {'role':'extractor', 'status':'succeeded', 'output':{'facts':[]}, 'extraction':{'ids':[], 'rejected':[]}}
    with factory.begin() as s:
        old = s.get(jobs.Run, old_id)
        old.routing = {**old.routing, 'bindings':{'continuity_reviewer':binding}}
        old.steps = [extractor]
    payload, prompt, schema = '{}', 'system', {'type':'object'}
    prepare_review_attempt(old_id, 4, 'continuity_reviewer', binding, payload, prompt, schema)
    confirm_review_dispatch(old_id, 4, payload, prompt, schema)
    with factory.begin() as s:
        old = s.get(jobs.Run, old_id)
        record = {'role':'continuity_reviewer', 'stage_index':1, 'attempt_fence':4, 'status':'succeeded',
                  'output':{'findings':[], 'summary':'ok'}, 'provider':'ollama', 'model':'model-a',
                  'actual_model':'model-a', 'transport':'test',
                  'source_hash':hashlib.sha256(payload.encode()).hexdigest(),
                  'prompt_sha256':hashlib.sha256(prompt.encode()).hexdigest(),
                  'schema_sha256':hashlib.sha256(json.dumps(schema, sort_keys=True).encode()).hexdigest()}
        record['validation_id'] = literature.save_ai_review(s, old.project_id, old.scene_id, source['scene_revision_id'], record['role'], record['output'])
        old.steps = [extractor, dict(record)]
        assert finish_review_attempt(s, old, 4, record)
        old.status = 'succeeded'
        plan = s.scalar(select(StageAttemptPlan).where(StageAttemptPlan.run_id == old_id))
        marker = {'origin_run_id':old_id,'plan_id':plan.id,'stage_index':1}
        current = jobs.Run(id=literature.uid(),project_id=old.project_id,scene_id=old.scene_id,kind='review',
                           body_hash='y'*64,request_key='reuse-test',retry_of=old_id,status='running',stage=1,source=copy.deepcopy(old.source),
                           routing={**copy.deepcopy(old.routing),'review_reuse':marker},steps=[{**extractor, 'status':'reused',
                               'origin_run_id':old_id, 'reused_for_manifest_hash':literature.manifest_hash(source)}])
        s.add(current); s.flush(); review_reuse.create_intent(s,current,marker); current_id=current.id
    # Extraction's independent validator has a separate integration suite; this
    # fixture checks that the reviewer gate invokes it and checks the origin.
    monkeypatch.setattr(jobs, 'valid_reused_extraction', lambda db, run, step: step.get('origin_run_id') == old_id)
    with factory() as s:
        plan = s.scalar(select(StageAttemptPlan).where(StageAttemptPlan.run_id == old_id))
        current = s.get(jobs.Run, current_id)
        assert review_reuse.verified_candidate(s,current,plan.id,'continuity_reviewer',binding,payload,prompt,schema)['origin_run_id'] == old_id
        reused = review_reuse.materialize(s,current,plan.id,'continuity_reviewer',binding,payload,prompt,schema,current.fence)
        assert reused['status'] == 'reused' and reused['origin_run_id'] == old_id
        assert reused['validation_id'] != record['validation_id']
        current.steps = [*current.steps, reused]
        current.stage = 2; current.status = 'succeeded'
        assert review_reuse.valid_materialized(s,current,'continuity_reviewer',reused)
        assert review_reuse.reviewer_identity(s,current,'continuity_reviewer',reused)['actual_model'] == 'model-a'
        damaged = copy.deepcopy(reused); damaged['output']['summary'] = 'изменено'
        assert not review_reuse.valid_materialized(s,current,'continuity_reviewer',damaged)
        assert review_reuse.reviewer_identity(s,current,'continuity_reviewer',damaged) is None
        previous = current.steps
        current.steps = [{**previous[0], 'origin_run_id':'other'}, previous[1]]
        assert not review_reuse.valid_materialized(s,current,'continuity_reviewer',reused)
        current.steps = previous
        new_validation = s.get(literature.Validation,reused['validation_id'])
        original_issues = new_validation.issues
        new_validation.issues = [{'message':'подмена'}]
        assert not review_reuse.valid_materialized(s,current,'continuity_reviewer',reused)
        new_validation.issues = original_issues
        current.steps = current.steps[:1]; current.stage = 1; current.status = 'running'
        assert review_reuse.verified_candidate(s,current,plan.id,'continuity_reviewer',binding,payload+'x',prompt,schema) is None
        assert review_reuse.verified_candidate(s,current,plan.id,'continuity_reviewer',binding,payload,prompt+'x',schema) is None
        assert review_reuse.verified_candidate(s,current,plan.id,'continuity_reviewer',{**binding,'model':'other'},payload,prompt,schema) is None
        current.steps = [{**current.steps[0], 'origin_run_id':'other'}]
        assert review_reuse.verified_candidate(s,current,plan.id,'continuity_reviewer',binding,payload,prompt,schema) is None
        current.steps = [{**current.steps[0], 'origin_run_id':old_id}]
        current.stage = 2
        assert review_reuse.verified_candidate(s,current,plan.id,'continuity_reviewer',binding,payload,prompt,schema) is None
        current.stage = 1
        old = s.get(jobs.Run, old_id)
        old.error = 'any error'
        assert review_reuse.verified_candidate(s,current,plan.id,'continuity_reviewer',binding,payload,prompt,schema) is None
        old.error = None
        s.add(StageAttemptDispatch(id=literature.uid(),project_id=current.project_id,run_id=old_id,
             fence=99,plan_id=plan.id,dispatch={},dispatch_hash='x'*64))
        s.flush()
        assert review_reuse.verified_candidate(s,current,plan.id,'continuity_reviewer',binding,payload,prompt,schema) is None
        current.source = {**current.source, 'text':'changed'}
        assert review_reuse.verified_candidate(s,current,plan.id,'continuity_reviewer',binding,payload,prompt,schema) is None
