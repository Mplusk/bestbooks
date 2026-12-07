"""Dormant link storage: synthetic data is never accepted as provider proof."""
import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from bookfactory import jobs, literature, lqe_resume_link, scene_initial_provenance
from test_private_workspace import P, login, site  # noqa:F401


def migration():
    path=Path(__file__).parents[1]/'alembic'/'versions'/'0080_lqe_resume_links.py'
    spec=importlib.util.spec_from_file_location('bf_lqe_link_80',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


def test_unconfirmed_prefix_cannot_become_a_candidate(site,monkeypatch):
    _,_,factory=site
    source={'project_id':'p','scene_id':'s','scene_revision_id':'r','text':'Текст.'}
    route={'sequence':list(scene_initial_provenance.SEQUENCE)}
    steps=[{'role':role,'status':'succeeded','transport':'test'} for role in route['sequence'][:5]]
    origin=SimpleNamespace(id='a',kind='write',status='paused_user',error=None,project_id='p',scene_id='s',
        stage=5,routing=route,source=source,instructions='',steps=steps,fence=5)
    continuation=SimpleNamespace(id='b',kind='write',project_id='p',scene_id='s',retry_of='a',stage=5,
        routing=route,source=source,instructions='',steps=steps)
    monkeypatch.setattr(jobs,'call',lambda *_a,**_k:pytest.fail('Candidate must not call a model'))
    with factory() as db:
        with pytest.raises(ValueError,match='Не подтверждён'):
            lqe_resume_link.candidate(db,origin,continuation)
        assert not db.scalar(sa.select(lqe_resume_link.LqeResumeLink.id))


def test_archive_refuses_to_discard_even_corrupt_link(site):
    client,mailbox,factory=site;login(client,mailbox)
    project=client.post(P+'/projects',json={'title':'Мир'}).json()['id']
    book=client.post(P+f'/projects/{project}/books',json={'title':'Книга'}).json()['id']
    scene=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Сцена','text':'Текст.'}).json()['id']
    with factory.begin() as db:
        for rid in ('old','new'):
            db.add(jobs.Run(id=rid,project_id=project,scene_id=scene,kind='write',body_hash='test',
                            status='cancelled',source={},routing={},steps=[]))
        db.flush()
        db.add(lqe_resume_link.LqeResumeLink(id='link',project_id=project,scene_id=scene,
            origin_run_id='old',run_id='new',target_stage=5,snapshot={},snapshot_hash='corrupt'))
    for query in ('','?include_evidence=true'):
        result=client.get(P+f'/projects/{project}/archive-export'+query)
        assert result.status_code==409


def test_versioned_fence_is_required_only_for_the_continuation_verifier():
    from bookfactory import specialist_source_guard
    route={'lqe_resume_guard_method':lqe_resume_link.GUARD_METHOD}
    assert specialist_source_guard.required(route,'quality_verifier')
    assert not specialist_source_guard.required(route,'quality')
    assert not specialist_source_guard.required({},'quality_verifier')
    assert specialist_source_guard.required({'specialists':['linguist']},'quality')


def test_unknown_later_attempt_blocks_a_second_delivery():
    roles=['extractor','continuity_reviewer','style_reviewer','quality']
    starts=[SimpleNamespace(kind='start',fence=i+1,data={'role':role}) for i,role in enumerate(roles)]
    result=SimpleNamespace(kind='quality_result',fence=4,data={'method':'scene-quality-result-v1'})
    wire=SimpleNamespace(kind='wire',fence=5,data={'wire':'possibly delivered'})
    assert lqe_resume_link.known_terminal_attempt([*starts,result])
    assert not lqe_resume_link.known_terminal_attempt([*starts,result,wire])
    assert not lqe_resume_link.known_terminal_attempt([wire])
    assert not lqe_resume_link.known_terminal_attempt([*starts,result,result])


def test_route_comparison_uses_persisted_json_without_discarding_changes():
    old={'roles':['writer'],'nested':{'entities':['tim']},'provider':'ollama'}
    new={'roles':('writer',),'nested':{'entities':('tim',)},'provider':'ollama',
         'lqe_resume_guard_method':lqe_resume_link.GUARD_METHOD,
         'specialist_guard_method':'specialist-source-fence-v1'}
    assert lqe_resume_link.matching_route(old,new)
    assert not lqe_resume_link.matching_route(old,{**new,'provider':'deepseek'})
    assert not lqe_resume_link.matching_route(old,{**new,'specialist_guard_method':'other'})
    assert not lqe_resume_link.matching_route(old,{**new,'nested':{'entities':('different',)}})
    pinned={**old,'specialist_guard_method':'specialist-source-fence-v1',
            'editor_regression_guard_method':'editor-regression-source-fence-v1'}
    assert lqe_resume_link.matching_route(pinned,{**new,'editor_regression_guard_method':'editor-regression-source-fence-v1'})
    assert not lqe_resume_link.matching_route({**pinned,'specialist_guard_method':'forged'},new)
    assert not lqe_resume_link.matching_route({**pinned,'lqe_resume_guard_method':'forged'},new)
    assert not lqe_resume_link.matching_route(pinned,new)


def test_disabled_continuation_does_not_create_new_run(site,monkeypatch):
    from bookfactory import scene_resume
    client,mailbox,factory=site;login(client,mailbox)
    project=client.post(P+'/projects',json={'title':'Мир'}).json()['id']
    book=client.post(P+f'/projects/{project}/books',json={'title':'Книга'}).json()['id']
    scene=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Сцена','text':'Текст.'}).json()['id']
    with factory.begin() as db:
        db.add(jobs.Run(id='old',project_id=project,scene_id=scene,kind='write',body_hash='test',
                        status='paused_user',stage=5,source={},routing={},steps=[]))
    monkeypatch.setattr(scene_resume,'ENABLED',True)
    monkeypatch.setattr(lqe_resume_link,'ENABLED',False)
    monkeypatch.setattr(jobs,'call',lambda *_a,**_k:pytest.fail('Disabled path must not call a model'))
    result=client.post(P+'/jobs/old/resume-from/5',headers={'Idempotency-Key':'no-resume'})
    assert result.status_code==409
    with factory() as db:
        assert db.get(jobs.Run,'old').status=='paused_user'
        assert db.scalar(sa.select(sa.func.count()).select_from(jobs.Run))==1
        assert db.scalar(sa.select(sa.func.count()).select_from(lqe_resume_link.LqeResumeLink))==0


@pytest.mark.parametrize('backend',['sqlite','postgresql'])
def test_migration_immutable_constraints_and_safe_downgrade(monkeypatch,backend):
    address=os.getenv('BOOKFACTORY_TEST_POSTGRES')
    if backend=='postgresql' and not address: pytest.skip('Требуется отдельная тестовая PostgreSQL')
    admin=sa.create_engine(address) if backend=='postgresql' else None
    schema='bf_lqe_link_'+uuid4().hex if admin else None
    if admin:
        with admin.begin() as conn: conn.execute(sa.schema.CreateSchema(schema))
    engine=(sa.create_engine(address,connect_args={'options':'-csearch_path='+schema+',public'}) if admin
            else sa.create_engine('sqlite://'))
    module=migration()
    try:
        with engine.begin() as conn:
            for name in ('literature_projects','literature_scenes','editorial_runs'):
                conn.exec_driver_sql(f'CREATE TABLE {name} (id VARCHAR(36) PRIMARY KEY)')
            for name,ids in [('literature_projects',['p']),('literature_scenes',['s']),('editorial_runs',['old','new'])]:
                for id in ids: conn.execute(sa.text(f'INSERT INTO {name}(id) VALUES (:id)'),{'id':id})
            monkeypatch.setattr(module,'op',Operations(MigrationContext.configure(conn)))
            module.upgrade()
            if backend=='postgresql':
                from sqlalchemy.orm import Session
                with Session(bind=conn) as db:
                    assert lqe_resume_link.storage_installed(db)
                    nested=db.begin_nested()
                    db.execute(sa.text('DROP TRIGGER lqe_resume_links_immutable ON lqe_resume_links'))
                    assert not lqe_resume_link.storage_installed(db)
                    nested.rollback()
                    assert lqe_resume_link.storage_installed(db)
            conn.execute(sa.text("INSERT INTO lqe_resume_links VALUES ('l','p','s','old','new',5,'{}','hash')"))
            for statement in ("UPDATE lqe_resume_links SET snapshot_hash='changed'",'DELETE FROM lqe_resume_links'):
                with pytest.raises(sa.exc.DBAPIError,match='immutable'):
                    with conn.begin_nested(): conn.execute(sa.text(statement))
            for statement in ("INSERT INTO lqe_resume_links VALUES ('x','p','s','old','new',5,'{}','hash')",
                              "INSERT INTO lqe_resume_links VALUES ('x','p','s','new','old',4,'{}','hash')"):
                with pytest.raises(sa.exc.IntegrityError):
                    with conn.begin_nested(): conn.execute(sa.text(statement))
            with pytest.raises(RuntimeError,match='Cannot discard'): module.downgrade()
    finally:
        engine.dispose()
        if admin:
            with admin.begin() as conn: conn.execute(sa.schema.DropSchema(schema,cascade=True))
            admin.dispose()
