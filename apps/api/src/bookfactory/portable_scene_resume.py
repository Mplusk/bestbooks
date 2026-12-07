"""Historical resume intents: never executable after archive restore."""
import copy
from . import archive_evidence, literature, scene_resume
from .jobs import Run


def verified_writer_identity(bundle, writer):
    """Recover a writer identity only from the linked immutable archive receipt."""
    entries=writer.get('entries',[]) if isinstance(writer,dict) else []
    transitions=[x for x in entries if isinstance(x,dict) and x.get('kind')=='transition']
    receipts=[x for x in entries if isinstance(x,dict) and x.get('kind')=='receipt']
    intent=bundle.get('intent',{}) if isinstance(bundle,dict) else {}
    if (len(transitions)!=1 or len(receipts)!=1 or not isinstance(intent,dict)
        or transitions[0].get('id')!=intent.get('writer_transition_id')
        or transitions[0].get('data_hash')!=intent.get('writer_transition_hash')
        or writer.get('run_id')!=bundle.get('origin_run_id') or writer.get('project_id')!=bundle.get('project_id')
        or not isinstance(transitions[0].get('data'),dict)
        or not isinstance(receipts[0].get('data'),dict)):
        raise ValueError('Не найдено доказательство автора')
    raw=receipts[0]['data'].get('response')
    if not isinstance(raw,dict) or raw.get('provider') not in {'openai','deepseek','gigachat','ollama'}:
        raise ValueError('Не подтверждён провайдер автора')
    identity={key:raw.get(key) for key in ('provider','model','actual_model')}
    if any(not isinstance(value,str) or not value.strip() for value in identity.values()):
        raise ValueError('Не подтверждена модель автора')
    from .writer_resume import equivalent_source
    if not equivalent_source(transitions[0]['data'].get('after_source'),bundle.get('source'),identity):
        raise ValueError('История автора не соответствует источнику продолжения')
    return {'role':'writer','status':'succeeded',**identity}


def verify_writer_review_links(bundle, writer, stages):
    """Bind applied review to the original author and verified extraction."""
    from .jobs import quality_identity_overlap
    def entries(group,kind):
        return [entry.get('data') for entry in group.get('entries',[])
                if isinstance(entry,dict) and entry.get('kind')==kind]
    writer_receipts=entries(writer,'receipt'); writer_starts=entries(writer,'start')
    author=writer_receipts[0].get('response') if len(writer_receipts)==1 and isinstance(writer_receipts[0],dict) else None
    extracts=[stage for stage in stages if entries(stage,'extract_result')]
    reviews=[stage for stage in stages if entries(stage,'review_result') and
             any(isinstance(start,dict) and start.get('role')=='continuity_reviewer' for start in entries(stage,'start'))]
    styles=[stage for stage in stages if entries(stage,'review_result') and
            any(isinstance(start,dict) and start.get('role')=='style_reviewer' for start in entries(stage,'start'))]
    qualities=[stage for stage in stages if entries(stage,'quality_result') and
               any(isinstance(start,dict) and start.get('role')=='quality' for start in entries(stage,'start'))]
    verifiers=[stage for stage in stages if entries(stage,'quality_result') and
               any(isinstance(start,dict) and start.get('role')=='quality_verifier' for start in entries(stage,'start'))]
    if not reviews:
        if styles or qualities or verifiers: raise ValueError('Не найдена проверка канона перед стилем')
        return True
    if (len(extracts)!=1 or len(reviews)!=1 or len(writer_starts)!=1
        or not isinstance(writer_starts[0],dict) or not isinstance(author,dict) or not author.get('actual_model')):
        raise ValueError('Не найдены зависимости независимой проверки')
    extractor,review=extracts[0],reviews[0]
    previous=entries(extractor,'extract_result'); extract_starts=entries(extractor,'start')
    starts=entries(review,'start'); receipts=entries(review,'receipt')
    if (len(previous)!=1 or len(extract_starts)!=1 or len(starts)!=1 or len(receipts)!=1
        or not all(isinstance(x,dict) for x in (previous[0],extract_starts[0],starts[0],receipts[0]))
        or type(extractor.get('fence')) is not int or type(review.get('fence')) is not int or extractor['fence']>=review['fence']
        or extract_starts[0].get('source')!=bundle['source'] or starts[0].get('source')!=bundle['source']
        or extract_starts[0].get('accepted_revision_id')!=writer_starts[0].get('accepted_revision_id')
        or starts[0].get('accepted_revision_id')!=writer_starts[0].get('accepted_revision_id')
        or not isinstance(starts[0].get('predecessor_snapshot'),list)
        or sum(step==previous[0].get('record') for step in starts[0]['predecessor_snapshot'])!=1):
        raise ValueError('Проверка не связана с извлечением')
    actual=receipts[0].get('response')
    if (not isinstance(actual,dict) or not actual.get('actual_model')
        or quality_identity_overlap({'model':author['actual_model']},{'model':actual['actual_model']})):
        raise ValueError('Проверку выполнила модель автора')
    if len(styles)>1: raise ValueError('Повторная история проверки стиля')
    if (qualities or verifiers) and len(styles)!=1: raise ValueError('Не найдена проверка стиля перед литературной оценкой')
    if styles:
        style=styles[0]; style_starts=entries(style,'start'); style_receipts=entries(style,'receipt')
        continuity_result=entries(review,'review_result')
        if (len(style_starts)!=1 or len(style_receipts)!=1 or len(continuity_result)!=1
            or not all(isinstance(x,dict) for x in (style_starts[0],style_receipts[0],continuity_result[0]))
            or type(style.get('fence')) is not int or style['fence']<=review['fence']
            or style_starts[0].get('source')!=bundle['source']
            or style_starts[0].get('accepted_revision_id')!=writer_starts[0].get('accepted_revision_id')
            or not isinstance(style_starts[0].get('predecessor_snapshot'),list)
            or sum(step==continuity_result[0].get('record') for step in style_starts[0]['predecessor_snapshot'])!=1):
            raise ValueError('Проверка стиля не связана с проверкой канона')
        style_actual=style_receipts[0].get('response')
        if (not isinstance(style_actual,dict) or not style_actual.get('actual_model')
            or quality_identity_overlap({'model':author['actual_model']},{'model':style_actual['actual_model']})):
            raise ValueError('Проверку стиля выполнила модель автора')
    if len(qualities)>1: raise ValueError('Повторная история литературной оценки')
    if verifiers and len(qualities)!=1: raise ValueError('Не найдена первичная литературная оценка')
    if qualities:
        quality=qualities[0]; quality_starts=entries(quality,'start'); quality_receipts=entries(quality,'receipt')
        style_result=entries(styles[0],'review_result')
        if (len(quality_starts)!=1 or len(quality_receipts)!=1 or len(style_result)!=1
            or not all(isinstance(x,dict) for x in (quality_starts[0],quality_receipts[0],style_result[0]))
            or type(quality.get('fence')) is not int or quality['fence']<=styles[0]['fence']
            or quality_starts[0].get('source')!=bundle['source']
            or quality_starts[0].get('accepted_revision_id')!=writer_starts[0].get('accepted_revision_id')
            or not isinstance(quality_starts[0].get('predecessor_snapshot'),list)
            or sum(step==style_result[0].get('record') for step in quality_starts[0]['predecessor_snapshot'])!=1):
            raise ValueError('Литературная оценка не связана с проверкой стиля')
        quality_actual=quality_receipts[0].get('response')
        if (not isinstance(quality_actual,dict) or not quality_actual.get('actual_model')
            or quality_identity_overlap({'model':author['actual_model']},{'model':quality_actual['actual_model']})):
            raise ValueError('Литературную оценку выполнила модель автора')
    if len(verifiers)>1: raise ValueError('Повторная история независимой оценки')
    if verifiers:
        verifier=verifiers[0]; starts=entries(verifier,'start'); receipts=entries(verifier,'receipt')
        primary=entries(qualities[0],'quality_result')
        if (len(starts)!=1 or len(receipts)!=1 or len(primary)!=1
            or not all(isinstance(x,dict) for x in (starts[0],receipts[0],primary[0]))
            or type(verifier.get('fence')) is not int or verifier['fence']<=qualities[0]['fence']
            or starts[0].get('source')!=bundle['source']
            or starts[0].get('accepted_revision_id')!=writer_starts[0].get('accepted_revision_id')
            or not isinstance(starts[0].get('predecessor_snapshot'),list)
            or sum(step==primary[0].get('record') for step in starts[0]['predecessor_snapshot'])!=1):
            raise ValueError('Независимая оценка не связана с первичной')
        actual=receipts[0].get('response')
        if (not isinstance(actual,dict) or not actual.get('actual_model')
            or quality_identity_overlap({'model':author['actual_model']},{'model':actual['actual_model']})
            or quality_identity_overlap({'model':quality_actual['actual_model']},{'model':actual['actual_model']})):
            raise ValueError('Модель независимой оценки не отличается от автора и критика')
    return True


def build(db,row):
    current=db.get(Run,row.run_id)
    if not current or not scene_resume.valid(db,current,row,require_enabled=False,require_current_config=False):
        raise ValueError('Не подтверждено намерение возобновления')
    value={'format':'scene-resume-history-v1','id':row.id,'project_id':row.project_id,
           'run_id':row.run_id,'origin_run_id':row.origin_run_id,'target_stage':row.target_stage,
           'intent':copy.deepcopy(row.intent),'intent_hash':row.intent_hash,
           'source':copy.deepcopy(current.source),'routing':copy.deepcopy(current.routing)}
    verify(value)
    return value


def verify(value, project_id=None, revision=None):
    fields={'format','id','project_id','run_id','origin_run_id','target_stage','intent','intent_hash','source','routing'}
    if not isinstance(value,dict) or set(value)!=fields or value.get('format')!='scene-resume-history-v1':
        raise ValueError('Повреждена история возобновления')
    archive_evidence.check_sensitive(value)
    intent,source,routing=value['intent'],value['source'],value['routing']
    if isinstance(intent,dict) and intent.get('version')=='scene-resume-final-terminal-v1':
        from . import scene_pipeline_preflight as local, review_final_stage
        fields={'version','project_id','scene_id','origin_run_id','run_id','target_stage','source_hash','routing_hash',
                'origin_steps_hash','body_hash','instructions_hash','key_hash','prefix','style_result_id',
                'style_result_hash','final_checkpoint_id','final_checkpoint_hash'}
        prefix=intent.get('prefix')
        if (set(intent)!=fields or not isinstance(source,dict) or not scene_resume._v2_review_route(routing)
            or routing.get('review_defer_final_method')!=review_final_stage.METHOD
            or literature.manifest_hash(intent)!=value['intent_hash'] or value['target_stage']!=4 or intent['target_stage']!=4
            or intent['project_id']!=value['project_id'] or intent['scene_id']!=source.get('scene_id')
            or intent['run_id']!=value['run_id'] or intent['origin_run_id']!=value['origin_run_id']
            or value['origin_run_id']==value['run_id'] or intent['source_hash']!=literature.manifest_hash(source)
            or intent['routing_hash']!=literature.manifest_hash(routing) or not isinstance(prefix,list) or len(prefix)!=4
            or prefix[0]!=local.build(source,value['project_id'],source.get('scene_id'),0)
            or any(not isinstance(prefix[i],dict) or prefix[i].get('stage_index')!=i
                   or prefix[i].get('status')!='succeeded' or prefix[i].get('role')!=role
                   for i,role in ((1,'extractor'),(2,'continuity_reviewer'),(3,'style_reviewer')))
            or any(not isinstance(intent[k],str) or not intent[k] for k in ('style_result_id','final_checkpoint_id'))
            or (project_id is not None and value['project_id']!=project_id)):
            raise ValueError('История завершённой проверки повреждена')
        for key in ('source_hash','routing_hash','origin_steps_hash','body_hash','instructions_hash','key_hash',
                    'style_result_hash','final_checkpoint_hash'):
            digest=intent[key]
            if not isinstance(digest,str) or len(digest)!=64 or any(c not in '0123456789abcdef' for c in digest):
                raise ValueError('Некорректный хеш завершённой проверки')
        if revision is not None and (revision.id!=source.get('scene_revision_id') or revision.scene_id!=source.get('scene_id')
            or revision.text!=source.get('text') or revision.sha256!=literature.digest(revision.text)):
            raise ValueError('Завершённая проверка не соответствует ревизии')
        return True
    if isinstance(intent,dict) and intent.get('version')=='scene-resume-final-pending-v1':
        from . import scene_pipeline_preflight as local,review_final_stage
        fields={'version','project_id','scene_id','origin_run_id','run_id','target_stage','source_hash','routing_hash',
                'origin_steps_hash','body_hash','instructions_hash','key_hash','prefix','style_result_id','style_result_hash'}
        prefix=intent.get('prefix')
        if (set(intent)!=fields or not isinstance(source,dict) or not scene_resume._v2_review_route(routing)
            or routing.get('review_defer_final_method')!=review_final_stage.METHOD
            or literature.manifest_hash(intent)!=value['intent_hash'] or value['target_stage']!=4 or intent['target_stage']!=4
            or intent['project_id']!=value['project_id'] or intent['scene_id']!=source.get('scene_id')
            or intent['run_id']!=value['run_id'] or intent['origin_run_id']!=value['origin_run_id']
            or value['origin_run_id']==value['run_id'] or intent['source_hash']!=literature.manifest_hash(source)
            or intent['routing_hash']!=literature.manifest_hash(routing) or not isinstance(prefix,list) or len(prefix)!=4
            or prefix[0]!=local.build(source,value['project_id'],source.get('scene_id'),0)
            or any(not isinstance(prefix[i],dict) or prefix[i].get('stage_index')!=i
                   or prefix[i].get('status')!='succeeded' or prefix[i].get('role')!=role
                   for i,role in ((1,'extractor'),(2,'continuity_reviewer'),(3,'style_reviewer')))
            or not isinstance(intent['style_result_id'],str) or not intent['style_result_id']
            or (project_id is not None and value['project_id']!=project_id)):
            raise ValueError('История отложенного финала повреждена')
        for key in ('source_hash','routing_hash','origin_steps_hash','body_hash','instructions_hash','key_hash','style_result_hash'):
            digest=intent[key]
            if not isinstance(digest,str) or len(digest)!=64 or any(c not in '0123456789abcdef' for c in digest):
                raise ValueError('Некорректный хеш отложенного финала')
        if revision is not None and (revision.id!=source.get('scene_revision_id') or revision.scene_id!=source.get('scene_id')
            or revision.text!=source.get('text') or revision.sha256!=literature.digest(revision.text)):
            raise ValueError('Отложенный финал не соответствует ревизии')
        return True
    if isinstance(intent,dict) and intent.get('version')=='scene-resume-continuity-v1':
        from . import scene_pipeline_preflight as local
        fields={'version','project_id','scene_id','origin_run_id','run_id','target_stage','origin_was_paused',
                'source_hash','routing_hash','origin_steps_hash','body_hash','instructions_hash','key_hash',
                'prefix','review_result_id','review_result_hash'}
        prefix=intent.get('prefix')
        if (set(intent)!=fields or not isinstance(source,dict) or not scene_resume._v2_review_route(routing)
            or literature.manifest_hash(intent)!=value['intent_hash'] or value['target_stage']!=3 or intent['target_stage']!=3
            or type(intent['origin_was_paused']) is not bool or intent['project_id']!=value['project_id']
            or intent['scene_id']!=source.get('scene_id') or intent['run_id']!=value['run_id']
            or intent['origin_run_id']!=value['origin_run_id'] or value['origin_run_id']==value['run_id']
            or intent['source_hash']!=literature.manifest_hash(source) or intent['routing_hash']!=literature.manifest_hash(routing)
            or not isinstance(prefix,list) or len(prefix)!=3
            or prefix[0]!=local.build(source,value['project_id'],source.get('scene_id'),0)
            or not isinstance(prefix[1],dict) or prefix[1].get('role')!='extractor'
            or prefix[1].get('stage_index')!=1 or prefix[1].get('status')!='succeeded'
            or not isinstance(prefix[2],dict) or prefix[2].get('role')!='continuity_reviewer'
            or prefix[2].get('stage_index')!=2 or prefix[2].get('status')!='succeeded'
            or not isinstance(intent['review_result_id'],str) or not intent['review_result_id']
            or (project_id is not None and value['project_id']!=project_id)):
            raise ValueError('История переноса проверки канона повреждена')
        for key in ('source_hash','routing_hash','origin_steps_hash','body_hash','instructions_hash','key_hash','review_result_hash'):
            digest=intent[key]
            if not isinstance(digest,str) or len(digest)!=64 or any(c not in '0123456789abcdef' for c in digest):
                raise ValueError('Некорректный хеш переноса проверки канона')
        if revision is not None and (revision.id!=source.get('scene_revision_id') or revision.scene_id!=source.get('scene_id')
            or revision.text!=source.get('text') or revision.sha256!=literature.digest(revision.text)):
            raise ValueError('История проверки канона не соответствует ревизии')
        return True
    if isinstance(intent,dict) and intent.get('version')=='scene-resume-extract-v3':
        from . import scene_pipeline_preflight as local
        fields={'version','project_id','scene_id','origin_run_id','run_id','target_stage','origin_was_paused',
                'source_hash','routing_hash','origin_steps_hash','body_hash','instructions_hash','key_hash',
                'prefix','extract_result_id','extract_result_hash'}
        if (set(intent)!=fields or not isinstance(source,dict) or not scene_resume._v2_review_route(routing)
            or literature.manifest_hash(intent)!=value['intent_hash'] or value['target_stage']!=2 or intent['target_stage']!=2
            or type(intent['origin_was_paused']) is not bool or intent['project_id']!=value['project_id']
            or intent['scene_id']!=source.get('scene_id') or intent['run_id']!=value['run_id']
            or intent['origin_run_id']!=value['origin_run_id'] or value['origin_run_id']==value['run_id']
            or intent['source_hash']!=literature.manifest_hash(source) or intent['routing_hash']!=literature.manifest_hash(routing)
            or not isinstance(intent['prefix'],list) or len(intent['prefix'])!=2
            or intent['prefix'][0]!=local.build(source,value['project_id'],source.get('scene_id'),0)
            or not isinstance(intent['prefix'][1],dict) or intent['prefix'][1].get('role')!='extractor'
            or intent['prefix'][1].get('stage_index')!=1 or intent['prefix'][1].get('status')!='succeeded'
            or not isinstance(intent['extract_result_id'],str) or not intent['extract_result_id']
            or (project_id is not None and value['project_id']!=project_id)):
            raise ValueError('История переноса извлечения повреждена')
        for key in ('source_hash','routing_hash','origin_steps_hash','body_hash','instructions_hash','key_hash','extract_result_hash'):
            digest=intent[key]
            if not isinstance(digest,str) or len(digest)!=64 or any(c not in '0123456789abcdef' for c in digest):
                raise ValueError('Некорректный хеш переноса извлечения')
        if revision is not None and (revision.id!=source.get('scene_revision_id') or revision.scene_id!=source.get('scene_id')
            or revision.text!=source.get('text') or revision.sha256!=literature.digest(revision.text)):
            raise ValueError('История извлечения не соответствует ревизии')
        return True
    if isinstance(intent,dict) and intent.get('version')=='writer-resume-v1':
        from . import scene_pipeline_intent
        expected={'version','project_id','scene_id','origin_run_id','run_id','target_stage','writer_transition_id',
                  'writer_transition_hash','source_hash','routing_hash','origin_steps_hash','body_hash',
                  'instructions_hash','key_hash','prefix'}
        if (set(intent)!=expected or not isinstance(source,dict) or not isinstance(routing,dict)
            or literature.manifest_hash(intent)!=value['intent_hash'] or value['target_stage']!=1
            or intent['target_stage']!=1 or intent['project_id']!=value['project_id']
            or intent['scene_id']!=source.get('scene_id') or intent['run_id']!=value['run_id']
            or intent['origin_run_id']!=value['origin_run_id'] or value['origin_run_id']==value['run_id']
            or not isinstance(intent['writer_transition_id'],str) or not intent['writer_transition_id']
            or intent['source_hash']!=literature.manifest_hash(source)
            or intent['routing_hash']!=literature.manifest_hash(routing) or intent['prefix']!=[]
            or not scene_pipeline_intent.non_google_routes(routing)
            or (project_id is not None and value['project_id']!=project_id)):
            raise ValueError('История написания не соответствует возобновлению')
        for key in ('writer_transition_hash','source_hash','routing_hash','origin_steps_hash','body_hash','instructions_hash','key_hash'):
            digest=intent[key]
            if not isinstance(digest,str) or len(digest)!=64 or any(c not in '0123456789abcdef' for c in digest):
                raise ValueError('Некорректный хеш написания')
        if revision is not None and (revision.id!=source.get('scene_revision_id') or revision.scene_id!=source.get('scene_id')
            or revision.text!=source.get('text') or revision.sha256!=literature.digest(revision.text)):
            raise ValueError('История написания не соответствует ревизии')
        return True
    expected={'version','project_id','scene_id','origin_run_id','run_id','target_stage',
              'source_hash','routing_hash','origin_steps_hash','body_hash','instructions_hash','prefix','key_hash'}
    if (not isinstance(intent,dict) or set(intent)!=expected or not isinstance(source,dict) or not isinstance(routing,dict)
        or intent.get('version') not in {'scene-resume-v1','scene-resume-paused-v2'} or literature.manifest_hash(intent)!=value['intent_hash']
        or intent.get('project_id')!=value['project_id'] or intent.get('run_id')!=value['run_id']
        or intent.get('origin_run_id')!=value['origin_run_id'] or intent.get('scene_id')!=source.get('scene_id')
        or type(value['target_stage']) is not int or value['target_stage'] not in range(4)
        or intent.get('target_stage')!=value['target_stage'] or value['run_id']==value['origin_run_id']
        or intent.get('source_hash')!=literature.manifest_hash(source)
        or intent.get('routing_hash')!=literature.manifest_hash(routing)
        or not isinstance(intent.get('prefix'),list)
        or len(intent['prefix'])!=(0 if value['target_stage']==0 else 1)
        or not scene_resume._supported_route(routing,value['target_stage'])
        or (project_id is not None and value['project_id']!=project_id)):
        raise ValueError('История возобновления не соответствует снимку')
    if intent.get('version')=='scene-resume-paused-v2' and (value['target_stage']!=1 or not scene_resume._v2_review_route(routing)):
        raise ValueError('Некорректный перенос остановленного конвейера')
    for key in ('source_hash','routing_hash','origin_steps_hash','body_hash','instructions_hash','key_hash'):
        digest=intent.get(key)
        if not isinstance(digest,str) or len(digest)!=64 or any(c not in '0123456789abcdef' for c in digest):
            raise ValueError('Некорректный хеш возобновления')
    if intent['prefix']:
        step=intent['prefix'][0]
        if scene_resume._v2_review_route(routing):
            from . import scene_pipeline_preflight as local
            try: expected=local.build(source,value['project_id'],source.get('scene_id'),0)
            except (ValueError,TypeError,KeyError,AttributeError) as exc: raise ValueError('Некорректная локальная проверка') from exc
            if (value['target_stage']!=1 or routing.get('local_checkpoint_method')!='scene-local-checkpoint-v1'
                or step!=expected or step.get('status')!='succeeded'):
                raise ValueError('Некорректный локальный префикс')
        elif (not isinstance(step,dict) or step.get('role')!='extractor' or step.get('status')!='reused'
              or step.get('origin_run_id')!=value['origin_run_id']
              or step.get('reused_for_manifest_hash')!=intent['source_hash']):
            raise ValueError('Некорректный префикс возобновления')
    if revision is not None and (revision.id!=source.get('scene_revision_id') or revision.scene_id!=source.get('scene_id')
        or revision.text!=source.get('text') or revision.sha256!=literature.digest(revision.text)):
        raise ValueError('История возобновления не соответствует ревизии')
    return True
