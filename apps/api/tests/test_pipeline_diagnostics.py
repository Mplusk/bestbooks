"""Private diagnostics do not call providers or grant workflow authority."""
from types import SimpleNamespace
import os
import pytest
from bookfactory import (adapters, jobs, batch_disclosure, batch_source_guard, campaigns, literary_carry_record,
    pipeline_diagnostics as diag, scene_branch_contract, scene_branch_specialist_provenance, scene_resume,
    scene_specialist_provenance, scene_writer_provenance, scene_stage_evidence, scene_editor_resume, semantic_auto_carry, semantic_auto_compare,
    semantic_pair_tasks, semantic_source_guard, specialist_source_guard, style_confirmation_journal,
    style_confirmation_runner)
from test_private_workspace import P, login, site  # noqa:F401
from test_postgres_integration import postgres  # noqa:F401
from test_style_confirmation_journal_postgres import install


def configured(monkeypatch):
    monkeypatch.setenv('BOOKFACTORY_BLOCK_GOOGLE_API','true')
    for module in (scene_branch_contract, scene_branch_specialist_provenance, scene_resume,
                   scene_specialist_provenance, scene_writer_provenance, scene_stage_evidence, semantic_auto_compare,
                   specialist_source_guard, style_confirmation_journal, style_confirmation_runner):
        monkeypatch.setattr(module,'ENABLED',True)
    monkeypatch.setattr(scene_editor_resume,'ENABLED',True)
    monkeypatch.setattr(scene_editor_resume,'ORIGINAL_AVAILABLE',True,raising=False)
    monkeypatch.setattr(scene_editor_resume,'NEXT_AVAILABLE',True)
    monkeypatch.setattr(scene_editor_resume,'NEXT_PROJECT_ID','')
    monkeypatch.setattr(semantic_pair_tasks,'SEMANTIC_FACT_REVIEW_ENABLED',True)
    monkeypatch.setattr(literary_carry_record,'ENABLED',True)
    monkeypatch.setattr(literary_carry_record,'REUSE_ENABLED',True)
    monkeypatch.setattr(batch_disclosure,'WORKER_AVAILABLE',True)
    monkeypatch.setattr(batch_disclosure,'CONTEXT_TRANSFER_AVAILABLE',True)
    monkeypatch.setattr(campaigns,'BATCH_DRAFT_AVAILABLE',True)


def test_api_only_preconditions_are_conservative(monkeypatch):
    configured(monkeypatch)
    db=SimpleNamespace(get_bind=lambda:SimpleNamespace(dialect=SimpleNamespace(name='postgresql')),rollback=lambda:None)
    for module, name in ((semantic_source_guard,'installed'),(batch_source_guard,'installed'),
                         (specialist_source_guard,'installed'),(style_confirmation_journal,'installed'),
                         (semantic_auto_carry,'guard_installed')):
        monkeypatch.setattr(module,name,lambda *_a,**_k:True)
    result=diag.inspect(db)
    assert result['scope']=='api_process_only' and result['worker']==result['scheduler']=='not_checked'
    assert result['providers']==result['project_and_book']=='not_checked'
    assert all(value['state']=='configured' for value in result['guarded_modes'].values())
    assert result['guarded_modes']['batch_draft']['qualification']=='not_checked'
    assert result['guarded_modes']['guided']['scope']=='child_branch'
    assert result['guarded_modes']['main_guided']['scope']=='main_branch'
    assert result['flags']['original_regression'] is True
    assert result['guarded_modes']['editor_second_cycle']['scope']=='main_branch_existing_text_distinct_baseline_no_specialists'
    assert result['guarded_modes']['editor_second_cycle_resume']['state']=='configured'
    monkeypatch.setattr(scene_editor_resume,'NEXT_PROJECT_ID','invalid')
    assert diag.inspect(db)['guarded_modes']['editor_second_cycle']['state']=='blocked'
    monkeypatch.setattr(scene_editor_resume,'NEXT_PROJECT_ID','')
    assert result['semantic']['local_revision_preview']=='available_in_api'
    assert result['semantic']['automatic_carry']['state']=='configured'
    monkeypatch.setattr(scene_branch_specialist_provenance,'ENABLED',False)
    result=diag.inspect(db)
    assert result['guarded_modes']['branch_specialists']['state']=='blocked'
    assert result['guarded_modes']['guided']['state']=='configured'
    monkeypatch.setattr(semantic_auto_compare,'ENABLED',False)
    assert diag.inspect(db)['semantic']['automatic_comparison']['state']=='blocked'
    monkeypatch.setenv('BOOKFACTORY_BLOCK_GOOGLE_API','false')
    assert diag.inspect(db)['guarded_modes']['guided']['state']=='blocked'


def test_unknown_guard_never_becomes_ready_or_leaks(monkeypatch):
    configured(monkeypatch)
    db=SimpleNamespace(get_bind=lambda:SimpleNamespace(dialect=SimpleNamespace(name='postgresql')),rollback=lambda:None)
    def failure(*_a,**_k): raise RuntimeError('secret test sentinel')
    monkeypatch.setattr(specialist_source_guard,'installed',failure)
    value=diag.inspect(db)
    assert value['guards']['specialist_source']=='unknown'
    assert value['guarded_modes']['guided']['state']=='unknown'
    assert 'secret test sentinel' not in str(value)


def test_system_status_remains_private_and_side_effect_free(site,monkeypatch):
    client,mailbox,_=site
    monkeypatch.setenv('PRIVATE_SECRET','sentinel-do-not-expose')
    monkeypatch.setattr(jobs,'call',lambda *_a,**_k:pytest.fail('diagnostics must not call a model'))
    monkeypatch.setattr(semantic_auto_compare,'tick',lambda *_a,**_k:pytest.fail('diagnostics must not start work'))
    assert client.get(P+'/system/status').status_code==401
    login(client,mailbox)
    response=client.get(P+'/system/status')
    assert response.status_code==200 and response.headers['cache-control']=='no-store'
    result=response.json()['pipeline']
    assert result['scope']=='api_process_only' and result['worker']=='not_checked'
    expected='postgresql' if os.getenv('BOOKFACTORY_TEST_POSTGRES') else 'unsupported'
    assert result['database']==expected
    assert result['guards']['specialist_source'] in {'missing','unsupported'}
    assert result['guarded_modes']['guided']['state']=='blocked'
    assert 'sentinel-do-not-expose' not in response.text


def test_postgres_guard_state_is_checked_not_assumed(postgres,monkeypatch):
    install(postgres,monkeypatch)
    configured(monkeypatch)
    with postgres() as session:
        result=diag.inspect(session)
        assert result['database']=='postgresql'
        assert result['guards']['specialist_source']=='present'
        assert result['guards']['style_confirmation']=='present'
        assert result['guarded_modes']['batch_draft']['state']=='configured'
    from sqlalchemy import text
    with postgres.begin() as session:
        session.execute(text('DROP TRIGGER specialist_source_fences_immutable ON specialist_source_fences'))
    with postgres() as session:
        result=diag.inspect(session)
        assert result['guards']['specialist_source']=='missing'
        assert result['guarded_modes']['guided']['state']=='blocked'
