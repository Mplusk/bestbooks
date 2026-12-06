"""Synthetic topology checks; model/portable provenance is verified separately."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from bookfactory.canon_fact_link import verify_archived_canon_chain


def scenario():
    def commit(identifier, parent, revision, report, scene='scene'):
        return SimpleNamespace(id=identifier,parent_id=parent,branch_id='main',scene_id=scene,
            revision_id=revision,validation_id=report,fact_ids=['fact'] if scene=='scene' else [],
            snapshot={'scene':{'accepted_revision_id':revision}})
    first=commit('k0',None,'r0','v0')
    middle=commit('k1','k0','r1','v1')
    last=commit('k2','k1','r2','v2')
    other=commit('k3','k2','r2','v3',scene='other')
    def link(before,after,report):
        return SimpleNamespace(scene_id='scene',before_revision_id=before,after_revision_id=after,
            after_report_id=report,evidence={'pairs':[{'fact_id':'fact'}]})
    return {item.id:item for item in (first,middle,last,other)}, [link('r0','r1','v1'),link('r1','r2','v2')], first, SimpleNamespace(canon_head_id='k3')


def test_archived_state_chain_keeps_same_fact_across_two_revisions():
    commits,links,origin,branch=scenario()
    assert verify_archived_canon_chain(commits,links,branch,'scene',origin,'fact')


@pytest.mark.parametrize('bad', ['missing_link','duplicate_link','wrong_fact','snapshot','revision','cycle','lost_origin'])
def test_archived_state_chain_fails_closed(bad):
    commits,links,origin,branch=scenario()
    if bad=='missing_link': links.pop()
    if bad=='duplicate_link': links.append(deepcopy(links[-1]))
    if bad=='wrong_fact': commits['k1'].fact_ids=[]
    if bad=='snapshot': commits['k3'].snapshot['scene']['accepted_revision_id']='r0'
    if bad=='revision': links[-1].before_revision_id='wrong'
    if bad=='cycle': commits['k1'].parent_id='k2'
    if bad=='lost_origin': commits.pop('k0')
    with pytest.raises(ValueError):
        verify_archived_canon_chain(commits,links,branch,'scene',origin,'fact')
