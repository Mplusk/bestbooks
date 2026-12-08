"""Validate an inert archival snapshot; never restore an executable task."""
import copy
from types import SimpleNamespace

from . import literature, lqe_regression, semantic_pair_runner
from .semantic_diff_evidence import build_source

METHOD = 'semantic-pair-archive-v1'
FIELDS = ('id','project_id','scene_id','status','snapshot','routes','configuration','attempts','result','error','created_at')


def capture(row):
    package={'method':METHOD, **{key:copy.deepcopy(getattr(row,key)) for key in FIELDS}}
    if hasattr(row,'snapshot_hash'):
        from .semantic_pair_integrity import verify
        verify(row)
        package.update(body_hash=row.body_hash,snapshot_hash=row.snapshot_hash)
    verify_package(package)
    return package


def verify_package(data):
    """Reject corrupt local evidence; hashes do not authenticate its sender."""
    def reject(): raise ValueError('Повреждён архив семантического сравнения')
    if (not isinstance(data,dict) or set(data) not in ({'method',*FIELDS}, {'method',*FIELDS,'body_hash','snapshot_hash'})
        or data.get('method')!=METHOD): reject()
    if any(not isinstance(data.get(k),str) or not data[k] or len(data[k])>128 for k in ('id','project_id','scene_id')): reject()
    if data['status'] not in {'queued','running','succeeded','failed','stale','unknown_remote_outcome'}: reject()
    if type(data['created_at']) is not int or data['created_at']<0: reject()
    if data['error'] is not None and (not isinstance(data['error'],str) or len(data['error'])>160): reject()
    source,routes,config,attempts,result=(data[k] for k in ('snapshot','routes','configuration','attempts','result'))
    if not isinstance(source,dict) or not isinstance(routes,dict) or set(routes)!={'continuity_reviewer','style_reviewer'} or not isinstance(config,dict): reject()
    if 'snapshot_hash' in data:
        from .semantic_pair_integrity import fingerprint_fields
        try:
            if fingerprint_fields(data['project_id'],data['scene_id'],data['body_hash'],source,routes,config)!=data['snapshot_hash']: reject()
        except (ValueError,TypeError,KeyError): reject()
    try:
        before=SimpleNamespace(id=source['before_revision_id'],scene_id=data['scene_id'],text=source['before_text'],
                               parent_id=None,sha256=source['before_sha256'])
        after=SimpleNamespace(id=source['after_revision_id'],scene_id=data['scene_id'],text=source['after_text'],
                              parent_id=before.id if before.id!=source['after_revision_id'] else None,sha256=source['after_sha256'])
        rebuilt=build_source(data['project_id'],data['scene_id'],source['branch_id'],before,after,after.id,source['context'])
        label=source.get('blind_label','B')
        if label not in {'A','B'}: reject()
        if 'blind_label' in source: rebuilt['blind_label']=label
        if 'source_guard_version' in source:
            if source['source_guard_version']!='semantic-source-guard-v1': reject()
            rebuilt['source_guard_version']=source['source_guard_version']
        fact_source=source.get('fact_review_source')
        if fact_source is not None:
            from .semantic_guard_bundle import verify as verify_bundle
            from .semantic_diff_guard import _selected, _fact_difference
            from .semantic_fact_review import build_source as build_fact_source
            bundles=source.get('fact_review_bundles')
            if not isinstance(bundles,list) or len(bundles)!=2: reject()
            for bundle,revision in zip(bundles,(before,after)):
                verify_bundle(bundle,data['project_id'],revision)
            extractors=[_selected(SimpleNamespace(source=b['source'],routing=b['routing'],steps=b['steps']),rev.id)['extractor']
                        for b,rev in zip(bundles,(before,after))]
            assessment={'method':'reviewed-semantic-impact-v1','status':'observed','can_reuse_checks':False,
                'before_revision_id':before.id,'after_revision_id':after.id,
                'before_revision_hash':before.sha256,'after_revision_hash':after.sha256,
                'before_report_id':bundles[0]['report']['id'],'after_report_id':bundles[1]['report']['id'],
                'before_run_id':bundles[0]['run_id'],'after_run_id':bundles[1]['run_id'],
                'before_extraction_hash':literature.manifest_hash(extractors[0]),
                'after_extraction_hash':literature.manifest_hash(extractors[1]),
                'fact_difference':_fact_difference(*extractors)}
            if build_fact_source(before,after,assessment)!=fact_source: reject()
            rebuilt.update(fact_review_source=fact_source,fact_review_bundles=bundles)
        if rebuilt!=source: reject()
        model_context=source['context'].get('semantic_model_context',{})
        if not isinstance(model_context,dict): reject()
        pair=lqe_regression.blind_pair(before.text,after.text,[],model_context,label)
        hashes=semantic_pair_runner._manifest(pair,config)
    except (ValueError,KeyError,TypeError,AttributeError,UnicodeError): reject()
    if not isinstance(attempts,list) or len(attempts)>2: reject()
    roles=('continuity_reviewer','style_reviewer')
    identities=[]; previous=None
    for index,item in enumerate(attempts):
        if not isinstance(item,dict) or item.get('state') not in {'reserved','not_sent','raw_received','raw_late','received','received_stale','received_late','completed'}: reject()
        fields=({'state','plan'} if item['state'] in {'reserved','not_sent'} else
                {'state','plan','raw','raw_hash'} if item['state'] in {'raw_received','raw_late'} else
                {'state','plan','record','record_hash'} if item['state'] in {'received','received_stale','received_late'} else
                {'state','plan','record','comparison'})
        if item['state'] not in {'raw_received','raw_late'} and ('raw' in item or 'raw_hash' in item):
            fields=fields|{'raw','raw_hash'}
        if 'wire' in item or 'wire_hash' in item:
            fields=fields|{'wire','wire_hash'}
        if 'delivery_fence' in item:
            fields=fields|{'delivery_fence'}
            if type(item['delivery_fence']) is not int or item['delivery_fence']<1: reject()
        elif item['state'] in {'received_late','raw_late','raw_received','not_sent'}: reject()
        if set(item)!=fields: reject()
        if item['state']!='completed' and index!=len(attempts)-1: reject()
        if item['state'] in {'received_late','raw_late'} and data['status']!='unknown_remote_outcome': reject()
        if item['state']=='not_sent' and (data['status']!='failed' or not isinstance(item.get('wire'),dict)
                                          or item['wire'].get('within_limit') is not False): reject()
        plan=item['plan']; binding=routes[roles[index]]
        if not isinstance(plan,dict) or not isinstance(binding,dict) or binding.get('provider') not in semantic_pair_runner.ALLOWED_PROVIDERS: reject()
        if fact_source is not None:
            request={'source':fact_source,'source_hash':literature.manifest_hash(fact_source),'prior_assessment':previous,
                     'reviewed_output_hash':literature.manifest_hash(previous) if previous is not None else None}
            hashes=semantic_pair_runner._fact_manifest(request)
        expected={'index':index,'source_manifest_hash':literature.manifest_hash(source),**hashes,
                  'route':binding,'method':'semantic-fact-advisory-v1' if fact_source is not None else 'semantic-pair-advisory-v1'}
        if plan!=expected: reject()
        if 'wire' in item:
            from .semantic_raw_receipt import verify_wire
            try: verify_wire(item['wire'],item['wire_hash'],plan)
            except (ValueError,TypeError,KeyError): reject()
        if 'raw' in item:
            from .semantic_raw_receipt import verify as verify_raw
            try: verify_raw(item['raw'],item['raw_hash'],plan,item.get('record'))
            except (ValueError,TypeError,KeyError): reject()
        if item['state'] in {'received','received_stale','received_late'}:
            if not isinstance(item['record'],dict) or item['record_hash']!=literature.manifest_hash(item['record']): reject()
        if item['state']=='completed':
            record=item['record']
            if (fact_source is not None and isinstance(record,dict) and record.get('transport')=='provider'
                and not {'raw','raw_hash','wire','wire_hash'}.issubset(item)): reject()
            if not isinstance(record,dict) or record.get('role')!=semantic_pair_runner.ROLE or any(record.get(k)!=v for k,v in hashes.items()): reject()
            identity=literature.scene_step_identity(SimpleNamespace(routing={'bindings':{semantic_pair_runner.ROLE:binding}}),semantic_pair_runner.ROLE,record)
            from .lqe_independent import model_name
            expected_model=model_name(binding.get('resolved_model') or binding.get('model'))
            if not identity or not expected_model or model_name(record.get('actual_model'))!=expected_model: reject()
            if fact_source is not None:
                from .semantic_fact_review import validate_output
                assessment=validate_output(fact_source,record.get('output'),previous)
                if assessment!=item['comparison']: reject()
                previous=assessment
            else:
                try:
                    assessment=semantic_pair_runner.evaluate_text_comparison(before.text,after.text,label,record.get('output'))
                except ValueError:
                    reject()
                if assessment!=item['comparison']: reject()
                if (assessment['status']=='INCONCLUSIVE' and record.get('transport')=='provider'
                    and not {'raw','raw_hash','wire','wire_hash'}.issubset(item)): reject()
            identities.append(identity)
    if len(identities)==2:
        if not literature.distinct_scene_reviewers(*identities): reject()
        if fact_source is not None:
            from .lqe_independent import model_name
            if model_name(identities[0].get('actual_model'))==model_name(identities[1].get('actual_model')): reject()
    if data['status']=='succeeded':
        if len(identities)!=2 or not isinstance(result,dict): reject()
        expected={'method':'semantic-fact-advisory-v1' if fact_source is not None else 'semantic-pair-advisory-v1','status':'needs_review','source':source,
                  'evidence':[{key:value for key,value in item.items() if key not in {'state','delivery_fence','raw','raw_hash','wire','wire_hash'}} for item in attempts],
                  'can_reuse_checks':False,'canonical':False}
        if fact_source is not None:
            expected['assessment']=semantic_pair_runner._fact_agreement(fact_source,attempts)
        if result!=expected: reject()
    elif result is not None: reject()
    return True
