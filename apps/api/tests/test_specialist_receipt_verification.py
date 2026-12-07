"""Synthetic transport only; never accepted as a real model receipt."""
import copy
import io
import json
import zipfile
from types import SimpleNamespace
import pytest
from bookfactory import literature, scene_lqe_evidence
from test_private_workspace import P, site  # noqa:F401
from test_job_model_trace import trace_job  # noqa:F401
from test_restore_original_ids import client_for, post_archive


def make():
    text='Кот помолчал. Потом улыбнулся.'
    source={'scene_id':'s','scene_revision_id':'rev','text':text,'provider':None}
    binding={'provider':'ollama','model':'reviewer','resolved_model':'reviewer'}
    plan={'source':source,'routing':{'bindings':{'linguist':binding},'configuration':{}},
          'predecessor_snapshot':[],'role':'linguist','binding':binding,
          'request_hash':'request','prompt_hash':'prompt','schema_hash':'schema'}
    output={'coverage':{'criterion':'vocabulary','status':'CHECKED','quote':text,'reason':'Проверено'},
            'checks':[{'name':'spelling','status':'CLEAR'},{'name':'punctuation','status':'CLEAR'}], 'findings':[]}
    raw={'role':'linguist','provider':'ollama','model':'reviewer','actual_model':'reviewer',
         'transport':'test','response_id':'synthetic','raw_response':json.dumps(output,ensure_ascii=False),
         'source_hash':'request','prompt_sha256':'prompt','schema_sha256':'schema'}
    record={**{k:raw[k] for k in ('role','provider','model','actual_model','transport','response_id')},
            'status':'succeeded','output':output,'source_hash':'request','prompt_sha256':'prompt','schema_sha256':'schema',
            'target_revision_id':'rev','source_manifest_hash':literature.manifest_hash(source)}
    revision=SimpleNamespace(id='rev',scene_id='s',text=text,sha256=literature.digest(text))
    return plan,raw,record,revision


def test_synthetic_specialist_receipt_is_exactly_replayed():
    plan,raw,record,revision=make()
    assert scene_lqe_evidence.verify_specialist(plan,raw,record,revision)
    for field in ('actual_model','provider','model','transport','response_id'):
        altered=copy.deepcopy(record); altered[field]='forged'
        with pytest.raises(ValueError): scene_lqe_evidence.verify_specialist(plan,raw,altered,revision)
    altered=copy.deepcopy(raw); altered['raw_response']=altered['raw_response'].replace('Кот помолчал','Другая цитата')
    with pytest.raises(ValueError): scene_lqe_evidence.verify_specialist(plan,altered,record,revision)
    altered=copy.deepcopy(raw); altered['prompt_sha256']='forged'
    with pytest.raises(ValueError): scene_lqe_evidence.verify_specialist(plan,altered,record,revision)


def test_specialist_must_differ_from_actual_writer():
    plan,raw,record,revision=make()
    plan['predecessor_snapshot']=[{'role':'writer','status':'succeeded','provider':'ollama',
                                   'model':'reviewer','actual_model':'reviewer'}]
    with pytest.raises(ValueError): scene_lqe_evidence.verify_specialist(plan,raw,record,revision)


def test_synthetic_specialist_journal_is_archived_as_inert_history(trace_job,monkeypatch,tmp_path):
    from sqlalchemy import select
    from bookfactory import jobs, scene_pipeline_intent, scene_stage_evidence as proof
    client,factory,project,_,old_id,_=trace_job
    monkeypatch.setattr(jobs,'SessionLocal',factory)
    binding={'provider':'ollama','model':'specialist','resolved_model':'specialist','family':'test','fallbacks':[]}
    with factory.begin() as s:
        old=s.get(jobs.Run,old_id); source=jobs.scene_context(s,project,old.scene_id)
        route={'scene_pipeline':scene_pipeline_intent.METHOD,'sequence':['linguist'],
               'bindings':{'linguist':binding},'configuration':{}}
        run=jobs.Run(id=literature.uid(),project_id=project,scene_id=old.scene_id,kind='review',
                     body_hash='synthetic',status='running',stage=0,fence=1,source=source,routing=route,steps=[])
        s.add(run); s.flush(); scene_pipeline_intent.attach(s,run)
        proof.start_attempt(s,run,1,'linguist',binding); run_id=run.id
    proof.prepare(run_id,1,'linguist',binding,'payload','prompt',None)
    proof.dispatch(run_id,1,'payload','prompt',None)
    output={'coverage':{'criterion':'vocabulary','status':'CHECKED','quote':source['text'],'reason':'Проверено'},
            'checks':[{'name':'spelling','status':'CLEAR'},{'name':'punctuation','status':'CLEAR'}], 'findings':[]}
    hashes=proof._hashes('payload','prompt',None)
    raw={'role':'linguist','provider':'ollama','model':'specialist','actual_model':'specialist',
         'transport':'test','response_id':'synthetic','raw_response':json.dumps(output,ensure_ascii=False),
         'source_hash':hashes['request_hash'],'prompt_sha256':hashes['prompt_hash'],'schema_sha256':None}
    proof.receipt(run_id,1,raw)
    record={**{k:raw[k] for k in ('role','provider','model','actual_model','transport','response_id')},
            'status':'succeeded','stage_index':0,'output':output,'source_hash':hashes['request_hash'],
            'prompt_sha256':hashes['prompt_hash'],'schema_sha256':None,
            'target_revision_id':source['scene_revision_id'],'source_manifest_hash':literature.manifest_hash(source)}
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id)
        proof.capture_specialist_result(s,run,1,record)
        run.status='paused_review'; run.steps=[record]; run.stage=1
    exported=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert exported.status_code==200,exported.text
    with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
        data=json.loads(archive.read('project.json'))
    bundles=[h['data']['archived_scene_stage_evidence'] for h in data['history'] if h['kind']=='scene_stage_evidence']
    assert any(any(row['kind']=='special_result' for row in bundle['entries']) for bundle in bundles)
    from bookfactory.archive_full import Archive, validate_archive
    damaged=Archive.model_validate(copy.deepcopy(data))
    history=next(h.data['archived_scene_stage_evidence'] for h in damaged.history if h.kind=='scene_stage_evidence')
    history['entries']=[entry for entry in history['entries'] if entry['kind']!='special_result']
    with pytest.raises(ValueError): validate_archive(damaged,allow_original_canon=True)
    restored,engine=client_for(tmp_path/'specialist.db')
    try:
        result=post_archive(restored,exported.content)
        assert result.status_code==201,result.text
        with engine.connect() as conn:
            assert conn.execute(select(jobs.Run.id)).first() is None
            assert conn.execute(select(proof.SceneStageEvidence.id)).first() is None
    finally:
        restored.close(); engine.dispose()
