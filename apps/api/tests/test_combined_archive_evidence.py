"""Both immutable evidence types survive export and ID remapping together."""
from bookfactory import literature  # noqa: F401  initialise archive routes in application order
from bookfactory.archive_full import remap_refs
from bookfactory.history import safe_data


def test_style_and_semantic_evidence_keep_original_references():
    values = {
        'style_confirmation': {'archived_style_confirmation': {'run_id': 'original', 'hash': 'style'}},
        'semantic_auto_carry': {'archived_semantic_auto_carry': {'run_id': 'original', 'hash': 'semantic'}},
    }
    copied = {kind: safe_data(kind, data, True) for kind, data in values.items()}
    assert copied == values
    assert remap_refs(copied, {'original': 'restored'}) == values
    assert all(safe_data(kind, data, False) == {} for kind, data in values.items())
