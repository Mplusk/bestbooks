"""Synthetic end-to-end archive path: model provenance is deliberately mocked."""

from copy import deepcopy
import io
import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace
import zipfile

import pytest
from sqlalchemy import create_engine, delete, select, text, update
from fastapi import HTTPException
from sqlalchemy.orm import Session

from bookfactory import literature, branches, jobs, semantic_diff_guard, semantic_guard_bundle, archive_full, lqe_independent, semantic
from bookfactory.canon_fact_link import CanonFactLink
from test_private_workspace import site, login, P  # noqa:F401
from test_restore_original_ids import client_for, post_archive


def test_real_review_gate_rejects_test_transport():
    source = {'project_id':'project','scene_id':'scene','scene_revision_id':'revision','text':'Текст'}
    bindings = {role:{'provider':provider,'model':role} for role,provider in
                [('extractor','ollama'),('continuity_reviewer','deepseek'),('style_reviewer','openai')]}
    steps = [{'role':role,'status':'succeeded','target_revision_id':'revision',
              'source_manifest_hash':literature.manifest_hash(source),'transport':'test',
              'provider':route['provider'],'model':route['model'],'actual_model':route['model']}
             for role,route in bindings.items()]
    run = SimpleNamespace(source=source,steps=steps,routing={'bindings':bindings})
    # No identity or review verifier is replaced here; this is never a real call.
    with pytest.raises(ValueError,match='unverified_model'):
        semantic_diff_guard._selected(run,'revision')


def test_link_migration_protects_rows_at_database_level(tmp_path, monkeypatch):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    path = Path(__file__).parents[1] / 'alembic' / 'versions' / '0065_canon_fact_revision_links.py'
    spec = importlib.util.spec_from_file_location('canon_fact_link_migration', path)
    migration = importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
    assert migration.down_revision == '0064_review_reuse_chain'
    engine = create_engine(f'sqlite:///{tmp_path / "migration.db"}')
    try:
        with engine.begin() as conn:
            for name in ('literature_projects','literature_scenes','literature_revisions','literature_validations'):
                conn.execute(text(f'CREATE TABLE {name} (id VARCHAR(36) PRIMARY KEY)'))
            monkeypatch.setattr(migration, 'op', Operations(MigrationContext.configure(conn)))
            migration.upgrade()
            conn.execute(text("INSERT INTO canon_fact_revision_links VALUES "
                "('id','project','scene','before','after','old-report','new-report','{}','hash')"))
            from sqlalchemy.exc import IntegrityError
            with pytest.raises(IntegrityError, match='immutable'):
                conn.execute(text("UPDATE canon_fact_revision_links SET evidence_sha256='changed'"))
            with pytest.raises(IntegrityError, match='immutable'):
                conn.execute(text('DELETE FROM canon_fact_revision_links'))
            with pytest.raises(RuntimeError, match='Cannot discard'):
                migration.downgrade()
    finally:
        engine.dispose()


@pytest.mark.parametrize('automatic', [False, True])
def test_link_preserves_fact_and_archive_restores_inert_evidence(site, monkeypatch, tmp_path, automatic):
    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P+'/projects', json={'title':'Мир'}).json()['id']
    book = client.post(P+f'/projects/{project}/books', json={'title':'Книга'}).json()['id']
    quote = 'Письмо лежало на столе.'
    text = quote + ' ' + 'x'*100
    scene = client.post(P+f'/projects/{project}/books/{book}/scenes', json={'title':'Сцена','text':text}).json()
    following = client.post(P+f'/projects/{project}/books/{book}/scenes', json={
        'title':'После', 'text':'Затем Тим вернулся.'}).json()
    item = {'subject':'Письмо', 'predicate':'location', 'value':'стол', 'quote':quote,
            'modality':'narrated_observation', 'holder':None, 'basis_event_id':None}
    with factory.begin() as db:
        branch = branches.main_branch(db, project)
        old_ids = literature.save_ai_extractions(db, project, scene['id'], scene['revision_id'], [item])['ids']
        db.get(literature.Fact, old_ids[0]).status = 'accepted'
        row = db.get(literature.Scene, scene['id']); row.accepted_revision_id = row.revision_id
        db.get(branches.BranchHead, (branch.id, scene['id'])).accepted_revision_id = row.revision_id
        old_report = literature.Validation(id=literature.uid(), project_id=project, scene_id=scene['id'],
            revision_id=row.revision_id, status='PASS', issues=[], coverage={'canon_fact_ids':old_ids})
        db.add(old_report); db.flush()
        commit = branches.CanonCommit(id=literature.uid(), project_id=project, branch_id=branch.id,
            scene_id=scene['id'], revision_id=row.revision_id, validation_id=old_report.id,
            snapshot={}, fact_ids=old_ids)
        db.add(commit); branch.canon_head_id=commit.id
        db.add_all([semantic.SceneScope(scene_id=scene['id'],project_id=project,at=1,reading_order=1,layer='reality'),
                    semantic.SceneScope(scene_id=following['id'],project_id=project,at=2,reading_order=2,layer='reality')])
        old_report_id=old_report.id; commit_id=commit.id
    updated = client.put(P+f'/projects/{project}/scenes/{scene["id"]}', json={
        'text':text[:-1]+'y', 'expected_revision_id':scene['revision_id']}).json()
    with factory.begin() as db:
        new_ids = literature.save_ai_extractions(db, project, scene['id'], updated['revision_id'], [item])['ids']
        source = jobs.scene_context(db,project,scene['id'])
        report = literature.Validation(id=literature.uid(), project_id=project, scene_id=scene['id'],
            revision_id=updated['revision_id'], status='PASS', issues=[], coverage={'canon_fact_ids':new_ids,
                'kind':'final_validation','branch_id':None,'not_run':[],'base_canon_head_id':commit_id,
                'source_manifest_hash':literature.manifest_hash(source)})
        db.add(report); db.flush(); new_report_id=report.id
    monkeypatch.setattr(semantic_diff_guard, 'assess', lambda *args: {'observation':'matching_reviewed_extractions'})
    monkeypatch.setattr(semantic_diff_guard, '_review', lambda db,p,s,rev,rid: (SimpleNamespace(id=rid), {}))
    def fake_capture(db, run, report):
        fact = db.get(literature.Fact, report.coverage['canon_fact_ids'][0])
        return {'transport':'test', 'proposals':[{key:deepcopy(getattr(fact,key))
            for key in semantic_guard_bundle.FACT_FIELDS}]}
    monkeypatch.setattr(semantic_guard_bundle, 'capture', fake_capture)
    monkeypatch.setattr(semantic_guard_bundle, 'verify', lambda *args: {'status':'stale'})
    monkeypatch.setattr(semantic_guard_bundle, 'compare', lambda *args: {
        'extracted_fact_values_match':True,'context_bytes_match':True,'within_five_percent':True})
    url = P+f'/projects/{project}/scenes/{scene["id"]}/canon-fact-correspondence'
    params = {'before_revision_id':scene['revision_id'],'after_revision_id':updated['revision_id'],
              'before_report_id':old_report_id,'after_report_id':new_report_id}
    # A report with the newer fact-state evidence must not produce a link until
    # its distinct portable evidence path has been integrated and tested.
    for identifier in (old_report_id,new_report_id):
        with factory.begin() as db:
            state_report = db.get(literature.Validation,identifier)
            original_coverage = dict(state_report.coverage)
            state_report.coverage = {**original_coverage,'fact_states':[]}
        rejected = client.post(url,params=params)
        assert rejected.status_code == 409 and 'архив доказательств' in rejected.json()['detail']
        with factory.begin() as db:
            db.get(literature.Validation,identifier).coverage = original_coverage
            assert db.scalars(select(CanonFactLink)).all() == []
    original_commit = Session.commit
    def fail_after_link_flush(db):
        if any(isinstance(obj, CanonFactLink) for obj in db.new):
            db.flush()
            raise RuntimeError('synthetic failure after link insert')
        return original_commit(db)
    with monkeypatch.context() as fault:
        fault.setattr(Session, 'commit', fail_after_link_flush)
        with pytest.raises(RuntimeError, match='synthetic failure'):
            client.post(url, params=params)
    with factory() as db:
        assert db.scalars(select(CanonFactLink)).all() == []
        assert db.get(literature.Fact,old_ids[0]).status == 'accepted'
        assert db.get(literature.Fact,new_ids[0]).status == 'proposal'
        assert db.get(literature.Scene,scene['id']).accepted_revision_id == scene['revision_id']
    saved_id = None
    if not automatic:
        saved = client.post(url, params=params)
        assert saved.status_code == 201, saved.text
        assert saved.json()['can_reuse_checks'] is False
        saved_id = saved.json()['id']
    monkeypatch.setattr(literature,'require_current_scene_review_method',lambda *_:None)
    monkeypatch.setattr(lqe_independent,'require_latest_for_acceptance',lambda *_:None)
    if automatic:
        from bookfactory import canon_fact_link
        def fail_after_automatic_link(*_args):
            raise ValueError('synthetic acceptance failure')
        with monkeypatch.context() as fault:
            fault.setattr(canon_fact_link,'acceptance_facts',fail_after_automatic_link)
            with factory() as db:
                with pytest.raises(HTTPException):
                    literature.accept_scene(project,scene['id'],literature.Accept(
                        expected_revision_id=updated['revision_id'],check_id=new_report_id,
                        expected_canon_head_id=commit_id),db)
                assert db.scalars(select(CanonFactLink)).all() == []
            aborted = client.post(P+f'/projects/{project}/scenes/{scene["id"]}/accept', json={
                'expected_revision_id':updated['revision_id'],'check_id':new_report_id,
                'expected_canon_head_id':commit_id})
        assert aborted.status_code == 409
        with factory() as db:
            assert db.scalars(select(CanonFactLink)).all() == []
            assert db.get(literature.Scene,scene['id']).accepted_revision_id == scene['revision_id']
            assert db.get(literature.Fact,old_ids[0]).status == 'accepted'
    from bookfactory.canon_fact_link import acceptance_facts
    if not automatic:
        with factory() as db:
            pair, facts = acceptance_facts(db, project, scene['id'], db.get(literature.Revision,scene['revision_id']),
                db.get(literature.Revision,updated['revision_id']), db.get(literature.Validation,new_report_id),
                branches.main_branch(db,project), old_ids)
            assert pair.id == saved_id and [fact.id for fact in facts] == old_ids
    result = client.post(P+f'/projects/{project}/scenes/{scene["id"]}/accept', json={
        'expected_revision_id':updated['revision_id'],'check_id':new_report_id,
        'expected_canon_head_id':commit_id})
    assert result.status_code == 200, result.text
    with factory() as db:
        links = db.scalars(select(CanonFactLink)).all()
        assert len(links) == 1
        saved_id = links[0].id
        assert links[0].evidence['before_review']['transport'] == 'test'
        assert links[0].evidence['after_review']['transport'] == 'test'
        branch = branches.main_branch(db,project)
        assert db.get(branches.CanonCommit,branch.canon_head_id).fact_ids == old_ids
        assert db.get(literature.Fact,old_ids[0]).status == 'accepted'
        assert db.get(literature.Fact,new_ids[0]).status == 'proposal'
        assert db.get(literature.Scene,scene['id']).accepted_revision_id == updated['revision_id']
        assert [f['id'] for f in jobs.scene_context(db,project,following['id'])['canon']] == old_ids
        latest_head = branch.canon_head_id
        from bookfactory.canon_fact_link import require_fact_not_carried
        for identifier in (old_ids[0], new_ids[0]):
            with pytest.raises(HTTPException, match='Изменение перенесённого факта'):
                require_fact_not_carried(db,project,identifier)
    work_branch = client.post(P+f'/projects/{project}/branches',json={'title':'Рабочая'}).json()
    with factory() as db:
        assert [f['id'] for f in jobs.scene_context(db,project,following['id'],work_branch['id'])['canon']] == old_ids
    # Batch-Draft may use a carried fact only through the same verified lineage
    # as the scene-context builder. No provider calls occur in this fixture.
    from bookfactory.batch_draft_guard import validate_independent_source
    with factory() as db:
        source = jobs.scene_context(db, project, following['id'], work_branch['id'])
        batch = SimpleNamespace(project_id=project, source=source, routing={'writer_context': {
            'method':'writer-context-v1','previous_scene':None,'prior_scene_summaries':[]}})
        validate_independent_source(db, batch)
        nested = db.begin_nested()
        db.execute(update(CanonFactLink).where(CanonFactLink.id == saved_id).values(evidence_sha256='0'*64))
        db.expire_all()
        with pytest.raises(ValueError, match='Контекст пакетного черновика не подтверждён'):
            validate_independent_source(db, batch)
        nested.rollback()
    with factory() as db:
        nested = db.begin_nested()
        db.get(branches.Branch,work_branch['id']).canon_head_id = None
        db.flush()
        with pytest.raises(HTTPException, match='Снимок рабочей ветки отличается'):
            jobs.scene_context(db,project,following['id'],work_branch['id'])
        nested.rollback()
    with factory() as db:
        nested = db.begin_nested()
        db.execute(update(CanonFactLink).where(CanonFactLink.id == saved_id).values(evidence_sha256='0'*64))
        db.expire_all()
        with pytest.raises(HTTPException, match='Не подтверждены перенесённые факты'):
            jobs.scene_context(db,project,following['id'])
        nested.rollback()
    with factory() as db:
        nested = db.begin_nested()
        db.execute(delete(CanonFactLink).where(CanonFactLink.id == saved_id))
        db.expire_all()
        with pytest.raises(HTTPException, match='Нет единственной связи'):
            jobs.scene_context(db,project,scene['id'])
        nested.rollback()
    appended = client.post(P+f'/projects/{project}/scenes/{scene["id"]}/canon-append', json={
        'expected_revision_id':updated['revision_id'],'check_id':new_report_id,
        'expected_canon_head_id':latest_head,'fact_ids':new_ids})
    assert appended.status_code == 409 and 'отдельное сохранение связей' in appended.json()['detail']
    repeat = client.put(P+f'/projects/{project}/scenes/{scene["id"]}', json={
        'text':text[:-2]+'zz', 'expected_revision_id':updated['revision_id']}).json()
    with factory.begin() as db:
        third_ids = literature.save_ai_extractions(db,project,scene['id'],repeat['revision_id'],[item])['ids']
        source = jobs.scene_context(db,project,scene['id'])
        repeat_report = literature.Validation(id=literature.uid(),project_id=project,scene_id=scene['id'],
            revision_id=repeat['revision_id'],status='PASS',issues=[],coverage={
                'kind':'final_validation','branch_id':None,'not_run':[],'base_canon_head_id':latest_head,
                'source_manifest_hash':literature.manifest_hash(source),'canon_fact_ids':third_ids})
        db.add(repeat_report); db.flush(); repeat_report_id=repeat_report.id
    accept_url = P+f'/projects/{project}/scenes/{scene["id"]}/accept'
    accept_body = {'expected_revision_id':repeat['revision_id'],'check_id':repeat_report_id,
                   'expected_canon_head_id':latest_head}
    if os.getenv('BOOKFACTORY_TEST_POSTGRES'):
        from concurrent.futures import ThreadPoolExecutor, TimeoutError
        from threading import Event
        locked, started, release = Event(), Event(), Event()
        def wait_inside_review(*_args):
            locked.set()
            assert release.wait(10)
        def second_request():
            started.set()
            return client.post(accept_url,json=accept_body)
        with monkeypatch.context() as race:
            race.setattr(literature,'require_current_scene_review_method',wait_inside_review)
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(client.post,accept_url,json=accept_body)
                assert locked.wait(10)
                second = pool.submit(second_request)
                assert started.wait(10)
                try:
                    second.result(timeout=0.3)
                    raise AssertionError('second acceptance did not wait for the project lock')
                except TimeoutError:
                    pass
                finally:
                    release.set()
                results = [first.result(timeout=15), second.result(timeout=15)]
            assert sorted(result.status_code for result in results) == [200,409]
    else:
        repeat_accept = client.post(accept_url,json=accept_body)
        assert repeat_accept.status_code == 200, repeat_accept.text
    with factory() as db:
        link_chain = db.scalars(select(CanonFactLink)).all()
        assert len(link_chain) == 2
        second = next(link for link in link_chain if link.after_revision_id == repeat['revision_id'])
        assert second.evidence['version'] == 'canon-fact-correspondence-v2'
        assert second.evidence['predecessor_link_id'] == saved_id
        assert db.get(literature.Fact,old_ids[0]).status == 'accepted'
        assert db.get(literature.Fact,new_ids[0]).status == 'proposal'
        assert db.get(literature.Fact,third_ids[0]).status == 'proposal'
        assert db.get(branches.CanonCommit,branches.main_branch(db,project).canon_head_id).fact_ids == old_ids
        assert [f['id'] for f in jobs.scene_context(db,project,following['id'])['canon']] == old_ids
        for identifier in (old_ids[0], new_ids[0], third_ids[0]):
            with pytest.raises(HTTPException, match='Изменение перенесённого факта'):
                require_fact_not_carried(db,project,identifier)
    with factory() as db:
        nested = db.begin_nested()
        db.execute(delete(CanonFactLink).where(CanonFactLink.id == saved_id))
        db.expire_all()
        with pytest.raises(HTTPException, match='Не подтверждены перенесённые факты'):
            jobs.scene_context(db,project,following['id'])
        nested.rollback()
    with factory() as db:
        with pytest.raises(HTTPException, match='Снимок рабочей ветки отличается'):
            jobs.scene_context(db,project,following['id'],work_branch['id'])
    # A separate scene adds a synthetic auto-state origin to the very same
    # archive. Only test-labelled model identities/transport are substituted.
    from combined_archive_fixture import add_state_origin, add_checkpoint, add_reused_extractor
    state_extra=add_state_origin(client,factory,project,book,monkeypatch)
    with factory() as db:
        state_fact=db.get(literature.Fact,state_extra['fact_id'])
        with pytest.raises(ValueError,match='Перенос автоматически принятого состояния'):
            acceptance_facts(db,project,state_extra['scene_id'],None,None,None,None,[state_fact.id])
        assert state_fact.status=='accepted'
        assert db.get(branches.CanonCommit,state_extra['commit_id']).auto_state_fact_ids==[state_fact.id]
    checkpoint_run=add_checkpoint(factory,project,following['id'],monkeypatch)
    reused=add_reused_extractor(client,factory,project,book,monkeypatch)
    carry_id=None
    if not automatic:
        # Structural archive test only: these are synthetic summaries, not
        # real model receipts and never an authorization to reuse a check.
        from bookfactory import campaigns
        from bookfactory.chapter_audits import ChapterAudit
        from bookfactory.literary_carry_record import LiteraryCarryRecord
        from bookfactory.history import ArchiveHistory
        from bookfactory import semantic_pair_archive
        monkeypatch.setattr(semantic_pair_archive,'verify_package',lambda *_:True)
        chapter=client.post(P+f'/projects/{project}/books/{book}/chapters',json={'title':'Соседняя глава'}).json()
        with factory.begin() as db:
            audit=ChapterAudit(id=literature.uid(),project_id=project,chapter_id=chapter['id'],branch_id=branch.id,
                status='PASS',binding={'provider':'ollama','model':'synthetic'},manifest={},manifest_sha256='0'*64)
            db.add(audit); db.flush()
            pair_id=literature.uid()
            old_revision=db.get(literature.Revision,scene['revision_id']); new_revision=db.get(literature.Revision,updated['revision_id'])
            import hashlib
            pair_result={'status':'synthetic','transport':'test'}
            pair_source={'method':'semantic-fact-no-difference-v1','before_revision_id':old_revision.id,
                'after_revision_id':new_revision.id,'before_report_id':old_report_id,'after_report_id':new_report_id}
            pair_bundles=[{'report':{'id':rid},'proposals':[{key:deepcopy(getattr(db.get(literature.Fact,fid),key))
                for key in semantic_guard_bundle.FACT_FIELDS}]} for rid,fid in ((old_report_id,old_ids[0]),(new_report_id,new_ids[0]))]
            pair={'id':pair_id,'project_id':project,'scene_id':scene['id'],'snapshot_hash':'synthetic-hash',
                'result':pair_result,'snapshot':{'branch_id':None,'before_revision_id':old_revision.id,
                    'after_revision_id':new_revision.id,'before_text':old_revision.text,'after_text':new_revision.text,
                    'before_sha256':old_revision.sha256,'after_sha256':new_revision.sha256,
                    'before_raw_sha256':hashlib.sha256(old_revision.text.encode()).hexdigest(),
                    'after_raw_sha256':hashlib.sha256(new_revision.text.encode()).hexdigest(),
                    'fact_review_source':pair_source,'fact_review_bundles':pair_bundles}}
            db.add(ArchiveHistory(id=pair_id,project_id=project,kind='semantic_pair',data={'archived_semantic_pair':pair}))
            proof={'version':'live-neighbor-literary-proof-v1','project_id':project,'audit_id':audit.id,
                'chapter_id':chapter['id'],'changed_scene_id':scene['id'],'old_canon_head_id':commit_id,
                'new_canon_head_id':latest_head,'source_commit_id':commit_id,
                'before_revision_id':scene['revision_id'],'after_revision_id':updated['revision_id'],
                'fact_link_id':saved_id,'live_audit':{'transport':'test'},'can_reuse_checks':False,
                'semantic_pair':{'task_id':pair_id,'snapshot_hash':'synthetic-hash','result_hash':literature.manifest_hash(pair_result)}}
            carry=LiteraryCarryRecord(id=literature.uid(),project_id=project,audit_id=audit.id,
                new_canon_head_id=latest_head,proof=proof,proof_hash=literature.manifest_hash(proof))
            db.add(carry); carry_id=carry.id
    export = P+f'/projects/{project}/archive-export'
    assert client.get(export).status_code == 409
    archive = client.get(export+'?include_evidence=true')
    assert archive.status_code == 200, archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
        imported = archive_full.Archive.model_validate_json(zipped.read('project.json'))
    assert any(h.kind=='auto_fact_state_origin' for h in imported.history)
    assert any(h.kind=='stage_attempt' for h in imported.history)
    if carry_id:
        carry=next(h.data['archived_literary_carry'] for h in imported.history if h.kind=='literary_carry')
        assert carry['id']==carry_id and carry['proof']['can_reuse_checks'] is False
        altered=imported.model_copy(deep=True)
        evidence=next(h.data['archived_literary_carry'] for h in altered.history if h.kind=='literary_carry')
        evidence['proof']['new_canon_head_id']='forged'
        evidence['proof_hash']=literature.manifest_hash(evidence['proof'])
        with pytest.raises(ValueError): archive_full.validate_archive(altered,allow_original_canon=True)
        altered=imported.model_copy(deep=True)
        evidence=next(h.data['archived_literary_carry'] for h in altered.history if h.kind=='literary_carry')
        evidence['project_id']=evidence['proof']['project_id']='other-project'
        evidence['proof_hash']=literature.manifest_hash(evidence['proof'])
        with pytest.raises(ValueError): archive_full.validate_archive(altered,allow_original_canon=True)
        altered=imported.model_copy(deep=True)
        altered.history=[entry for entry in altered.history if entry.kind!='semantic_pair']
        with pytest.raises(ValueError,match='Литературное доказательство не связано'):
            archive_full.validate_archive(altered,allow_original_canon=True)
    reused_report=next(r for r in imported.validations if r.id==reused['report_id'])
    reused_bundle=reused_report.coverage['archived_story_event_bundle']
    assert reused_bundle['format']=='story-event-reused-extractor-v2'
    assert reused_bundle['extractor_reuse']['record']['transport']=='test'
    forged = imported.model_copy(deep=True)
    forged_link = forged.canon_fact_revision_links[0]
    forged_link.evidence['pairs'][0]['after']['quote'] = 'Подменённая цитата'
    forged_link.evidence_sha256 = literature.manifest_hash(forged_link.evidence)
    with pytest.raises(ValueError,match='Цитаты не соответствуют'):
        archive_full.validate_archive(forged, allow_original_canon=True)
    removed = imported.model_copy(deep=True)
    removed.canon_fact_revision_links = []
    with pytest.raises(ValueError,match='нет подтверждённой связи|Литературное доказательство не связано'):
        archive_full.validate_archive(removed, allow_original_canon=True)
    missing_state=imported.model_copy(deep=True)
    missing_state.history=[h for h in missing_state.history if h.kind!='auto_fact_state_origin']
    with pytest.raises(ValueError,match='Неполная история автопринятия'):
        archive_full.validate_archive(missing_state,allow_original_canon=True)
    forged_stage=imported.model_copy(deep=True)
    stage=next(h.data['archived_stage_attempt'] for h in forged_stage.history if h.kind=='stage_attempt')
    stage['completed']['record']['output']['summary']='forged'
    with pytest.raises(ValueError): archive_full.validate_archive(forged_stage,allow_original_canon=True)
    forged_reuse=imported.model_copy(deep=True)
    proof=next(r for r in forged_reuse.validations if r.id==reused['report_id']).coverage['archived_story_event_bundle']
    proof['extractor_reuse']['record']['source_hash']='0'*64
    with pytest.raises(ValueError): archive_full.validate_archive(forged_reuse,allow_original_canon=True)
    without_predecessor = imported.model_copy(deep=True)
    without_predecessor.canon_fact_revision_links = [link for link in without_predecessor.canon_fact_revision_links
        if link.evidence.get('version') == 'canon-fact-correspondence-v2']
    with pytest.raises(ValueError,match='предшествующая связь|Литературное доказательство не связано'):
        archive_full.validate_archive(without_predecessor,allow_original_canon=True)
    cycled = imported.model_copy(deep=True)
    v2 = next(link for link in cycled.canon_fact_revision_links
              if link.evidence.get('version') == 'canon-fact-correspondence-v2')
    v2.evidence['predecessor_link_id'] = v2.id
    v2.evidence_sha256 = literature.manifest_hash(v2.evidence)
    with pytest.raises(ValueError,match='предшествующая связь|Циклическая'):
        archive_full.validate_archive(cycled,allow_original_canon=True)
    with pytest.raises(ValueError,match='исходными ID'):
        archive_full.validate_archive(imported, allow_original_canon=False)
    restored, engine = client_for(tmp_path/'link-restored.db')
    try:
        response = post_archive(restored, archive.content)
        assert response.status_code == 201, response.text
        with Session(engine) as db:
            assert db.get(literature.Project,project).restored_unverified is True
            link = db.get(CanonFactLink,saved_id)
            assert link.evidence['pairs'][0]['fact_id'] == old_ids[0]
            assert link.evidence['pairs'][0]['proposal_id'] == new_ids[0]
            assert db.scalars(select(jobs.Run.id)).all() == []
            from bookfactory.auto_fact_state_origin import AutoFactStateOrigin
            assert db.scalars(select(AutoFactStateOrigin.id)).all() == []
            from bookfactory.stage_checkpoints import StageCheckpoint
            assert db.scalars(select(StageCheckpoint.id)).all() == []
            if carry_id:
                from bookfactory.literary_carry_record import LiteraryCarryRecord
                from bookfactory.history import ArchiveHistory
                assert db.get(LiteraryCarryRecord,carry_id) is None
                assert db.get(ArchiveHistory,carry_id).kind=='literary_carry'
            assert db.get(literature.Scene,scene['id']).accepted_revision_id == repeat['revision_id']
        with Session(engine) as db, db.begin():
            db.get(literature.Project,project).restored_unverified = False
        with Session(engine) as db:
            # The state is at time 3, after this scene at time 2.
            assert [f['id'] for f in jobs.scene_context(db,project,following['id'])['canon']] == old_ids
            assert db.get(literature.Fact,state_extra['fact_id']).status == 'accepted'
        with pytest.raises(ValueError,match='immutable'):
            with Session(engine) as db, db.begin():
                db.get(CanonFactLink,saved_id).evidence_sha256 = '0'*64
        repeated = restored.get(export+'?include_evidence=true')
        assert repeated.status_code == 200, repeated.text
    finally:
        restored.close(); engine.dispose()
