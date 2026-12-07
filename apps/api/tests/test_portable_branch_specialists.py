"""Synthetic ordering checks; no provider request or promotion is made."""
import copy
import pytest
from bookfactory import portable_scene_stage, specialist_source_guard


def fixtures():
    source = {'project_id': 'project', 'scene_id': 'scene', 'scene_revision_id': 'revision', 'text': 'Текст'}
    roles = ['writer', 'scene_local_preflight', 'extractor', 'continuity_reviewer', 'style_reviewer',
             'plot_expert', 'linguist', 'quality', 'quality_verifier']
    binding = {'plot_expert': {'model': 'plot'}, 'linguist': {'model': 'language'},
               'literary_critic': {'model': 'critic'}}
    intent = {'intent': {'initial_routing': {'bindings': binding, 'sequence': roles,
              'scene_branch_pipeline': 'scene-branch-ancestry-v1', 'specialists': {'terminal': 'literary_critic'}}}}
    prefix = [{'role': role, 'status': 'succeeded'} for role in roles[:5]]
    writer = {'project_id': 'project', 'run_id': 'run', 'entries': [{'kind':'receipt', 'data':{
              'response': {'actual_model':'author'}}}]}
    style = {'fence': 4, 'entries': [{'kind':'start', 'data':{'source':source}},
             {'kind':'review_result', 'data':{'record':prefix[4]}}]}
    groups=[]
    for offset, role in enumerate(roles[5:7]):
        record={'role':role, 'status':'succeeded', 'stage_index':5+offset}
        snapshot=copy.deepcopy(prefix)+[copy.deepcopy(group['entries'][1]['data']['record']) for group in groups]
        groups.append({'project_id':'project', 'run_id':'run', 'fence':5+offset, 'entries':[
            {'kind':'start','data':{'role':role,'stage_index':5+offset,'source':source,'predecessor_snapshot':snapshot}},
            {'kind':'special_result','data':{'record':record}},
            {'kind':'receipt','data':{'response':{'actual_model':'reviewer-'+str(offset),'transport':'test'}}}]})
    return groups,intent,style,writer


@pytest.mark.parametrize('bad', ['none','order','source','author','missing','repeated_fence','extra'])
def test_branch_specialist_order_and_author_identity_fail_closed(monkeypatch, bad):
    groups,intent,style,writer=fixtures()
    # This unit isolates ordering; existing stage/fence tests verify immutable
    # hashes and transport independently. These placeholders are not receipts.
    monkeypatch.setattr(portable_scene_stage,'verify_style_after_writer',lambda *_a,**_k:True)
    monkeypatch.setattr(portable_scene_stage,'_verify',lambda *_a,**_k:True)
    monkeypatch.setattr(specialist_source_guard,'verify_archive',lambda *_a,**_k:True)
    if bad == 'order': groups.reverse()
    if bad == 'source': groups[1]['entries'][0]['data']['source']={'text':'changed'}
    if bad == 'author': groups[0]['entries'][2]['data']['response']['actual_model']='author'
    if bad == 'missing': groups[1]['entries'].pop(1)
    if bad == 'repeated_fence': groups[1]['fence']=groups[0]['fence']
    if bad == 'extra': groups.append(copy.deepcopy(groups[-1]))
    args=(groups,intent,object(),style,{}, {},writer,object())
    if bad == 'none':
        assert portable_scene_stage.verify_specialists_after_writer(*args)
    else:
        with pytest.raises(ValueError):
            portable_scene_stage.verify_specialists_after_writer(*args)


def test_branch_specialist_predecessors_remain_read_only_and_fail_closed(monkeypatch):
    from types import SimpleNamespace
    from bookfactory import (scene_branch_specialist_provenance as proof, scene_specialist_provenance,
                             scene_stage_evidence, scene_writer_provenance, scene_review_provenance)
    for module in (proof,scene_specialist_provenance,scene_stage_evidence,scene_writer_provenance):
        monkeypatch.setattr(module,'ENABLED',True)
    monkeypatch.setattr(scene_review_provenance,'valid_style_predecessor',lambda *_a,**_k:False)
    run=SimpleNamespace(kind='write',source={'branch_id':'branch'},status='queued',stage=5,steps=[{}]*5,
        routing={'scene_branch_pipeline':'scene-branch-ancestry-v1','specialists':{'terminal':'literary_critic'},
                 'bindings':{'plot_expert':{'model':'plot'},'literary_critic':{'model':'critic'}},
                 'sequence':['writer','scene_local_preflight','extractor','continuity_reviewer','style_reviewer',
                             'plot_expert','quality','quality_verifier']})
    assert not proof.valid_predecessors(object(),run,6,require_current=True)
    for rows in ([],[SimpleNamespace(fence=3,kind='receipt'),SimpleNamespace(fence=3,kind='receipt')]):
        with pytest.raises(ValueError): proof.find_receipt(rows,3)


def test_specialist_public_preflight_fails_closed(monkeypatch):
    from types import SimpleNamespace
    from bookfactory import scene_branch_specialist_provenance as guard, scene_branch_contract
    from bookfactory import scene_specialist_provenance, scene_stage_evidence, scene_writer_provenance, specialist_source_guard
    for module in (guard, scene_branch_contract, scene_specialist_provenance, scene_stage_evidence, scene_writer_provenance):
        monkeypatch.setattr(module, 'ENABLED', True)
    monkeypatch.setattr(specialist_source_guard, 'installed', lambda _db: True)
    def binding(model):
        return {'provider':'ollama', 'model':model, 'resolved_model':model, 'family':'test', 'fallbacks':[]}
    bindings={'writer':binding('glm-5.3'), 'extractor':binding('glm-5.3-flash'),
              'continuity_reviewer':binding('deepseek'), 'style_reviewer':binding('glm-5.3'),
              'plot_expert':binding('plot'), 'literary_critic':binding('kimi'),
              'quality':binding('kimi'), 'quality_verifier':binding('deepseek')}
    route={'bindings':bindings, 'scene_branch_pipeline':scene_branch_contract.METHOD,
           'branch_writer_guard_method':scene_branch_contract.WRITER_FENCE_METHOD, 'specialists':{'test':True},
           'sequence':['writer','scene_local_preflight','extractor','continuity_reviewer','style_reviewer',
                       'plot_expert','quality','quality_verifier']}
    run=SimpleNamespace(kind='write',source={'branch_id':'branch'},routing=route)
    assert guard.route_supported(None,run)
    import copy
    batch_route=copy.deepcopy(route); batch_route['batch_draft']={'id':'synthetic'}
    assert guard.route_supported(None,SimpleNamespace(kind='write',source=run.source,routing=batch_route))
    for mutate in (
        lambda r: r['bindings']['plot_expert'].update(model='glm-5.3',resolved_model='glm-5.3'),
        lambda r: r['bindings']['plot_expert'].update(model='deepseek',resolved_model='deepseek'),
        lambda r: r['bindings']['plot_expert'].update(provider='google'),
        lambda r: r['bindings']['plot_expert'].update(resolved_model=None),
        lambda r: r['bindings']['plot_expert'].update(fallbacks=[binding('other')]),
        lambda r: r.update(sequence=r['sequence'][:-1]),
        lambda r: r['bindings'].pop('literary_critic'),
    ):
        changed=copy.deepcopy(route); mutate(changed)
        assert not guard.route_supported(None,SimpleNamespace(kind='write',source=run.source,routing=changed))
    monkeypatch.setattr(guard, 'ENABLED', False)
    assert not guard.route_supported(None,run)
