"""Budget changes preserve saved runs, known model caps and frozen archives."""
import pytest
from pydantic import ValidationError
from bookfactory.archive_evidence import check_routing
from bookfactory.capabilities import generation_limits
from bookfactory.providers import Target
from bookfactory.settings import Limits
from bookfactory.anchor_disclosure_continuation import ContinueRequest


def test_settings_and_role_allow_128k_but_reject_higher():
    limits = Limits(context_tokens=1048576, writer_output=128000, review_output=128000)
    assert (limits.context_tokens, limits.writer_output, limits.review_output)==(1048576,128000,128000)
    assert Target(connection_id='c', model='m', output_limit=128000).output_limit==128000
    assert ContinueRequest(operator='owner',output_limit=128000).output_limit==128000
    for args in ({'context_tokens':1048577},{'writer_output':128001},{'review_output':128001}):
        with pytest.raises(ValidationError): Limits(**args)
    with pytest.raises(ValidationError): Target(connection_id='c',model='m',output_limit=128001)
    with pytest.raises(ValidationError): ContinueRequest(operator='owner',output_limit=128001)
    assert Limits().model_dump()['context_tokens']==64000
    assert Limits().model_dump()['review_output']==8000


def test_frozen_policy_legacy_and_new_with_known_provider_cap():
    old={'provider':'ollama','model':'glm-5.3-flash','input_limit':128000,
         'reasoning_effort':'high','extraction_output_default':64000}
    new={**old,'extraction_output_default':128000}
    assert generation_limits(old,128000,8000,structured=True)==(128000,64000)
    assert generation_limits(new,128000,8000,structured=True)==(128000,128000)
    assert generation_limits({**new,'catalog_output_limit':32000},128000,8000,structured=True)==(128000,32000)
    assert generation_limits({**new,'output_limit':12000},128000,8000,structured=True)==(128000,12000)
    assert generation_limits(new,128000,8000,structured=True,limits_version=1)==(128000,8000)
    for route in (old,new): check_routing({'bindings':{'extractor':route}})
    with pytest.raises(ValueError): check_routing({'bindings':{'extractor':{**new,'extraction_output_default':127999}}})


def test_new_explicit_budgets_and_shared_window_do_not_override_real_cap():
    binding={'provider':'ollama','model':'glm-5.3','input_limit':256000,'output_limit':128000}
    assert generation_limits(binding,128000,8000,structured=True)==(128000,128000)
    assert generation_limits({**binding,'catalog_output_limit':32000},128000,8000,structured=True)==(128000,32000)
    assert generation_limits({**binding,'shared_window':140000},128000,8000,structured=True)==(9952,128000)
    workspace={k:v for k,v in binding.items() if k!='output_limit'}
    assert generation_limits(workspace,128000,128000,structured=True,limits_version=1)==(128000,128000)
    assert generation_limits({**workspace,'catalog_output_limit':16000},128000,128000,structured=True,limits_version=1)==(128000,16000)
    # An old unspecialized route continues to use its previous conservative cap.
    assert generation_limits({'provider':'openai','model':'old','output_limit':32000},64000,8000)[1]==16000


def test_ollama_deepseek_inherits_workspace_limits_without_losing_legacy_default():
    binding = {'provider': 'ollama', 'model': 'deepseek-v4-pro', 'input_limit': 128000}
    assert generation_limits(binding, 64000, 8000, structured=True) == (64000, 32000)
    assert generation_limits(binding, 128000, 128000, structured=True, limits_version=2) == (128000, 128000)


def test_ollama_wire_receives_explicit_128k_with_no_google(monkeypatch):
    import json
    import httpx
    from types import SimpleNamespace
    from bookfactory import jobs
    from test_ollama import adapter
    sent=[]
    def fake(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200,json={'model':'glm-5.3-flash','id':'test','choices':[{'message':{'content':'{\"facts\": []}'},'finish_reason':'stop'}]})
    api=adapter(fake)
    monkeypatch.setattr(jobs,'adapter',lambda _:api)
    binding={'provider':'ollama','model':'glm-5.3-flash','family':'chatCompletions',
             'input_limit':128000,'reasoning_effort':'high','extraction_output_default':128000}
    jobs.call(binding,SimpleNamespace(provider='ollama'),'extractor',{'text':'Текст.'},'',[])
    assert sent[0]['max_tokens']==128000 and sent[0]['reasoning_effort']=='high'


def test_specialist_context_ceiling_changes_only_for_new_explicit_limit():
    from bookfactory.capabilities import explicit_context_limit
    assert explicit_context_limit({}) == 64000
    assert explicit_context_limit({'output_limit':64000}) == 64000
    assert explicit_context_limit({'output_limit':128000}) == 128000
    binding={'input_limit':90000,'output_limit':128000,'catalog_output_limit':32000}
    assert generation_limits(binding,explicit_context_limit(binding),8000)==(90000,32000)


def test_modern_openai_models_without_catalog_input_limit_use_128k_floor():
    cap, output = generation_limits(
        {'provider': 'openai', 'model': 'gpt-6.2-sol', 'input_limit': None, 'output_limit': 32000},
        128000,
        8000,
        structured=True,
    )
    assert cap == 128000 and output == 16000
    # Explicit lower input_limit and legacy/non-chat OpenAI models remain conservatively capped.
    assert generation_limits({'provider': 'openai', 'model': 'gpt-6.2-sol', 'input_limit': None, 'output_limit': 32000}, 1048576, 8000, structured=True)[0] == 400000
    assert generation_limits({'provider': 'deepseek', 'model': 'deepseek-flash', 'input_limit': 1048576, 'output_limit': 32000}, 1048576, 8000, structured=True)[0] == 1048576
    assert generation_limits({'provider': 'openai', 'model': 'gpt-6.2-sol', 'input_limit': 32000}, 128000, 8000)[0] == 32000
    assert generation_limits({'provider': 'openai', 'model': 'gpt-3.5-turbo', 'input_limit': None}, 128000, 8000)[0] == 16000

