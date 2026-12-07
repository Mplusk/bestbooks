"""Negative tests: incomplete synthetic history never grants evidence."""
import copy
import json
from types import SimpleNamespace

import pytest
from bookfactory import literature, portable_lqe_resume
from bookfactory.lqe_resume_link import LqeResumeLink
from bookfactory import jobs
from test_private_workspace import P, login, site  # noqa:F401


def link():
    snapshot={'method':'lqe-quality-prefix-link-v1','project_id':'p','scene_id':'s','origin_run_id':'old',
              'run_id':'new','target_stage':5,'source':{'scene_revision_id':'rev'},'routing':{},'prefix':[],
              'origin_fence':5,'evidence':[],'origin_intent':{},'local_checkpoint':None}
    return {'id':'link','project_id':'p','scene_id':'s','origin_run_id':'old','run_id':'new','target_stage':5,
            'snapshot':snapshot,'snapshot_hash':literature.manifest_hash(snapshot)}


def test_json_round_trip_preserves_data_but_missing_intents_fail_closed():
    value=link(); restored=json.loads(json.dumps(value))
    assert restored==value
    with pytest.raises(ValueError,match='оба намерения'):
        portable_lqe_resume.verify(restored,'p',{'rev':SimpleNamespace()},[])


@pytest.mark.parametrize('change', ['source','origin','continuation','stage','digest'])
def test_tampering_is_rejected(change):
    value=copy.deepcopy(link())
    if change=='source': value['snapshot']['source']['scene_revision_id']='other'
    if change=='origin': value['origin_run_id']='different'
    if change=='continuation': value['run_id']='old'
    if change=='stage': value['target_stage']=4
    if change=='digest': value['snapshot_hash']='bad'
    with pytest.raises(ValueError):
        portable_lqe_resume.verify(value,'p',{'rev':SimpleNamespace()},[])


def test_export_refuses_incomplete_cross_run_evidence(site):
    client,mailbox,factory=site
    login(client,mailbox)
    project=client.post(P+'/projects',json={'title':'Мир'}).json()['id']
    book=client.post(P+f'/projects/{project}/books',json={'title':'Книга'}).json()['id']
    scene=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Сцена','text':'Текст.'}).json()['id']
    snapshot=link()['snapshot']
    snapshot={**snapshot,'project_id':project,'scene_id':scene}
    with factory.begin() as db:
        for rid in ('old','new'):
            db.add(jobs.Run(id=rid,project_id=project,scene_id=scene,kind='write',body_hash='test',
                            status='cancelled',source={},routing={},steps=[]))
        db.flush()
        db.add(LqeResumeLink(id='link',project_id=project,scene_id=scene,origin_run_id='old',run_id='new',
            target_stage=5,snapshot=snapshot,snapshot_hash=literature.manifest_hash(snapshot)))
    for query in ('','?include_evidence=true'):
        assert client.get(P+f'/projects/{project}/archive-export'+query).status_code==409


@pytest.mark.parametrize('collision',['id','origin_run_id','run_id'])
def test_archived_link_ownership_is_unique(collision):
    first=link(); second=copy.deepcopy(first)
    second.update(id='another-link',origin_run_id='another-origin',run_id='another-target')
    second[collision]=first[collision]
    def row(value):
        return SimpleNamespace(kind='lqe_resume_link',data={'archived_lqe_resume_link':value})
    portable_lqe_resume.unique_links([row(first)])
    with pytest.raises(ValueError,match='Повторная'):
        portable_lqe_resume.unique_links([row(first),row(second)])


@pytest.mark.parametrize('position',range(5))
@pytest.mark.parametrize('original,replacement',[(None,'accepted'),('accepted',None),('first','second')])
def test_accepted_head_must_match_every_origin_and_continuation(position,original,replacement):
    starts=[{'accepted_revision_id':original} for _ in range(5)]
    portable_lqe_resume.same_accepted_revision(starts)
    starts[position]['accepted_revision_id']=replacement
    with pytest.raises(ValueError,match='изменилась'):
        portable_lqe_resume.same_accepted_revision(starts)


@pytest.mark.parametrize('bad',[[],[{}]*5,[{'accepted_revision_id':''}]*5,[{'accepted_revision_id':1}]*5])
def test_accepted_head_requires_complete_well_typed_evidence(bad):
    with pytest.raises(ValueError):
        portable_lqe_resume.same_accepted_revision(bad)
