"""Bind historical style inputs to independently validated scene-stage records."""


def verify(entries,producers,run_id):
    if not isinstance(entries,list) or not isinstance(producers,list):
        raise ValueError('Missing producer journal')
    by_role={role:[s for s in producers if isinstance(s,dict) and s.get('role')==role]
             for role in ('writer','extractor','style_reviewer')}
    if len(producers)!=3 or any(len(rows)!=1 for rows in by_role.values()):
        raise ValueError('Ambiguous style producer journal')
    writer,extractor,style=(by_role[k][0] for k in ('writer','extractor','style_reviewer'))
    valid=[e for e in entries if isinstance(e,dict) and e.get('run_id')==run_id and isinstance(e.get('data'),dict)]
    matches=[e for e in valid if e.get('kind')=='extract_result' and e['data'].get('record')==extractor]
    expected_kind='style_candidate' if style.get('status')=='provisional' else 'review_result'
    reviews=[e for e in valid if e.get('kind')==expected_kind and e['data'].get('record')==style]
    transitions=[e for e in valid if e.get('kind')=='transition'
                 and e['data'].get('method') in {'scene-writer-transition-candidate-v1','scene-branch-writer-transition-candidate-v1'}
                 and e['data'].get('after_revision_id')==writer.get('result_revision_id')]
    if len(matches)!=1 or len(reviews)!=1 or len(transitions)!=1:
        raise ValueError('Missing exact producer results')
    transition=transitions[0]
    receipts=[e for e in valid if e.get('kind')=='receipt' and e.get('fence')==transition.get('fence')]
    plans=[e for e in valid if e.get('kind')=='plan' and e.get('fence')==transition.get('fence')]
    if len(receipts)!=1 or len(plans)!=1: raise ValueError('Missing writer receipt')
    raw=receipts[0]['data'].get('response'); plan=plans[0]['data']
    if (not isinstance(raw,dict) or plan.get('role')!='writer' or writer.get('role')!='writer'
        or writer.get('output')!=raw.get('raw_response')
        or any(writer.get(k)!=raw.get(k) for k in ('provider','model','actual_model','transport','response_id'))
        or writer.get('source_hash')!=plan.get('request_hash')
        or writer.get('prompt_sha256')!=plan.get('prompt_hash')
        or writer.get('schema_sha256')!=plan.get('schema_hash')):
        raise ValueError('Writer result does not match its saved receipt')
    if not transition['fence']<matches[0]['fence']<reviews[0]['fence']:
        raise ValueError('Producer results are out of order')
    return True
