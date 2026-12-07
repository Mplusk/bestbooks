"""Inert chapter-audit journal bundles, never usable as live attestations."""
import copy
from .archive_evidence import check_sensitive
from .literature import manifest_hash


def build(audit, plan, receipt):
    bundle={'version':1,'project_id':plan.project_id,'audit_id':plan.audit_id,'fence':plan.fence,
            'plan_id':plan.id,'plan':copy.deepcopy(plan.evidence),'plan_sha256':plan.evidence_sha256,
            'receipt':None if receipt is None else {'id':receipt.id,'project_id':receipt.project_id,
                'audit_id':receipt.audit_id,'fence':receipt.fence,'data':copy.deepcopy(receipt.evidence),
                'sha256':receipt.evidence_sha256}}
    if (audit.id != plan.audit_id or audit.project_id != plan.project_id
        or audit.manifest != plan.evidence.get('manifest')
        or (audit.binding if plan.evidence.get('phase') == 'primary' else audit.verification_binding) != plan.evidence.get('binding')):
        raise ValueError('Audit source does not match plan')
    verify(bundle, plan.project_id)
    return bundle


def verify(bundle, project_id):
    if not isinstance(bundle,dict) or set(bundle) != {'version','project_id','audit_id','fence','plan_id','plan','plan_sha256','receipt'}:
        raise ValueError('Invalid chapter audit bundle')
    p=bundle['plan']; r=bundle['receipt']
    if (bundle['version']!=1 or bundle['project_id']!=project_id
        or not isinstance(bundle['audit_id'],str) or not isinstance(bundle['plan_id'],str)
        or type(bundle['fence']) is not int or bundle['fence']<1 or not isinstance(p,dict)
        or bundle['plan_sha256']!=manifest_hash(p) or p.get('version')!=1
        or p.get('audit_id')!=bundle['audit_id'] or p.get('project_id')!=project_id
        or p.get('fence')!=bundle['fence'] or p.get('phase') not in {'primary','verification'}
        or p.get('transport') not in {'provider','test','unknown'} or not isinstance(p.get('manifest'),dict)
        or p['manifest'].get('project_id')!=project_id or not isinstance(p.get('binding'),dict)
        or not isinstance(p.get('instruction'),str) or not isinstance(p.get('payload'),str)
        or not isinstance(p.get('schema'),dict) or type(p.get('output_limit')) is not int):
        raise ValueError('Invalid chapter audit plan')
    if r is not None:
        if (not isinstance(r,dict) or set(r)!={'id','project_id','audit_id','fence','data','sha256'}
            or not isinstance(r['id'],str) or r['project_id']!=project_id or r['audit_id']!=bundle['audit_id']
            or r['fence']!=bundle['fence'] or not isinstance(r['data'],dict)
            or r['sha256']!=manifest_hash(r['data'])):
            raise ValueError('Invalid chapter audit receipt')
        d=r['data']
        if (d.get('version')!=1 or d.get('plan_id')!=bundle['plan_id']
            or d.get('plan_sha256')!=bundle['plan_sha256'] or d.get('transport')!=p['transport']
            or not isinstance(d.get('response_text'),str)
            or (d.get('actual_model') is not None and not isinstance(d.get('actual_model'),str))):
            raise ValueError('Audit receipt does not match plan')
    check_sensitive(bundle)
