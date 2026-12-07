"""Narrow opt-in for holding author-model style output as an untrusted candidate."""
from . import style_confirmation_journal as journal, style_confirmation_runner as runner

METHOD='style-self-candidate-v1'


class StyleRouteError(ValueError):
    """Safe user-facing explanation of an unusable explicit verifier route."""


def verifier_route(routing):
    """Use the explicitly assigned critic when present; never silently replace it."""
    bindings=routing.get('bindings',{})
    if not isinstance(bindings,dict):
        raise StyleRouteError('Не найдены назначения моделей')
    if routing.get('scene_branch_pipeline') and 'literary_critic' not in bindings:
        raise StyleRouteError('Для ветки не назначен независимый литературный критик')
    if 'literary_critic' in bindings:
        role='literary_critic'
    else:
        role=routing.get('quality_verifier_role')
        if not isinstance(role,str):
            raise StyleRouteError('Не назначен независимый литературный проверяющий')
    binding=bindings.get(role) if role=='literary_critic' else bindings.get('quality_verifier')
    if (not isinstance(binding,dict) or binding.get('fallbacks') or binding.get('provider') not in runner.ALLOWED
        or not binding.get('model') or not binding.get('resolved_model') or not binding.get('family')):
        raise StyleRouteError('Назначение независимого проверяющего не подтверждено или содержит резервные модели')
    names=runner._identity_names(binding)
    for producer in ('writer','style_reviewer','extractor'):
        other=bindings.get(producer)
        if (not isinstance(other,dict) or not other.get('model') or not other.get('resolved_model')
            or not names.isdisjoint(runner._identity_names(other))):
            raise StyleRouteError('Модель проверяющего совпадает с моделью автора или извлечения фактов')
    return role,binding


def eligible(db,run):
    try:
        routing=run.routing
        if (not journal.ENABLED or not runner.ENABLED or not journal.installed(db)
            or run.kind!='write'
            or routing.get('provisional_base')
            or routing.get('sequence',[])[:5]!=['writer','scene_local_preflight','extractor','continuity_reviewer','style_reviewer']):
            return False
        if run.source.get('branch_id') is not None:
            from . import scene_branch_contract
            if routing.get('branch_writer_guard_method')!=scene_branch_contract.WRITER_FENCE_METHOD:
                return False
            scene_branch_contract.capture(db,run)
        bindings=routing['bindings']; writer=bindings['writer']; style=bindings['style_reviewer']
        extractor=bindings['extractor']; _,verifier=verifier_route(routing)
        if any(not isinstance(binding,dict) or binding.get('fallbacks') or binding.get('provider') not in runner.ALLOWED
               or not binding.get('model') or not binding.get('resolved_model')
               for binding in (writer,style,extractor,verifier)):
            return False
        if writer['provider']!=style['provider'] or runner._name(writer['resolved_model'])!=runner._name(style['resolved_model']):
            return False
        candidate=runner._identity_names(verifier)
        return bool(candidate and all(candidate.isdisjoint(runner._identity_names(binding))
                                      for binding in (writer,style,extractor)))
    except (ValueError,TypeError,KeyError,AttributeError):
        return False
