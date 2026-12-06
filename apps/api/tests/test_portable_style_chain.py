"""Synthetic chain checks; no external model or provider is called."""
import copy
import pytest
from bookfactory import portable_scene_stage as portable


def test_style_requires_exact_continuity_predecessor_and_independent_author(monkeypatch):
    monkeypatch.setattr(portable,'verify_continuity_after_writer',lambda *_: True)
    monkeypatch.setattr(portable,'_verify',lambda *_,**__: True)
    record={'role':'continuity_reviewer','status':'succeeded','output':{'summary':'ok'}}
    source={'scene_revision_id':'rev','text':'Сцена'}
    def entry(kind,data): return {'kind':kind,'data':data}
    first={'role':'continuity_reviewer','source':source,'stage_index':2,'accepted_revision_id':'old'}
    last={'role':'style_reviewer','source':source,'stage_index':3,'accepted_revision_id':'old',
          'predecessor_snapshot':[record]}
    continuity={'run_id':'r','project_id':'p','fence':2,'entries':[entry('start',first),entry('review_result',{'record':record})]}
    writer={'entries':[entry('receipt',{'response':{'actual_model':'author'}})]}
    bundle={'run_id':'r','project_id':'p','fence':3,'entries':[entry('start',last),
            entry('receipt',{'response':{'actual_model':'reviewer'}})]}
    assert portable.verify_style_after_writer(bundle,{},None,continuity,{},writer,None)
    for mutation in ('source','predecessor','same_model','fence'):
        altered=copy.deepcopy(bundle)
        if mutation=='source': altered['entries'][0]['data']['source']={'text':'подмена'}
        if mutation=='predecessor': altered['entries'][0]['data']['predecessor_snapshot']=[]
        if mutation=='same_model': altered['entries'][1]['data']['response']['actual_model']='author'
        if mutation=='fence': altered['fence']=2
        with pytest.raises(ValueError):
            portable.verify_style_after_writer(altered,{},None,continuity,{},writer,None)


def test_style_rejects_missing_continuity_result(monkeypatch):
    monkeypatch.setattr(portable,'verify_continuity_after_writer',lambda *_: True)
    with pytest.raises(ValueError,match='зависимости'):
        portable.verify_style_after_writer({'entries':[]},{},None,{'entries':[]},{},{},None)
