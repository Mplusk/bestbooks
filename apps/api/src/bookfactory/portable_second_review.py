"""Verify post-continuity evidence after two edits; never authorize execution.

This verifies complete archived stages only. Current source/configuration,
database locks, retries and publication remain separate runtime decisions.
"""
from . import portable_scene_stage, specialist_source_guard


def _one(bundle,kind):
    entries=[entry for entry in bundle.get('entries',[]) if isinstance(entry,dict) and entry.get('kind')==kind]
    if len(entries)!=1 or not isinstance(entries[0].get('data'),dict):
        raise ValueError('Не найдена единственная запись этапа')
    return entries[0]['data']


def _completed(bundle):
    specialist_source_guard.verify_archive(bundle)
    fence=bundle.get('source_fence_history')
    if not isinstance(fence,dict) or fence.get('status')!='completed' or fence.get('release') is not None:
        raise ValueError('Не подтверждён завершённый вызов этапа')
    response=_one(bundle,'receipt').get('response')
    if (not isinstance(response,dict) or response.get('transport') not in {'provider','test'}
        or not isinstance(response.get('actual_model'),str) or not response['actual_model'].strip()):
        raise ValueError('Не подтверждена фактическая модель этапа')
    return response


def _report(result,reports,source):
    saved=result.get('validation')
    if not isinstance(saved,dict) or not isinstance(saved.get('id'),str):
        raise ValueError('Нет сохранённого отчёта проверки')
    row=reports.get(saved['id'])
    get=lambda key: row.get(key) if isinstance(row,dict) else getattr(row,key,None)
    if (row is None or saved.get('project_id')!=source.get('project_id')
        or any(get(key)!=saved.get(key) for key in ('id','project_id','scene_id','revision_id','status','coverage','issues'))):
        raise ValueError('Исторический отчёт не совпадает с доказательством')


def verify(continuity,stages,revision,extractor,original_bundle,prior,reports):
    """Verify a nonempty prefix of style, quality, and independent quality.

    ``reports`` maps original historical IDs to project-scoped validation rows.
    Archive ValidationRecord omits project_id; callers must bind it to the
    independently validated Archive.source_project_id before verification.
    The returned boolean is an evidence result, not a permission or a verdict.
    """
    from .jobs import quality_identity_overlap
    if not isinstance(stages,list) or not 1<=len(stages)<=3 or not isinstance(reports,dict):
        raise ValueError('Неизвестный префикс последующих проверок')
    portable_scene_stage.verify_continuity_after_second_edit(continuity,revision,extractor,original_bundle,prior)
    _completed(continuity)
    before=_one(continuity,'start'); previous=_one(continuity,'review_result')
    if previous.get('method')!='scene-continuity-result-v1': raise ValueError('Не найдена проверка канона')
    _report(previous,reports,before['source'])
    first=prior['previous']['previous']; second=prior['previous']
    editors=[_one(first['editor'],'receipt').get('response'),_one(second['editor'],'receipt').get('response')]
    if any(not isinstance(item,dict) or not isinstance(item.get('actual_model'),str)
           or not item['actual_model'].strip() for item in editors):
        raise ValueError('Не подтверждены модели обеих правок')
    previous_bundle=continuity
    primary=None
    for role,bundle in zip(('style_reviewer','quality','quality_verifier'),stages,strict=False):
        if not isinstance(bundle,dict): raise ValueError('Повреждён этап')
        start=_one(bundle,'start'); record=previous.get('record'); prefix=before.get('predecessor_snapshot')
        if (bundle.get('run_id')!=continuity.get('run_id') or bundle.get('project_id')!=continuity.get('project_id')
            or type(bundle.get('fence')) is not int or type(previous_bundle.get('fence')) is not int
            or bundle['fence']<=previous_bundle['fence'] or start.get('role')!=role
            or type(start.get('stage_index')) is not int or type(before.get('stage_index')) is not int
            or start['stage_index']!=before['stage_index']+1
            or start.get('source')!=before.get('source') or start.get('accepted_revision_id')!=before.get('accepted_revision_id')
            or not isinstance(prefix,list) or not isinstance(record,dict)
            or start.get('predecessor_snapshot')!=[*prefix,record]):
            raise ValueError('Этап не связан с точным предыдущим результатом')
        response=_completed(bundle)
        if any(quality_identity_overlap({'model':editor['actual_model']},{'model':response['actual_model']}) for editor in editors):
            raise ValueError('Проверку выполнила модель редактора')
        portable_scene_stage._verify(bundle,first['intent'],revision,accepted_revision=first['accepted_revision'],
                                     authorized_source=start['source'])
        if role in {'quality','quality_verifier'} and any(
            isinstance(entry,dict) and entry.get('kind')=='quote_reject' for entry in bundle.get('entries',[])
        ):
            if bundle is not stages[-1] or any(isinstance(entry,dict) and entry.get('kind')=='quality_result'
                                                for entry in bundle.get('entries',[])):
                raise ValueError('Отклонённый ответ не может продолжить проверку')
            # A verified rejection is inert history, not a literary result.
            return True
        result=_one(bundle,'review_result' if role=='style_reviewer' else 'quality_result')
        method={'style_reviewer':'scene-style-result-v1','quality':'scene-quality-result-v1',
                'quality_verifier':'scene-quality-verifier-result-v1'}[role]
        current=result.get('record')
        if (result.get('method')!=method or not isinstance(current,dict) or current.get('role')!=role
            or current.get('status')!='succeeded' or current.get('stage_index')!=start['stage_index']):
            raise ValueError('Результат не соответствует этапу')
        if role=='style_reviewer': _report(result,reports,start['source'])
        if role=='quality': primary=response
        if role=='quality_verifier' and (not primary or quality_identity_overlap(
            {'model':primary['actual_model']},{'model':response['actual_model']})):
            raise ValueError('Литературные оценки выполнила одна модель')
        before,previous,previous_bundle=start,result,bundle
    return True
