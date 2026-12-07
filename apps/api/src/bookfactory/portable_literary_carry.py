"""Inert archive representation; hashes do not authenticate imported proofs."""
import copy
from . import literature
from .archive_evidence import check_sensitive

METHOD='literary-carry-record-v1'
FIELDS=('id','project_id','audit_id','new_canon_head_id','proof','proof_hash')


def verify(bundle, project_id):
    if not isinstance(bundle,dict) or set(bundle)!={'method',*FIELDS} or bundle.get('method')!=METHOD:
        raise ValueError('Повреждена история литературного переноса')
    if any(not isinstance(bundle.get(k),str) or not bundle[k] or len(bundle[k])>128
           for k in ('id','project_id','audit_id','new_canon_head_id')):
        raise ValueError('Повреждена область литературного переноса')
    proof=bundle.get('proof')
    pair=proof.get('semantic_pair') if isinstance(proof,dict) else None
    if (bundle['project_id']!=project_id or not isinstance(proof,dict)
        or proof.get('version')!='live-neighbor-literary-proof-v1'
        or proof.get('project_id')!=project_id or proof.get('audit_id')!=bundle['audit_id']
        or proof.get('new_canon_head_id')!=bundle['new_canon_head_id']
        or proof.get('can_reuse_checks') is not False
        or not isinstance(pair,dict) or set(pair)!={'task_id','snapshot_hash','result_hash'}
        or any(not isinstance(pair.get(k),str) or not pair[k] for k in pair)
        or literature.manifest_hash(proof)!=bundle.get('proof_hash')):
        raise ValueError('История литературного переноса не соответствует проекту')
    check_sensitive(bundle)
    return True


def capture(row):
    bundle={'method':METHOD,**{key:copy.deepcopy(getattr(row,key)) for key in FIELDS}}
    verify(bundle,row.project_id)
    return bundle
