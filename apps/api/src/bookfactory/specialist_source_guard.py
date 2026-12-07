"""Durable, fail-closed specialist disclosure fence. No network occurs here."""
import importlib.util
import os
import re
from pathlib import Path
from sqlalchemy import ForeignKey, Integer, String, UniqueConstraint, event, select, text
from sqlalchemy.orm import Mapped, mapped_column
from . import literature, lqe_specialists
from .db import Base

ENABLED=os.getenv('BOOKFACTORY_SPECIALIST_SOURCE_GUARD_ENABLED','false').strip().casefold()=='true'


class SpecialistSourceFence(Base):
    __tablename__='specialist_source_fences'
    __table_args__=(UniqueConstraint('run_id','fence',name='uq_specialist_source_run_fence'),)
    id:Mapped[str]=mapped_column(String(36),primary_key=True)
    project_id:Mapped[str]=mapped_column(ForeignKey('literature_projects.id'))
    run_id:Mapped[str]=mapped_column(ForeignKey('editorial_runs.id'))
    fence:Mapped[int]=mapped_column(Integer)
    wire_id:Mapped[str]=mapped_column(String(36))
    wire_hash:Mapped[str]=mapped_column(String(64))
    status:Mapped[str]=mapped_column(String(32))


class SpecialistSourceFenceRelease(Base):
    __tablename__='specialist_source_fence_releases'
    id:Mapped[str]=mapped_column(String(36),primary_key=True)
    fence_id:Mapped[str]=mapped_column(ForeignKey('specialist_source_fences.id'),unique=True)
    attestation:Mapped[str]=mapped_column(String(2000))


@event.listens_for(SpecialistSourceFenceRelease,'before_update')
@event.listens_for(SpecialistSourceFenceRelease,'before_delete')
def _immutable(*_):
    raise ValueError('Specialist source release is immutable')


def required(routing,role):
    if not isinstance(routing,dict): return False
    return (bool(routing.get('specialists')) and role in {*lqe_specialists.ROLES,'quality','quality_verifier'}
            or routing.get('lqe_resume_guard_method')=='lqe-resume-source-fence-v1' and role=='quality_verifier'
            or routing.get('editor_regression_guard_method')=='editor-regression-source-fence-v1' and role in {'regression_previous','regression_original'}
            or routing.get('editor_regression_guard_method')=='editor-regression-source-fence-v1'
               and routing.get('provisional_base') is not None
               and role in {'extractor','continuity_reviewer','style_reviewer','quality','quality_verifier'}
            or routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
               and routing.get('provisional_base') is not None and role=='editor'
            or routing.get('branch_writer_guard_method')=='scene-branch-writer-source-fence-v1' and role in {'writer','extractor','continuity_reviewer','style_reviewer','quality','quality_verifier'}
            or routing.get('review_extractor_guard_method')=='review-extractor-source-fence-v1' and role in {'extractor','continuity_reviewer','style_reviewer'})


def installed(db,*,require_enabled=True):
    if (require_enabled and not ENABLED) or db.get_bind().dialect.name!='postgresql': return False
    try:
        from . import batch_source_guard, semantic_source_guard
        if not batch_source_guard.installed(db): return False
        schema=db.scalar(text('SELECT current_schema()'))
        q=db.get_bind().dialect.identifier_preparer.quote_schema(schema)
        path=Path(__file__).parents[2]/'alembic'/'versions'/'0079_specialist_source_guard.py'
        spec=importlib.util.spec_from_file_location('bf_specialist_guard_79',path)
        module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        bodies={'specialist_source_write_guard':module.source_ddl(q).split('$$')[1].strip(),
                'specialist_config_write_guard':module.config_ddl(q).split('$$')[1].strip(),
                'specialist_source_fence_immutable':module.evidence_ddl(q).split('$$')[1].strip()}
        functions=db.execute(text('''SELECT p.proname,p.prosrc,p.proconfig,p.prosecdef FROM pg_catalog.pg_proc p
            JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname=current_schema() AND p.pronargs=0
            AND p.proname IN ('specialist_source_write_guard','specialist_config_write_guard','specialist_source_fence_immutable')''')).all()
        if len(functions)!=3 or {row[0] for row in functions}!=set(bodies): return False
        if any(not isinstance(body,str) or body.strip()!=bodies[name] or cfg!=['search_path=pg_catalog'] or sec
               for name,body,cfg,sec in functions): return False
        rows=db.execute(text('''SELECT c.relname,t.tgname,p.proname,t.tgtype,t.tgargs FROM pg_catalog.pg_trigger t
            JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            JOIN pg_catalog.pg_proc p ON p.oid=t.tgfoid JOIN pg_catalog.pg_namespace pn ON pn.oid=p.pronamespace
            WHERE n.nspname=current_schema() AND pn.nspname=current_schema() AND NOT t.tgisinternal
              AND t.tgenabled IN ('O','A') AND t.tgqual IS NULL AND
              (t.tgname=('sp_src_'||c.relname) OR t.tgname=('sp_cfg_'||c.relname)
               OR t.tgname IN ('specialist_source_fences_immutable','specialist_source_fence_releases_immutable'))''')).all()
        expected={(table,'sp_src_'+table,'specialist_source_write_guard',31,
                   b''.join(x.encode()+b'\0' for x in semantic_source_guard.arguments(table)))
                  for table in semantic_source_guard.GUARD_TABLES}
        expected|={(table,'sp_cfg_'+table,'specialist_config_write_guard',31,b'') for table in module.CONFIG_TABLES}
        expected|={(table,table+'_immutable','specialist_source_fence_immutable',27,b'')
                   for table in ('specialist_source_fences','specialist_source_fence_releases')}
        if len(rows)!=len(expected) or {(a,b,c,d,bytes(e)) for a,b,c,d,e in rows}!=expected: return False
        definitions=(('0061_scene_pipeline_intent.py','prevent_scene_pipeline_intent_mutation','scene_pipeline_intent_immutable','scene_pipeline_intents'),
                     ('0062_scene_stage_evidence.py','prevent_scene_stage_evidence_mutation','scene_stage_evidence_immutable','scene_stage_evidence'),
                     ('0078_scene_local_checkpoints.py','prevent_scene_local_checkpoint_mutation','scene_local_checkpoint_immutable','scene_local_checkpoints'))
        wanted={}
        for filename,function,trigger,table in definitions:
            source=(path.parent/filename).read_text(encoding='utf-8')
            match=re.search(re.escape(function)+r'\(\) RETURNS trigger AS \$\$(.*?)\$\$',source,re.DOTALL)
            if not match: return False
            wanted[trigger]=(table,function,match.group(1).strip())
        immutable=db.execute(text('''SELECT c.relname,t.tgname,p.proname,p.prosrc,t.tgtype,t.tgargs,p.prosecdef,p.proconfig
            FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace JOIN pg_catalog.pg_proc p ON p.oid=t.tgfoid
            JOIN pg_catalog.pg_namespace pn ON pn.oid=p.pronamespace
            WHERE n.nspname=current_schema() AND pn.nspname=current_schema() AND NOT t.tgisinternal
              AND t.tgenabled IN ('O','A') AND t.tgqual IS NULL AND p.pronargs=0
              AND t.tgname IN ('scene_pipeline_intent_immutable','scene_stage_evidence_immutable','scene_local_checkpoint_immutable')''')).all()
        if len(immutable)!=len(wanted): return False
        return all(trigger in wanted and (table,function,body.strip())==wanted[trigger] and event==27
                   and bytes(args)==b'' and not sec and cfg is None
                   for table,trigger,function,body,event,args,sec,cfg in immutable)
    except (OSError,ValueError,TypeError,AttributeError,ImportError,IndexError):
        return False


def lock(db,project_id,*,completing_fence_id=None):
    from . import batch_source_guard
    return (installed(db,require_enabled=completing_fence_id is None)
            and batch_source_guard.lock(db,project_id,completing_specialist_fence=completing_fence_id))


def current_binding(db,binding,role):
    """Called under the configuration advisory lock, immediately before wire."""
    from . import providers, capabilities
    from fastapi import HTTPException
    try:
        connection,model,family=providers.get_binding(db,binding)
        providers.require_operation(connection,model,family,role,operation='structured')
        profile=capabilities.manual(db,connection.id,model.model,family)
        overrides=profile.flags if profile else {}
        expected={'provider':connection.provider,'family':family,'credential_generation':connection.generation,
                  'input_limit':overrides.get('input_limit',model.input_limit),
                  'shared_window':overrides.get('shared_window'),
                  'capability_revision':profile.id if profile else None,
                  'catalog_output_limit':capabilities.smallest_limit(overrides.get('output_limit'),model.output_limit),
                  'resolved_model':(model.probes or {}).get('resolved/'+family)}
        return connection.provider!='gemini' and all(binding.get(key)==value for key,value in expected.items())
    except (HTTPException,ValueError,TypeError,KeyError,AttributeError):
        return False


def begin(db,run,wire,fence_id):
    if not lock(db,run.project_id): raise ValueError('Specialist source guard unavailable')
    if db.scalar(select(SpecialistSourceFence).where(SpecialistSourceFence.run_id==run.id,
                                                     SpecialistSourceFence.fence==run.fence)):
        raise ValueError('Specialist disclosure already recorded')
    row=SpecialistSourceFence(id=fence_id,project_id=run.project_id,run_id=run.id,
        fence=run.fence,wire_id=wire.id,wire_hash=wire.data_hash,status='running')
    db.add(row); db.flush()
    return row


def complete(db,plan,wire):
    if not installed(db,require_enabled=False) or not wire: raise ValueError('Specialist source guard unavailable')
    from . import jobs
    row=db.scalar(select(SpecialistSourceFence).where(SpecialistSourceFence.run_id==plan.run_id,
        SpecialistSourceFence.fence==plan.fence).with_for_update(skip_locked=True))
    run=db.get(jobs.Run,plan.run_id)
    if (not row or row.status!='running' or row.project_id!=plan.project_id or row.wire_id!=wire.id
        or row.wire_hash!=wire.data_hash or not run or run.fence!=plan.fence
        or run.status not in ('running','pause_requested','cancel_requested')
        or db.scalar(select(SpecialistSourceFenceRelease.id).where(SpecialistSourceFenceRelease.fence_id==row.id))):
        raise ValueError('Specialist disclosure fence missing or obsolete')
    row.status='completed'; db.flush()


def attest_stopped(db,fence_id,attestation,confirmed_stopped):
    """Record independent confirmation; never retry the unknown request."""
    from . import archive_evidence, jobs
    if confirmed_stopped is not True or not isinstance(attestation,str) or not 30<=len(attestation.strip())<=2000:
        raise ValueError('Требуется подтверждение остановки исполнителей и описание проверки')
    attestation=attestation.strip(); archive_evidence.check_sensitive({'attestation':attestation})
    project_id=db.scalar(select(SpecialistSourceFence.project_id).where(SpecialistSourceFence.id==fence_id))
    if not project_id or not lock(db,project_id,completing_fence_id=fence_id): raise ValueError('Не удалось заблокировать исходные данные')
    from .scene_stage_evidence import archive_receipt_lock
    if not archive_receipt_lock(db,project_id,wait=False): raise ValueError('История занята экспортом')
    fence=db.scalar(select(SpecialistSourceFence).where(SpecialistSourceFence.id==fence_id)
                    .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    run=db.scalar(select(jobs.Run).where(jobs.Run.id==fence.run_id)
                  .with_for_update(skip_locked=True).execution_options(populate_existing=True)) if fence else None
    if (not fence or not run or fence.project_id!=project_id or run.project_id!=project_id
        or run.status!='unknown_remote_outcome' or run.fence not in (fence.fence,fence.fence+1)
        or fence.status not in ('running','unknown_remote_outcome')):
        raise ValueError('Не найдено задание с неизвестным исходом')
    prior=db.scalar(select(SpecialistSourceFenceRelease).where(SpecialistSourceFenceRelease.fence_id==fence.id))
    if prior:
        if prior.attestation!=attestation: raise ValueError('Подтверждение уже записано')
        return prior
    row=SpecialistSourceFenceRelease(id=literature.uid(),fence_id=fence.id,attestation=attestation)
    db.add(row); db.flush(); return row


def archive_snapshot(db,bundle):
    """Capture the fence and any release as history, never as a live permit."""
    from .archive_evidence import check_sensitive
    wires=[e for e in bundle['entries'] if e.get('kind')=='wire']
    if not wires: return None
    marker=wires[0].get('data',{}).get('source_fence')
    if marker is None: return None
    row=db.scalar(select(SpecialistSourceFence).where(SpecialistSourceFence.id==marker.get('id'))
                  .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if (not row or row.project_id!=bundle['project_id'] or row.run_id!=bundle['run_id']
        or row.fence!=bundle['fence'] or row.wire_id!=wires[0]['id'] or row.wire_hash!=wires[0]['data_hash']):
        raise ValueError('Не найдена защита отправленного источника')
    release=db.scalar(select(SpecialistSourceFenceRelease).where(SpecialistSourceFenceRelease.fence_id==row.id))
    value={'method':'specialist-source-fence-history-v1','id':row.id,'project_id':row.project_id,
           'run_id':row.run_id,'fence':row.fence,'wire_id':row.wire_id,'wire_hash':row.wire_hash,
           'status':row.status,'release':None if not release else {'id':release.id,'attestation':release.attestation}}
    check_sensitive(value)
    return value


def verify_archive(bundle):
    entries=bundle.get('entries') if isinstance(bundle,dict) else None
    if not isinstance(entries,list): raise ValueError('Повреждена история защиты источника')
    wires=[e for e in entries if isinstance(e,dict) and e.get('kind')=='wire']
    wire_data=wires[0].get('data') if len(wires)==1 else None
    if wire_data is not None and not isinstance(wire_data,dict): raise ValueError('Повреждена отправка')
    marker=wire_data.get('source_fence') if wire_data is not None else None
    value=bundle.get('source_fence_history')
    if marker is None:
        if value is not None: raise ValueError('История защиты не связана с отправкой')
        return
    if (not isinstance(marker,dict) or not isinstance(value,dict)
        or set(value)!={'method','id','project_id','run_id','fence','wire_id','wire_hash','status','release'}
        or value.get('method')!='specialist-source-fence-history-v1' or value.get('id')!=marker.get('id')
        or value.get('project_id')!=bundle.get('project_id') or value.get('run_id')!=bundle.get('run_id')
        or value.get('fence')!=bundle.get('fence') or value.get('wire_id')!=wires[0].get('id')
        or value.get('wire_hash')!=wires[0].get('data_hash')
        or value.get('status') not in ('running','completed','unknown_remote_outcome')):
        raise ValueError('Повреждена история защиты источника')
    release=value.get('release')
    if release is not None and (not isinstance(release,dict) or set(release)!={'id','attestation'}
        or not isinstance(release.get('id'),str) or not release['id'] or not isinstance(release.get('attestation'),str)
        or not 30<=len(release['attestation'])<=2000 or value['status']=='completed'):
        raise ValueError('Повреждено подтверждение остановки')
    receipt=any(e.get('kind')=='receipt' for e in bundle['entries'])
    if (value['status']=='completed')!=receipt:
        raise ValueError('История защиты не соответствует полученному ответу')
