"""Preserve original two-reviewer state evidence, without authorising reuse."""
import copy
from types import SimpleNamespace
from sqlalchemy import select

from . import archive_evidence, literature, semantic
from .fact_state_review import METHOD, ALLOWED_PROVIDERS, assess, candidates
from .jobs import Run
from .portable_story_event import FACT_FIELDS, fields


def verify(bundle, text, markers, *, require_author=False, allow_legacy=False):
    keys={'run_id','report_id','source','routing','steps','facts','world_snapshot','authors'}
    legacy=isinstance(bundle,dict) and set(bundle)==keys
    if not isinstance(bundle,dict) or (set(bundle)!=keys|{'instructions'} and not (legacy and allow_legacy)):
        raise ValueError('Повреждён пакет доказательств состояния')
    archive_evidence.check_sensitive(bundle)
    source,routing,steps,world=bundle['source'],bundle['routing'],bundle['steps'],bundle['world_snapshot']
    if (not isinstance(source,dict) or source.get('text')!=text or not isinstance(routing,dict)
        or routing.get('fact_state_review_method')!=METHOD or not isinstance(steps,list)
        or (not legacy and not isinstance(bundle['instructions'],str))
        or world!=routing.get('story_event_world_snapshot') or not isinstance(bundle['facts'],list)
        or not isinstance(markers,list) or len(markers)!=len(bundle['facts'])):
        raise ValueError('Не подтверждён снимок состояния')
    run=SimpleNamespace(id=bundle['run_id'],project_id=source.get('project_id'),
        scene_id=source.get('scene_id'),source=source,routing=routing,
        instructions=bundle.get('instructions',''))
    selected={}
    for role in ('extractor','continuity_reviewer','style_reviewer','final_validate'):
        matches=[step for step in steps if isinstance(step,dict) and step.get('role')==role]
        if len(matches)!=1: raise ValueError('Неполная история проверки состояния')
        selected[role]=matches[0]
    extractor=selected['extractor']; output=extractor.get('output') or {}; extraction=extractor.get('extraction') or {}
    extracted=output.get('facts'); ids=extraction.get('ids')
    extractor_identity=literature.scene_step_identity(run,'extractor',extractor)
    if (not isinstance(extracted,list) or not isinstance(ids,list) or len(extracted)!=len(ids)
        or len(set(ids))!=len(ids) or extraction.get('rejected')
        or not extractor_identity or extractor_identity.get('provider') not in ALLOWED_PROVIDERS
        or extractor.get('target_revision_id')!=source.get('scene_revision_id')
        or extractor.get('source_manifest_hash')!=literature.manifest_hash(source)):
        raise ValueError('Нет полного исходного извлечения состояния')
    critics=[literature.scene_step_identity(run,role,selected[role])
             for role in ('continuity_reviewer','style_reviewer')]
    if not any(critic and literature.distinct_scene_reviewers(extractor_identity,critic) for critic in critics):
        raise ValueError('Нет независимой проверки извлечения')
    if not isinstance(bundle['authors'],list) or (require_author and not bundle['authors']):
        raise ValueError('Нет доказательств модели автора')
    for author in bundle['authors']:
        if (not isinstance(author,dict) or set(author)!={'project_id','scene_id','routing','steps'}
            or author['project_id']!=source.get('project_id') or author['scene_id']!=source.get('scene_id')
            or not isinstance(author['steps'],list)):
            raise ValueError('Повреждена история модели автора')
        authored=SimpleNamespace(**author); identities=[]; editor=None
        for step in author['steps']:
            if not isinstance(step,dict): raise ValueError('Повреждён ответ модели автора')
            if step.get('role')=='editor' and step.get('status')=='succeeded': editor=step
            if step.get('result_revision_id')!=source.get('scene_revision_id'): continue
            if step.get('role')=='writer' and step.get('output')==text:
                identities.append(literature.scene_step_identity(authored,'writer',step))
            elif step.get('role') in {'regression_previous','regression_original'} and editor and editor.get('candidate')==text:
                identities.append(literature.scene_step_identity(authored,'editor',editor))
            else: raise ValueError('Ревизия не соответствует ответу модели автора')
        if not identities or any(not identity or not any(critic and literature.distinct_scene_reviewers(identity,critic)
                                      for critic in critics) for identity in identities):
            raise ValueError('Не подтверждена независимость от модели автора')
    from .extraction_quotes import METHOD as QUOTE_METHOD, verify as verify_quotes, verify_input
    if ((not legacy and (extractor.get('extractor_input_version')!=2 or
                         extractor.get('quote_selection_method')!=QUOTE_METHOD))
        or not verify_quotes(text,extractor) or not verify_input(run,extractor)):
        raise ValueError('Не подтверждён ввод и цитаты извлечения')
    expected=sorted(row['item_hash'] for row in candidates(output))
    for role in ('continuity_reviewer','style_reviewer'):
        rows=(selected[role].get('output') or {}).get('fact_state_assessments')
        if (not isinstance(rows,list) or any(not isinstance(row,dict) for row in rows)
            or sorted(row.get('item_hash','') for row in rows)!=expected):
            raise ValueError('Не подтверждены все предложенные состояния')
    final=selected['final_validate']; final_output=final.get('output') or {}; coverage=final_output.get('coverage') or {}
    if (final_output.get('id')!=bundle['report_id'] or coverage.get('fact_states')!=markers
        or coverage.get('fact_state_run_id')!=bundle['run_id']
        or coverage.get('source_manifest_hash')!=literature.manifest_hash(source)):
        raise ValueError('Нет связанного отчёта о состояниях')
    seen=set()
    for marker,raw in zip(markers,bundle['facts'],strict=True):
        if not isinstance(marker,dict) or not isinstance(raw,dict) or set(raw)!=set(FACT_FIELDS):
            raise ValueError('Повреждено состояние')
        fact_id=raw.get('id')
        if fact_id in seen or fact_id!=marker.get('fact_id') or ids.count(fact_id)!=1:
            raise ValueError('Повтор или отсутствие состояния в извлечении')
        seen.add(fact_id); extracted_fact=extracted[ids.index(fact_id)]
        if (not isinstance(extracted_fact,dict) or any(extracted_fact.get(k)!=raw[k] for k in
            ('subject','predicate','value','quote','modality','holder','basis_event_id'))):
            raise ValueError('Состояние изменено после извлечения')
        fact=SimpleNamespace(**raw)
        if assess(fact,source,selected,run,world)!=marker:
            raise ValueError('Вердикты состояния изменены')
    return True


def capture(db, report, text):
    markers=(report.coverage or {}).get('fact_states')
    if not isinstance(markers,list) or not markers:
        raise ValueError('Нет доказательств состояний')
    archived=report.coverage.get('archived_fact_state_bundle')
    revision=db.get(literature.Revision,report.revision_id)
    require_author=bool(revision and revision.source=='ai')
    if archived:
        # Older packages are historical only; imported projects remain
        # restored_unverified and can never authorise live promotion.
        verify(archived,text,markers,require_author=require_author,allow_legacy=True)
        return archived
    run=db.get(Run,report.coverage.get('fact_state_run_id'))
    if (not run or run.project_id!=report.project_id or run.scene_id!=report.scene_id
        or literature.manifest_hash(run.source)!=report.coverage.get('source_manifest_hash')):
        raise ValueError('Нет исходной проверки состояния')
    steps=[]
    for role in ('extractor','continuity_reviewer','style_reviewer','final_validate'):
        matches=[step for step in (run.steps or []) if isinstance(step,dict) and step.get('role')==role
                 and (role=='final_validate' or step.get('status')=='succeeded')]
        if len(matches)!=1: raise ValueError('Нет единственного исходного ответа')
        steps.append(copy.deepcopy(matches[0]))
    facts=[]; world=run.routing.get('story_event_world_snapshot')
    for marker in markers:
        fact=db.get(literature.Fact,marker.get('fact_id'))
        if not fact: raise ValueError('Исходное состояние не найдено')
        for entity_id in (marker.get('subject_entity_id'),marker.get('target_entity_id')):
            if entity_id is None: continue
            entity=db.get(semantic.Entity,entity_id)
            snapshots=[e for e in (world or {}).get('entities',[]) if isinstance(e,dict) and e.get('id')==entity_id]
            if (not entity or len(snapshots)!=1 or any(snapshots[0].get(k)!=getattr(entity,k)
                for k in ('id','project_id','kind','name','aliases'))):
                raise ValueError('Исходная сущность состояния изменилась')
        facts.append(fields(fact,FACT_FIELDS))
    authors=[]
    if require_author:
        for author_run in db.scalars(select(Run).where(Run.project_id==report.project_id,
                Run.scene_id==report.scene_id,Run.kind=='write')):
            if list(literature.revision_author_calls(author_run,revision.id)):
                relevant=[step for step in author_run.steps if step.get('role') in
                          {'writer','editor','regression_previous','regression_original'}]
                authors.append({'project_id':author_run.project_id,'scene_id':author_run.scene_id,
                                'routing':copy.deepcopy(author_run.routing),'steps':copy.deepcopy(relevant)})
    bundle={'run_id':run.id,'report_id':report.id,'source':copy.deepcopy(run.source),
        'routing':copy.deepcopy(run.routing),'steps':steps,'facts':facts,'world_snapshot':copy.deepcopy(world),
        'authors':authors,'instructions':run.instructions or ''}
    verify(bundle,text,markers,require_author=require_author)
    return bundle
