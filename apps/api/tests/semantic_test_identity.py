"""Simulate identity guards only while preserving recorded transport=test."""
from bookfactory import literature

def permit_test_identities(monkeypatch):
    original_identity=literature.scene_step_identity
    original_distinct=literature.distinct_scene_reviewers
    def identity(run,role,step):
        if step.get('transport')!='test':
            return original_identity(run,role,step)
        value=original_identity(run,role,{**step,'transport':'provider'})
        return {**value,'transport':'test'} if value else None
    def distinct(first,second):
        # Test-only identity simulation; stored records are never rewritten.
        return original_distinct({**first,'transport':'provider'}, {**second,'transport':'provider'})
    monkeypatch.setattr(literature,'scene_step_identity',identity)
    monkeypatch.setattr(literature,'distinct_scene_reviewers',distinct)
