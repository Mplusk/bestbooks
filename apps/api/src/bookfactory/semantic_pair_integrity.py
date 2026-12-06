"""Deterministic integrity commitment for the frozen inputs of a comparison.

A hash detects changes to these fields; it does not authenticate a provider or
authorise reuse. Mutable lifecycle fields are intentionally not included.
"""
import hashlib
import hmac
import json

METHOD = 'semantic-pair-frozen-input-v1'
FIELDS = ('project_id','scene_id','body_hash','snapshot','routes','configuration')


def fingerprint_fields(project_id, scene_id, body_hash, snapshot, routes, configuration):
    if any(not isinstance(value,str) or not value for value in (project_id,scene_id,body_hash)):
        raise ValueError('Frozen comparison scope is invalid')
    if not all(isinstance(value,dict) for value in (snapshot,routes,configuration)):
        raise ValueError('Frozen comparison input is invalid')
    if snapshot.get('project_id')!=project_id or snapshot.get('scene_id')!=scene_id:
        raise ValueError('Frozen comparison scope does not match snapshot')
    if 'blind_label' in snapshot and snapshot['blind_label'] not in {'A','B'}:
        raise ValueError('Invalid blind orientation')
    material={'method':METHOD,'project_id':project_id,'scene_id':scene_id,'body_hash':body_hash,
              'snapshot':snapshot,'routes':routes,'configuration':configuration}
    try:
        encoded=json.dumps(material,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode('utf-8')
    except (TypeError,ValueError,UnicodeEncodeError) as exc:
        raise ValueError('Frozen comparison is not canonical JSON') from exc
    return hashlib.sha256(encoded).hexdigest()


def fingerprint(row):
    try:
        return fingerprint_fields(*(getattr(row,key) for key in FIELDS))
    except AttributeError as exc:
        raise ValueError('Frozen comparison is incomplete') from exc


def verify(row):
    """Raise if the persisted commitment does not match current fields."""
    saved=getattr(row,'snapshot_hash',None)
    actual=fingerprint(row)
    if not isinstance(saved,str) or not hmac.compare_digest(saved,actual):
        raise ValueError('Frozen comparison integrity check failed')
    return True
