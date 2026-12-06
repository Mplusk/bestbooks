"""Synthetic audit metadata remains test-labelled and inert in archives."""
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker
import pytest
from bookfactory import literature, branches, campaigns, chapter_audits
from bookfactory.history import ArchiveHistory, validate_audit_call_metadata
from test_restore_original_ids import client_for, post_archive


def test_synthetic_two_phase_call_metadata_roundtrips_as_unverified(tmp_path):
    source,se=client_for(tmp_path/'audit-source.db'); target,te=client_for(tmp_path/'audit-target.db')
    source.app.include_router(campaigns.router,prefix='/api/v1')
    source.app.include_router(branches.router,prefix='/api/v1')
    sf=sessionmaker(se,expire_on_commit=False); tf=sessionmaker(te,expire_on_commit=False)
    try:
        project=source.post('/api/v1/projects',json={'title':'Мир'}).json()['id']
        book=source.post(f'/api/v1/projects/{project}/books',json={'title':'Книга'}).json()['id']
        chapter=source.post(f'/api/v1/projects/{project}/books/{book}/chapters',json={'title':'Глава'}).json()['id']
        branch=source.post(f'/api/v1/projects/{project}/branches',json={'title':'Ветка'}).json()['id']
        def fake_report(provider,model):
            return {'transport':'test','actual_provider':provider,'requested_model':model,'actual_model':model,
                    'response_id':'synthetic','binding_sha256':'a'*64,'source_manifest_sha256':'b'*64}
        with sf.begin() as db:
            row=chapter_audits.ChapterAudit(id=literature.uid(),project_id=project,chapter_id=chapter,
                branch_id=branch,status='PASS',audit_phase='complete',binding={'provider':'ollama','model':'a'},
                verification_binding={'provider':'deepseek','model':'b'},manifest={},manifest_sha256='b'*64,
                primary_report=fake_report('ollama','a'),verification_report=fake_report('deepseek','b'),
                primary_status='PASS',verification_status='PASS')
            db.add(row); db.flush(); audit_id=row.id
        export=f'/api/v1/projects/{project}/archive-export'
        data=source.get(export)
        assert data.status_code==200,data.text
        restored=post_archive(target,data.content)
        assert restored.status_code==201,restored.text
        with tf() as db:
            history=db.scalar(select(ArchiveHistory).where(ArchiveHistory.kind=='chapter_audit'))
            assert history and history.data['origin_ref']==audit_id
            assert history.data['call_provenance_status']=='historical_unverified'
            for phase,provider,model in [('primary','ollama','a'),('verification','deepseek','b')]:
                assert history.data[f'{phase}_transport']=='test'
                assert history.data[f'{phase}_actual_provider']==provider
                assert history.data[f'{phase}_requested_model']==model
                assert history.data[f'{phase}_actual_model']==model
            assert db.scalars(select(chapter_audits.ChapterAudit)).all()==[]
        assert target.get(export).status_code==200
    finally:
        source.close(); target.close(); se.dispose(); te.dispose()


@pytest.mark.parametrize('changes', [
    {'call_provenance_status': 'provider_verified'},
    {'primary_transport': 'invented'},
    {'primary_binding_sha256': 'wrong'},
    {'primary_actual_model': 'Bearer deliberately-fake-secret'},
])
def test_untrusted_audit_call_labels_are_rejected(changes):
    metadata = {'call_provenance_status': 'historical_unverified', 'primary_transport': 'test'}
    metadata.update(changes)
    with pytest.raises(ValueError):
        validate_audit_call_metadata(metadata)
