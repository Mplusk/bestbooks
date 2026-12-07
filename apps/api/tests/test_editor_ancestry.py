"""Synthetic immutable revision chains; no provider calls."""
import copy
from types import SimpleNamespace

import pytest
from bookfactory import editor_ancestry, literature


def revision(ident,text,source,parent=None,scene='s'):
    return SimpleNamespace(id=ident,scene_id=scene,text=text,source=source,parent_id=parent,
                           sha256=literature.digest(text))


class Database:
    def __init__(self,rows): self.rows=rows
    def get(self,model,ident):
        return SimpleNamespace(project_id='p') if model is literature.Scene and ident=='s' else self.rows.get(ident)


def test_ancestry_roundtrips_and_rejects_tampered_or_incomplete_revisions():
    rows={'r0':revision('r0','Исходный текст','manual'),
          'r1':revision('r1','Первая редакция','ai','r0'),
          'r2':revision('r2','Вторая редакция','reviewed_edit','r1')}
    value=editor_ancestry.capture(Database(rows),'p','s','r2')
    assert [r['id'] for r in value['revisions']]==['r2','r1','r0']
    assert value['baseline_id']=='r0' and editor_ancestry.verify_archive(value,rows)
    for bad in ('missing','text','parent','scene','source','baseline'):
        data=copy.deepcopy(value); archive=copy.deepcopy(rows)
        if bad=='missing': archive.pop('r1')
        if bad=='text': archive['r1'].text='Подмена'
        if bad=='parent': archive['r1'].parent_id=None
        if bad=='scene': archive['r1'].scene_id='other'
        if bad=='source': archive['r1'].source='manual'
        if bad=='baseline': data['baseline_id']='r1'
        with pytest.raises(ValueError): editor_ancestry.verify_archive(data,archive)
    cut=copy.deepcopy(value); cut['revisions'].pop(); cut['baseline_id']='r1'
    with pytest.raises(ValueError): editor_ancestry.verify_archive(cut,rows)


def test_empty_generation_parent_is_not_a_comparison_baseline():
    rows={'empty':revision('empty','','manual'), 'first':revision('first','Написанная сцена','ai','empty')}
    value=editor_ancestry.capture(Database(rows),'p','s','first')
    assert value['baseline_id']=='first' and len(value['revisions'])==1
    assert editor_ancestry.verify_archive(value,rows)
    with pytest.raises(ValueError): editor_ancestry.verify_archive(value,{'first':rows['first']})


def test_capture_rejects_cycles_bad_digest_and_foreign_scene():
    rows={'a':revision('a','Текст А','ai','b'), 'b':revision('b','Текст Б','ai','a')}
    with pytest.raises(ValueError): editor_ancestry.capture(Database(rows),'p','s','a')
    rows['b'].parent_id=None; rows['b'].sha256='corrupt'
    with pytest.raises(ValueError): editor_ancestry.capture(Database(rows),'p','s','a')
    rows['b'].sha256=literature.digest(rows['b'].text); rows['b'].scene_id='other'
    with pytest.raises(ValueError): editor_ancestry.capture(Database(rows),'p','s','a')
