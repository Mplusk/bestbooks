"""Inert, exact-source proof for a reused extractor, including story events.

This module does not authorize reuse or change canon. Its caller must bind the
bundle to the archived review, facts and scene revision before importing it.
"""
import copy
import hashlib
import json
from types import SimpleNamespace

from fastapi import HTTPException
from . import archive_evidence, extraction_quotes, jobs, literature
from .assertion_anchors import extraction_fingerprint
from .portable_story_event import FACT_FIELDS


def capture(db,current,step):
    original = db.get(jobs.Run,step.get('origin_run_id')) if isinstance(step,dict) else None
    source_step = jobs._reusable_extraction(db,original,current,allow_story_event=True)
    if (not jobs.reusable_source_status(original) or not source_step
        or not jobs.reusable_extractor_identity(original,source_step)
        or original.source != current.source
        or step != dict(source_step,status='reused',origin_run_id=original.id,
                        reused_for_manifest_hash=literature.manifest_hash(current.source))):
        raise ValueError('Не подтверждено повторное извлечение')
    ids = source_step['extraction']['ids']
    facts = [db.get(literature.Fact,item) for item in ids]
    if any(fact is None for fact in facts):
        raise ValueError('Не найдены извлечённые утверждения')
    bundle = {'format':'extractor-reuse-history-v1','project_id':current.project_id,'scene_id':current.scene_id,
              'origin_run_id':original.id,'run_id':current.id,'origin_status':original.status,
              'origin_steps_status':[{k:item.get(k) for k in ('role','status','error')} for item in original.steps],
              'source':copy.deepcopy(current.source),'origin_source':copy.deepcopy(original.source),
              'routing':copy.deepcopy(current.routing),'origin_routing':copy.deepcopy(original.routing),
              'instructions':current.instructions,'origin_instructions':original.instructions,
              'record':copy.deepcopy(source_step),'reused_record':copy.deepcopy(step),
              'facts':[{key:getattr(fact,key) for key in FACT_FIELDS} for fact in facts]}
    revision = db.get(literature.Revision,current.source.get('scene_revision_id'))
    verify(bundle,current.project_id,revision)
    return bundle


def verify(bundle, project_id, revision):
    fields = {'format','project_id','scene_id','origin_run_id','run_id','origin_status','origin_steps_status',
              'source','origin_source','routing','origin_routing','instructions','origin_instructions',
              'record','reused_record','facts'}
    if not isinstance(bundle,dict) or set(bundle) != fields or bundle.get('format') != 'extractor-reuse-history-v1':
        raise ValueError('Повреждена история повторного извлечения')
    archive_evidence.check_sensitive(bundle)
    source,origin_source,routing,origin_routing,record,copied = (bundle[k] for k in
        ('source','origin_source','routing','origin_routing','record','reused_record'))
    if (not all(isinstance(item,dict) for item in (source,origin_source,routing,origin_routing,record,copied))
        or bundle['project_id'] != project_id or source.get('project_id') != project_id
        or source.get('scene_id') != bundle['scene_id'] or source != origin_source
        or source.get('branch_id') is not None or not revision or revision.id != source.get('scene_revision_id')
        or revision.scene_id != bundle['scene_id'] or revision.text != source.get('text')
        or revision.sha256 != literature.digest(revision.text)
        or not isinstance(bundle.get('origin_run_id'),str) or not bundle['origin_run_id']
        or not isinstance(bundle.get('run_id'),str) or not bundle['run_id'] or bundle['run_id'] == bundle['origin_run_id']
        or bundle['origin_status'] not in {'paused_review','succeeded'}
        or not isinstance(bundle['origin_steps_status'],list)
        or any(not isinstance(s,dict) or set(s) != {'role','status','error'}
               or s.get('status') == 'unknown_remote_outcome' or s.get('error') == 'unknown_remote_outcome'
               for s in bundle['origin_steps_status'])
        or bundle['instructions'] != bundle['origin_instructions']):
        raise ValueError('Контекст повторного извлечения изменён')
    try:
        conf,old_conf = routing.get('configuration',{}),origin_routing.get('configuration',{})
        if (jobs.extractor_configuration(conf) != jobs.extractor_configuration(old_conf)
            or routing.get('bindings',{}).get('extractor') != origin_routing.get('bindings',{}).get('extractor')):
            raise ValueError('Маршрут извлечения изменён')
        origin = SimpleNamespace(routing=origin_routing,source=origin_source,instructions=bundle['origin_instructions'])
        if not jobs.reusable_extractor_identity(origin,record):
            raise ValueError('Модель извлечения не подтверждена')
        selection = jobs.extractor_quote_selection(conf)
        payload = jobs.extractor_payload(source,bundle['instructions'],jobs.extractor_retry_quotes(conf),
                                         quote_selection=selection, basis_method=conf.get('extraction_basis_method'))
        prompts=conf.get('prompts',{})
        prompt=prompts.get('base_instruction',jobs.EDITORIAL_INSTRUCTION)
        prompt+=prompts.get('base_templates',jobs.PROMPTS)['extractor']
        prompt+='\n'+prompts.get('values',{}).get('extractor','')
        schema=jobs.extractor_schema(source,conf)
        if (record.get('role') != 'extractor' or record.get('status') != 'succeeded'
            or record.get('extractor_input_version') != (2 if selection else 1)
            or record.get('fallback_index') is not None or record.get('target_revision_id') != revision.id
            or record.get('source_manifest_hash') != literature.manifest_hash(source)
            or record.get('source_hash') != hashlib.sha256(payload.encode()).hexdigest()
            or record.get('prompt_sha256') != hashlib.sha256(prompt.encode()).hexdigest()
            or record.get('schema_sha256') != hashlib.sha256(json.dumps(schema,sort_keys=True).encode()).hexdigest()
            or not extraction_quotes.verify(revision.text,record)
            or copied != dict(record,status='reused',origin_run_id=bundle['origin_run_id'],
                              reused_for_manifest_hash=literature.manifest_hash(source))):
            raise ValueError('Ответ извлечения не соответствует запросу')
        output=record.get('output',{}).get('facts'); extraction=record.get('extraction',{}); ids=extraction.get('ids')
        facts=bundle['facts']
        if (not isinstance(output,list) or not isinstance(ids,list) or not isinstance(facts,list)
            or extraction.get('rejected') or len(ids) != len(output) or len(ids) != len(facts)
            or len(set(ids)) != len(ids)):
            raise ValueError('Утверждения повторного извлечения неполные')
        from .extraction_basis import allowed_ids

        basis_ids=allowed_ids(source,conf)
        for fact,row,fact_id in zip(facts,output,ids):
            if (not isinstance(fact,dict) or set(fact) != set(FACT_FIELDS) or not isinstance(row,dict)
                or fact['id'] != fact_id or fact['project_id'] != project_id
                or basis_ids is not None and fact['basis_event_id'] is not None and fact['basis_event_id'] not in basis_ids
                or any(row.get(k) != fact[k] for k in ('subject','predicate','value','quote','modality','holder','basis_event_id'))):
                raise ValueError('Повреждена связь с утверждением')
            extraction_fingerprint(SimpleNamespace(**fact),revision)
    except (HTTPException,AttributeError,KeyError,TypeError,ValueError) as exc:
        raise ValueError('Повреждены доказательства повторного извлечения') from exc
    return True
