"""PostgreSQL locking; no provider/model calls are made."""
from concurrent.futures import ThreadPoolExecutor
from sqlalchemy import text
from bookfactory import revalidation
from test_postgres_integration import postgres  # noqa:F401


def test_busy_configuration_lock_never_waits_or_suppresses_revalidation(postgres):
    with postgres() as owner:
        owner.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': 18695673560544068})
        def candidate():
            with postgres() as db:
                # The locked configuration must be rejected before attempting
                # to read any of the intentionally absent review inputs.
                return revalidation._routing_is_current(db, 'p', None, None, None)
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(candidate).result(timeout=3) is False


def test_stale_identity_map_does_not_hide_credential_rotation(postgres, monkeypatch):
    """Real PostgreSQL sessions; routing and provider responses are synthetic."""
    from copy import deepcopy
    from types import SimpleNamespace
    from bookfactory import jobs, providers, settings, capabilities, voice_signals
    roles = jobs.PIPELINES['review']
    conn_id = 'synthetic-rotation'
    targets = {role:{'connection_id':conn_id,'model':role,'family':'chatCompletions','fallbacks':[]} for role in roles}
    profile = {'version':1,'preset':'custom','sources':{role:'workspace' for role in roles},'bindings':targets}
    cfg = {'policies':{},'limits':{},'prompts':{}}
    frozen = {role:{**target,'provider':'ollama','credential_generation':1,'input_limit':100,'shared_window':None,
        'capability_revision':None,'catalog_output_limit':100,'resolved_model':role} for role,target in targets.items()}
    run=SimpleNamespace(kind='review',instructions='',routing={'version':1,'preset':'custom','sources':profile['sources'],
        'bindings':frozen,'sequence':roles,'configuration':deepcopy(cfg),'software_version':'development'})
    scene=SimpleNamespace(id='scene',book_id='book')
    monkeypatch.setenv('APP_VERSION','development')
    monkeypatch.setattr(providers,'effective',lambda *_:profile)
    monkeypatch.setattr(settings,'snapshot',lambda *_:cfg)
    monkeypatch.setattr(providers,'require_operation',lambda *_:None)
    monkeypatch.setattr(capabilities,'manual',lambda *_:None)
    monkeypatch.setattr(voice_signals,'accepted_reference',lambda *_:None)
    monkeypatch.setattr(voice_signals,'build_review_voice_context',lambda *_:None)
    with postgres.begin() as db:
        db.add(providers.Connection(id=conn_id,provider='ollama',name='synthetic',secret='',enabled=True,generation=1))
        db.flush()
        for role in roles:
            db.add(providers.Catalog(connection_id=conn_id,model=role,name=role,raw={},methods=[],state='available',
                input_limit=100,output_limit=100,probes={'resolved/chatCompletions':role}))
    with postgres() as candidate:
        cached=candidate.get(providers.Connection,conn_id)
        assert cached.generation==1
        with postgres.begin() as writer:
            writer.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': 18695673560544068})
            writer.get(providers.Connection,conn_id).generation=2
        assert cached.generation==1  # Demonstrate the original stale identity map.
        assert revalidation._routing_is_current(candidate,'project',scene,run,{}) is False
        assert cached.generation==2  # The guard refreshed the locked database row.
        cached.generation=3
        assert revalidation._routing_is_current(candidate,'project',scene,run,{}) is False
        assert cached.generation==3 and cached in candidate.dirty  # No unsaved change was discarded.
        candidate.rollback()
        dirty_catalog=candidate.get(providers.Catalog,(conn_id,roles[0]))
        dirty_catalog.output_limit=201
        assert revalidation._routing_is_current(candidate,'project',scene,run,{}) is False
        assert dirty_catalog.output_limit==201 and dirty_catalog in candidate.dirty
