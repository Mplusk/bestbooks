"""Synthetic byte budgets: these do not assert provider tokenization."""

from bookfactory.adapters import OllamaAdapter
from bookfactory.capabilities import generation_limits
from bookfactory.semantic_raw_receipt import input_budget


def test_separate_input_limit_is_not_reduced_by_output():
    binding={'input_limit':64000}
    result=input_budget(binding,64000,64000,64000,'system','payload',{})
    assert result['effective_input_cap']==64000 and result['within_limit']
    assert result['shared_window_state']=='unknown'
    assert result['reserved_output_tokens']==64000


def test_known_shared_window_reserves_output_exactly_once():
    binding={'input_limit':64000,'shared_window':32000,'output_limit':8000}
    cap,output=generation_limits(binding,64000,8000)
    result=input_budget(binding,cap,output,64000,'system','payload',{})
    assert cap==32000-8000-2048
    assert result['effective_input_cap']==cap and result['shared_window_state']=='known'
    assert result['reserved_output_tokens']==8000


def test_adapted_instruction_and_schema_count_against_budget():
    adapter=object.__new__(OllamaAdapter)
    schema={'type':'object','description':'x'*9000}
    internal='system'; wire=internal+adapter.schema_instruction(schema)
    result=input_budget({'input_limit':64000},10000,1000,64000,wire,'payload',schema)
    assert result['input_bound_bytes']>len(internal.encode())+len('payload'.encode())+9000
    assert not result['within_limit']
    # Schema already embedded in wire_system is counted once, not double-counted.
    assert result['input_bound_bytes']==len(wire.encode('utf-8'))+len('payload'.encode('utf-8'))+4096
