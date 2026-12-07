"""Locked runtime proof of a second-cycle review prefix; not a dispatch permit."""
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import select

from . import literature, scene_edit_provenance, scene_stage_evidence, scene_writer_provenance, specialist_source_guard


def valid(db,run,*,active_fence=None,provisional_scope=False,allow_result=False,return_proof=False):
    """Verify current DB effects plus portable stages before quality or its verifier."""
    from . import portable_scene_stage, portable_second_review
    try:
        if (allow_result and active_fence is not None and isinstance(run.steps,list)
            and type(run.stage) is int and len(run.steps)==run.stage+1):
            record=run.steps[-1]
            if (not isinstance(record,dict) or record.get('role') not in {'quality','quality_verifier'}
                or record.get('stage_index')!=run.stage or record.get('status')!='succeeded'): return False
            names=('id','kind','project_id','scene_id','body_hash','status','error','fence','source','routing','stage')
            run=SimpleNamespace(**{key:getattr(run,key) for key in names},steps=run.steps[:-1])
        sequence=run.routing.get('sequence') if isinstance(run.routing,dict) else None
        if (run.error is not None or run.status not in ({'running','pause_requested'} if active_fence is not None else {'queued','paused_user'})
            or active_fence is not None and (type(active_fence) is not int or active_fence!=run.fence)
            or not isinstance(sequence,list) or type(run.stage) is not int or run.stage>=len(sequence)
            or sequence[run.stage] not in {'quality','quality_verifier'} or not isinstance(run.steps,list)
            or len(run.steps)!=run.stage or sequence[:run.stage].count('editor')!=2): return False
        roles=['style_reviewer'] if sequence[run.stage]=='quality' else ['style_reviewer','quality']
        first=run.stage-len(roles)
        if first<1 or sequence[first:run.stage]!=roles: return False
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id)).all()
        results=[]
        for offset,role in enumerate(roles):
            record=run.steps[first+offset]
            kind='review_result' if role=='style_reviewer' else 'quality_result'
            if (not isinstance(record,dict) or record.get('role')!=role or record.get('status')!='succeeded'
                or record.get('stage_index')!=first+offset): return False
            found=[row for row in rows if row.kind==kind and row.project_id==run.project_id
                   and isinstance(row.data,dict) and row.data.get('record')==record]
            if len(found)!=1 or type(found[0].fence) is not int or found[0].fence>run.fence: return False
            results.append(found[0])
        names=('id','kind','project_id','scene_id','body_hash','error','source','routing')
        previous=SimpleNamespace(**{key:getattr(run,key) for key in names},status='running',
                                 stage=first,fence=results[0].fence,steps=run.steps[:first])
        evidence=scene_edit_provenance.valid_second_continuity_predecessor(
            db,previous,active_fence=results[0].fence,provisional_scope=provisional_scope,return_proof=True)
        if not isinstance(evidence,dict): return False
        stages=[]
        for result in results:
            group=[row for row in rows if row.fence==result.fence]
            receipts=[row for row in group if row.kind=='receipt']
            if len(receipts)!=1 or not scene_writer_provenance.provider_receipt(receipts[0].data.get('response')): return False
            bundle=portable_scene_stage._capture_writer_quality_bundle(group)
            bundle['source_fence_history']=specialist_source_guard.archive_snapshot(db,bundle)
            stages.append(bundle)
        continuity=evidence['continuity']; x=evidence['previous']; before=x['previous']
        continuity_results=[entry['data'] for entry in continuity['entries'] if entry.get('kind')=='review_result']
        if len(continuity_results)!=1: return False
        saved=[continuity_results[0].get('validation'),results[0].data.get('validation')]
        if any(not isinstance(item,dict) or not isinstance(item.get('id'),str) for item in saved): return False
        ids=[item['id'] for item in saved]
        if len(set(ids))!=len(ids) or any(isinstance(item,literature.Validation) and item.id in ids
            for collection in (db.dirty,db.new,db.deleted) for item in collection): return False
        with db.no_autoflush:
            reports=db.scalars(select(literature.Validation).where(literature.Validation.id.in_(ids))
                .order_by(literature.Validation.id).with_for_update(skip_locked=True).execution_options(populate_existing=True)).all()
        if len(reports)!=len(ids): return False
        portable_second_review.verify(continuity,stages,before['revision'],x['extractor'],before['original'],before['prior'],
                                      {report.id:report for report in reports})
        starts=[row for row in rows if row.kind=='start' and isinstance(row.data,dict)
                and row.data.get('stage_index')==run.stage]
        if active_fence is None:
            if starts: return False
        elif len(starts)>1 or starts and starts[0].fence!=active_fence: return False
        return {'previous':evidence,'stages':stages} if return_proof else True
    except (HTTPException,ValueError,TypeError,KeyError,AttributeError,IndexError):
        return False
