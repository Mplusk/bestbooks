"""Archive evidence identity must not depend on database row ordering."""
import copy
from bookfactory.portable_scene_stage import same_bundle


def test_bundle_matches_by_complete_unique_records_and_metadata():
    first={'id':'attempt','fence':2,'entries':[{'id':'one','kind':'start','data':{'value':1}},
                                                {'id':'two','kind':'receipt','data':{'value':2}}]}
    reordered=copy.deepcopy(first); reordered['entries'].reverse()
    assert same_bundle(first,reordered)
    changed=copy.deepcopy(reordered); changed['entries'][0]['data']['value']=3
    assert not same_bundle(first,changed)
    changed=copy.deepcopy(reordered); changed['fence']=3
    assert not same_bundle(first,changed)
    changed=copy.deepcopy(reordered); changed['entries'].append(changed['entries'][0])
    assert not same_bundle(first,changed)
