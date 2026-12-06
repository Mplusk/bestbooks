"""Full archive round-trip with two synthetic test-transport responses."""
import copy
import hashlib
import io
import json
import zipfile
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker
from bookfactory import literature, lqe_regression, semantic_pair_runner, archive_full
from bookfactory.history import ArchiveHistory
from bookfactory.semantic_diff_evidence import build_source
from bookfactory.semantic_pair_tasks import SemanticPairTask
from semantic_test_identity import permit_test_identities
from test_lqe_regression import passing_review
from test_restore_original_ids import client_for, post_archive


def project_json(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as z: return json.loads(z.read('project.json'))


def test_completed_semantic_pair_survives_two_archives_inertly(tmp_path,monkeypatch):
    permit_test_identities(monkeypatch)
    source,source_engine=client_for(tmp_path/'pair-source.db'); target,target_engine=client_for(tmp_path/'pair-target.db')
    source_factory=sessionmaker(source_engine,expire_on_commit=False); target_factory=sessionmaker(target_engine,expire_on_commit=False)
    try:
        project=source.post('/api/v1/projects',json={'title':'Мир'}).json()['id']
        book=source.post(f'/api/v1/projects/{project}/books',json={'title':'Книга'}).json()['id']
        scene=source.post(f'/api/v1/projects/{project}/books/{book}/scenes',json={'title':'Сцена','text':'Тим хотел уйти.'}).json()
        path=f'/api/v1/projects/{project}/scenes/{scene["id"]}'
        updated=source.put(path,json={'text':'Тим ушёл.','expected_revision_id':scene['revision_id']}).json()
        with source_factory.begin() as db:
            old=db.get(literature.Revision,scene['revision_id']); new=db.get(literature.Revision,updated['revision_id'])
            context={'project_id':project,'scene_id':scene['id'],'scene_revision_id':new.id,'branch_id':None,'text':new.text}
            snapshot=build_source(project,scene['id'],None,old,new,new.id,context)
            pair=lqe_regression.blind_pair(old.text,new.text,[],{},'B')
            output=passing_review(pair,'B')
            comparison=lqe_regression.evaluate_pair(old.text,new.text,[],'B',output,require_fix=False)
            assert comparison['status']!='INCONCLUSIVE'
            routes={'continuity_reviewer':{'provider':'ollama','model':'model-a','family':'x'},
                    'style_reviewer':{'provider':'deepseek','model':'model-b','family':'x'}}
            hashes=semantic_pair_runner._manifest(pair,{})
            attempts=[]
            for i,binding in enumerate(routes.values()):
                plan={'index':i,'source_manifest_hash':literature.manifest_hash(snapshot),**hashes,'route':binding,'method':'semantic-pair-advisory-v1'}
                record={'role':semantic_pair_runner.ROLE,'status':'succeeded','provider':binding['provider'],'model':binding['model'],
                        'actual_model':binding['model'],'transport':'test','output':copy.deepcopy(output),**hashes}
                attempts.append({'state':'completed','plan':plan,'record':record,'comparison':comparison})
            result={'method':'semantic-pair-advisory-v1','status':'needs_review','source':snapshot,
                    'evidence':[{k:v for k,v in item.items() if k!='state'} for item in attempts],
                    'can_reuse_checks':False,'canonical':False}
            task_id=literature.uid()
            db.add(SemanticPairTask(id=task_id,project_id=project,scene_id=scene['id'],request_key='synthetic',body_hash='x'*64,
                status='succeeded',snapshot=snapshot,routes=routes,configuration={},attempts=attempts,result=result,error=None,
                created_at=1,due=0,lease=0,fence=1))
        export=f'/api/v1/projects/{project}/archive-export'
        assert source.get(export).status_code==409
        data=source.get(export+'?include_evidence=true'); assert data.status_code==200,data.text
        before=project_json(data.content)
        history=next(h for h in before['history'] if h['kind']=='semantic_pair')
        bundle=history['data']['archived_semantic_pair']
        assert [x['record']['transport'] for x in bundle['attempts']]==['test','test']
        with zipfile.ZipFile(io.BytesIO(data.content)) as z: entries={name:z.read(name) for name in z.namelist()}
        damaged=copy.deepcopy(before)
        altered=next(h['data']['archived_semantic_pair'] for h in damaged['history'] if h['kind']=='semantic_pair')
        altered['attempts'][0]['record']['output']['dimensions'][0]['quote_b']='выдуманная цитата'
        altered['result']['evidence'][0]['record']['output']['dimensions'][0]['quote_b']='выдуманная цитата'
        model=archive_full.Archive.model_validate(damaged); payload=model.model_dump_json().encode()
        manifest=json.loads(entries['manifest.json']); manifest['sha256']=hashlib.sha256(payload).hexdigest()
        manifest['content_sha256']=archive_full.content_hash(model)
        entries['project.json']=payload; entries['manifest.json']=json.dumps(manifest).encode()
        forged=io.BytesIO()
        with zipfile.ZipFile(forged,'w',zipfile.ZIP_DEFLATED) as z:
            for name,value in entries.items(): z.writestr(name,value)
        assert post_archive(target,forged.getvalue()).status_code in {400,409,422}
        restored=post_archive(target,data.content); assert restored.status_code==201,restored.text
        with target_factory() as db:
            assert db.get(SemanticPairTask,task_id) is None
            inert=db.scalar(select(ArchiveHistory).where(ArchiveHistory.kind=='semantic_pair'))
            assert inert and inert.data['archived_semantic_pair']==bundle
        repeated=target.get(export+'?include_evidence=true'); assert repeated.status_code==200,repeated.text
        after=project_json(repeated.content)
        assert [h for h in after['history'] if h['kind']=='semantic_pair']==[h for h in before['history'] if h['kind']=='semantic_pair']
    finally:
        source.close();target.close();source_engine.dispose();target_engine.dispose()
