"""Narrow opt-in for holding author-model style output as an untrusted candidate."""
from . import style_confirmation_journal as journal, style_confirmation_runner as runner

METHOD='style-self-candidate-v1'


def eligible(db,run):
    try:
        routing=run.routing
        if (not journal.ENABLED or not runner.ENABLED or not journal.installed(db)
            or run.kind!='write' or run.source.get('branch_id') is not None
            or routing.get('provisional_base')
            or routing.get('sequence',[])[:5]!=['writer','scene_local_preflight','extractor','continuity_reviewer','style_reviewer']):
            return False
        bindings=routing['bindings']; writer=bindings['writer']; style=bindings['style_reviewer']
        extractor=bindings['extractor']; verifier=bindings['quality_verifier']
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
