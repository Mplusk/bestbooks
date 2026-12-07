"""Disposable PostgreSQL branch ancestry checks; no provider requests."""
from uuid import uuid4
import pytest
from bookfactory import jobs, literature, scene_branch_contract, scene_pipeline_intent, specialist_source_guard
from bookfactory.branches import Branch, BranchHead
from test_postgres_integration import postgres  # noqa:F401
from test_semantic_source_guard_postgres import seed
from test_style_confirmation_journal_postgres import install


def test_branch_snapshot_tracks_ancestry_parent_and_current_head(postgres,monkeypatch):
    install(postgres,monkeypatch); ids,run_id=seed(postgres)
    monkeypatch.setattr(specialist_source_guard,'ENABLED',True)
    project,_,scene_id=ids[0]
    with postgres.begin() as db:
        root=literature.Revision(id=str(uuid4()),scene_id=scene_id,text='Старая сцена',
                                  sha256=literature.digest('Старая сцена'))
        db.add(root); db.flush()
        draft=literature.Revision(id=str(uuid4()),scene_id=scene_id,parent_id=root.id,text='Черновик',
                                   sha256=literature.digest('Черновик'))
        db.add(draft); db.flush()
        parent=Branch(id=str(uuid4()),project_id=project,title='main',is_main=True,parent_snapshot={})
        db.add(parent); db.flush()
        snapshot={scene_id:{'draft_revision_id':root.id,'accepted_revision_id':root.id}}
        branch=Branch(id=str(uuid4()),project_id=project,title='child',is_main=False,parent_id=parent.id,
                      parent_snapshot=snapshot)
        db.add(branch); db.flush()
        db.add_all([BranchHead(branch_id=parent.id,scene_id=scene_id,draft_revision_id=root.id,accepted_revision_id=root.id),
                    BranchHead(branch_id=branch.id,scene_id=scene_id,draft_revision_id=draft.id,accepted_revision_id=root.id)])
        run=db.get(jobs.Run,run_id); run.source={'branch_id':branch.id,'scene_revision_id':draft.id,
            'project_id':project,'scene_id':scene_id,'text':draft.text}
        run.routing={'scene_pipeline':scene_pipeline_intent.METHOD,'scene_branch_pipeline':scene_branch_contract.METHOD,
                     'sequence':[],'bindings':{}}
        db.flush(); branch_id=branch.id; parent_id=parent.id; draft_id=draft.id; root_id=root.id
    with postgres.begin() as db:
        run=db.get(jobs.Run,run_id); saved=scene_branch_contract.capture(db,run)
        assert scene_branch_contract.current(db,run,saved)
        scene_pipeline_intent.attach(db,run)
        assert scene_pipeline_intent.valid(db,run)
        from bookfactory.portable_scene_pipeline_intent import capture as capture_intent
        intent=db.query(scene_pipeline_intent.ScenePipelineIntent).filter_by(run_id=run_id).one()
        portable=capture_intent(db,intent,run,db.get(literature.Revision,draft_id))
        assert portable['intent']['branch_ancestry']==saved
        revisions={x.id:x for x in db.query(literature.Revision).all()}
        assert scene_branch_contract.verify_archive(saved,revisions)
        with pytest.raises(ValueError):
            scene_branch_contract.verify_archive(saved,{draft_id:revisions[draft_id]})
        damaged={**saved,'initial_ancestry':[dict(x) for x in saved['initial_ancestry']]}
        damaged['initial_ancestry'][0]['sha256']='0'*64
        with pytest.raises(ValueError): scene_branch_contract.verify_archive(damaged,revisions)
    with postgres.begin() as db:
        next_rev=literature.Revision(id=str(uuid4()),scene_id=scene_id,parent_id=draft_id,text='Новый текст',
                                      sha256=literature.digest('Новый текст'))
        db.add(next_rev); db.flush()
        head=db.get(BranchHead,(branch_id,scene_id)); head.draft_revision_id=next_rev.id
        run=db.get(jobs.Run,run_id); run.source={**run.source,'scene_revision_id':next_rev.id,'text':next_rev.text}; db.flush()
        assert scene_branch_contract.current(db,run,saved)
    with postgres.begin() as db:
        head=db.get(BranchHead,(parent_id,scene_id)); head.draft_revision_id=draft_id; db.flush()
        assert not scene_branch_contract.current(db,db.get(jobs.Run,run_id),saved)
        head.draft_revision_id=root_id; db.flush()
        head=db.get(BranchHead,(branch_id,scene_id)); head.accepted_revision_id=draft_id; db.flush()
        assert not scene_branch_contract.current(db,db.get(jobs.Run,run_id),saved)
