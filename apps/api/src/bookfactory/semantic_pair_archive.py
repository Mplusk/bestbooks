"""Validate an inert archival snapshot; never restore an executable task."""
import copy
from types import SimpleNamespace

from . import literature, lqe_regression, semantic_pair_runner
from .semantic_diff_evidence import build_source

METHOD = 'semantic-pair-archive-v1'
FIELDS = ('id','project_id','scene_id','status','snapshot','routes','configuration','attempts','result','error','created_at')


def capture(row):
    package={'method':METHOD, **{key:copy.deepcopy(getattr(row,key)) for key in FIELDS}}
    verify_package(package)
    return package


def verify_package(data):
    """Reject corrupt local evidence; hashes do not authenticate its sender."""
    def reject(): raise ValueError('Повреждён архив семантического сравнения')
    if not isinstance(data,dict) or set(data)!={'method',*FIELDS} or data.get('method')!=METHOD: reject()
    if any(not isinstance(data.get(k),str) or not data[k] or len(data[k])>128 for k in ('id','project_id','scene_id')): reject()
    if data['status'] not in {'queued','running','succeeded','failed','unknown_remote_outcome'}: reject()
    if type(data['created_at']) is not int or data['created_at']<0: reject()
    if data['error'] is not None and (not isinstance(data['error'],str) or len(data['error'])>160): reject()
    source,routes,config,attempts,result=(data[k] for k in ('snapshot','routes','configuration','attempts','result'))
    if not isinstance(source,dict) or not isinstance(routes,dict) or set(routes)!={'continuity_reviewer','style_reviewer'} or not isinstance(config,dict): reject()
    try:
        before=SimpleNamespace(id=source['before_revision_id'],scene_id=data['scene_id'],text=source['before_text'],
                               parent_id=None,sha256=source['before_sha256'])
        after=SimpleNamespace(id=source['after_revision_id'],scene_id=data['scene_id'],text=source['after_text'],
                              parent_id=before.id if before.id!=source['after_revision_id'] else None,sha256=source['after_sha256'])
        rebuilt=build_source(data['project_id'],data['scene_id'],source['branch_id'],before,after,after.id,source['context'])
        if rebuilt!=source: reject()
        model_context=source['context'].get('semantic_model_context',{})
        if not isinstance(model_context,dict): reject()
        pair=lqe_regression.blind_pair(before.text,after.text,[],model_context,'B')
        hashes=semantic_pair_runner._manifest(pair,config)
    except (ValueError,KeyError,TypeError,AttributeError,UnicodeError): reject()
    if not isinstance(attempts,list) or len(attempts)>2: reject()
    roles=('continuity_reviewer','style_reviewer')
    identities=[]
    for index,item in enumerate(attempts):
        if not isinstance(item,dict) or item.get('state') not in {'reserved','completed'}: reject()
        if set(item)!=({'state','plan'} if item['state']=='reserved' else {'state','plan','record','comparison'}): reject()
        if item['state']=='reserved' and index!=len(attempts)-1: reject()
        plan=item['plan']; binding=routes[roles[index]]
        if not isinstance(plan,dict) or not isinstance(binding,dict) or binding.get('provider') not in semantic_pair_runner.ALLOWED_PROVIDERS: reject()
        expected={'index':index,'source_manifest_hash':literature.manifest_hash(source),**hashes,
                  'route':binding,'method':'semantic-pair-advisory-v1'}
        if plan!=expected: reject()
        if item['state']=='completed':
            record=item['record']
            if not isinstance(record,dict) or record.get('role')!=semantic_pair_runner.ROLE or any(record.get(k)!=v for k,v in hashes.items()): reject()
            identity=literature.scene_step_identity(SimpleNamespace(routing={'bindings':{semantic_pair_runner.ROLE:binding}}),semantic_pair_runner.ROLE,record)
            if not identity: reject()
            assessment=lqe_regression.evaluate_pair(before.text,after.text,[],'B',record.get('output'),require_fix=False)
            if assessment.get('status')=='INCONCLUSIVE' or assessment!=item['comparison']: reject()
            identities.append(identity)
    if len(identities)==2 and not literature.distinct_scene_reviewers(*identities): reject()
    if data['status']=='succeeded':
        if len(identities)!=2 or not isinstance(result,dict): reject()
        expected={'method':'semantic-pair-advisory-v1','status':'needs_review','source':source,
                  'evidence':[{key:value for key,value in item.items() if key!='state'} for item in attempts],
                  'can_reuse_checks':False,'canonical':False}
        if result!=expected: reject()
    elif result is not None: reject()
    return True
