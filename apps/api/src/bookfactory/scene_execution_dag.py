"""Frozen scene execution plan. Individual stages also verify their evidence."""
from . import lqe_specialists

VERSION = 'scene-execution-dag-v3'
V2 = 'scene-execution-dag-v2'
V1 = 'scene-execution-dag-v1'
EDGE_VERSIONS = {V2, VERSION}
LOCAL = 'scene_local_preflight'


def nodes_for(sequence,version):
    nodes=[]
    for index, role in enumerate(sequence):
        transition = ('current_local_preflight' if role == 'extractor' else 'legacy_guard')
        if version in EDGE_VERSIONS:
            previous=sequence[index-1] if index else None
            transition = ('source_current' if index == 0 else
                          'current_local_preflight' if role == 'extractor' else
                          'regression_pass_revision_current' if role == LOCAL and previous in {'regression_previous','regression_original'} else
                          'writer_revision_current' if role == LOCAL and previous == 'writer' else
                          'editor_pending' if role == 'regression_previous' else
                          'regression_pending' if role == 'regression_original' else
                          'accepted_extraction_current' if role == 'continuity_reviewer' else
                          'continuity_result_current' if role == 'style_reviewer' else
                          'quality_verifier_current' if role == 'editor' else
                          'quality_result_current' if role == 'quality_verifier' else
                          'stage_result_current')
        nodes.append({'id':f'{index}:{role}', 'role':role,
                      'requires':[] if index == 0 else [f'{index-1}:{sequence[index-1]}'],
                      'transition':transition})
    return nodes


def edit_review_roles(bindings):
    return [LOCAL, 'extractor', 'continuity_reviewer', 'style_reviewer',
            *lqe_specialists.passes(bindings), 'quality', 'quality_verifier']


def _plan(kind, sequence, bindings, version):
    nodes = nodes_for(sequence, version)
    result = {'version': version, 'kind': kind, 'nodes': nodes}
    if version != VERSION:
        return result
    result['terminal'] = {
        'id': 'final_validate',
        'requires': [nodes[-1]['id']],
        'transition': 'current_style_result' if kind == 'review' else 'current_independent_quality_result',
    }
    result['edit_branch'] = None
    if kind == 'write':
        result['edit_branch'] = {
            'entry': 'quality_verifier',
            'condition': 'grounded_findings_and_budget',
            'stages': ['editor', 'regression_previous'],
            'optional': 'regression_original',
            'retry_condition': 'regression_pass_revision_current',
            'retry_stages': edit_review_roles(bindings),
        }
    return result


def compile_graph(kind, routing, version=VERSION):
    if kind not in {'review', 'write'} or not isinstance(routing,dict):
        raise ValueError('Unsupported graph kind')
    sequence = routing.get('sequence')
    bindings = routing.get('bindings')
    if not isinstance(sequence,list) or not isinstance(bindings,dict):
        raise ValueError('Missing graph routing')
    review = [LOCAL, 'extractor', 'continuity_reviewer', 'style_reviewer']
    if kind == 'review':
        expected = review
    else:
        expected = ([ 'writer' ] if sequence and sequence[0] == 'writer' else []) + review
        if routing.get('specialists'):
            expected += lqe_specialists.passes(bindings)
        expected += ['quality','quality_verifier']
    if sequence != expected:
        raise ValueError('Unsupported graph sequence')
    if version not in {V1, V2, VERSION}:
        raise ValueError('Unknown graph version')
    return _plan(kind, sequence, bindings, version)


def valid_frozen_graph(graph, kind, routing):
    try:
        return graph == compile_graph(kind,routing,graph.get('version'))
    except (ValueError,TypeError,KeyError,AttributeError):
        return False


def extraction_transition(db, run, graph):
    """Return allow/wait/stop; never infer permission from an unknown result."""
    try:
        index=run.stage
        sequence=run.routing['sequence']
        nodes=graph['nodes']
        if (graph.get('version') not in {V1, V2, VERSION} or type(index) is not int or index < 1
            or index >= len(nodes) or index >= len(sequence)
            or nodes[index] != {'id':f'{index}:extractor','role':'extractor',
                'requires':[f'{index-1}:{LOCAL}'],'transition':'current_local_preflight'}
            or sequence[index-1:index+1] != [LOCAL,'extractor']):
            return 'stop'
        from .scene_pipeline_preflight import extraction_allowed
        result=extraction_allowed(db,run)
        if result is True: return 'allow'
        if result is None: return 'wait'
        return 'stop'
    except (ValueError,TypeError,KeyError,IndexError,AttributeError):
        return 'stop'


def active_graph(graph,kind,initial,routing):
    """Expand an allowed edit branch into unique per-iteration DAG nodes."""
    from .scene_pipeline_intent import valid_stage_extensions
    if (not valid_frozen_graph(graph,kind,initial) or graph.get('version') not in EDGE_VERSIONS
        or not valid_stage_extensions(initial,routing,kind)):
        raise ValueError('Unsupported graph expansion')
    return _plan(kind, routing['sequence'], initial['bindings'], graph['version'])


def _unknown_outcome(records):
    return any(record.get('status') == 'unknown_remote_outcome' or record.get('error') == 'unknown_remote_outcome'
               for record in records)


def transition(db,run,graph):
    """Check a graph edge; additional provider/provenance guards still apply."""
    from . import literature
    from .scene_resume import known_origin_history
    try:
        index=run.stage
        nodes=graph['nodes']; sequence=run.routing['sequence']
        if (graph.get('version') not in EDGE_VERSIONS or type(index) is not int
            or not 0 <= index < len(nodes) or len(nodes) != len(sequence)
            or nodes != nodes_for(sequence,graph['version'])):
            return 'stop'
        if graph['version'] == VERSION and not known_origin_history(run):
            return 'stop'
        if index == 0:
            return 'allow' if nodes[0]['transition']=='source_current' else 'stop'
        attempts=[s for s in run.steps if isinstance(s,dict) and s.get('stage_index')==index-1]
        if _unknown_outcome(attempts):
            return 'stop'
        previous=[s for s in attempts if s.get('status') in {'succeeded','reused'}]
        if len(previous)!=1 or previous[0].get('role')!=sequence[index-1]: return 'stop'
        record=previous[0]; condition=nodes[index]['transition']
        if condition=='current_local_preflight':
            return extraction_transition(db,run,graph)
        if condition in {'writer_revision_current','regression_pass_revision_current'}:
            if record.get('result_revision_id') != run.source.get('scene_revision_id'): return 'stop'
            if condition=='regression_pass_revision_current':
                result=record.get('regression')
                if not isinstance(result,dict) or result.get('status')!='PASS': return 'stop'
            return 'allow'
        if (record.get('source_manifest_hash') != literature.manifest_hash(run.source)
            or record.get('revision_id') != run.source.get('scene_revision_id')): return 'stop'
        if (record.get('role') in {'continuity_reviewer','style_reviewer'}
            and (not isinstance(record.get('validation_id'),str) or not record['validation_id'])): return 'stop'
        if condition in {'editor_pending','regression_pending'}:
            result=record.get('regression')
            if not isinstance(result,dict) or result.get('status')!='PENDING': return 'stop'
        elif condition == 'accepted_extraction_current':
            result=record.get('extraction')
            if not isinstance(result,dict) or not isinstance(result.get('rejected'),list) or result['rejected']: return 'stop'
        elif condition == 'continuity_result_current':
            if not isinstance(record.get('validation_id'),str) or not record['validation_id']: return 'stop'
        elif condition == 'quality_result_current':
            if not isinstance(record.get('quality'),dict): return 'stop'
        elif condition == 'quality_verifier_current':
            if not isinstance(record.get('verification_quality'),dict): return 'stop'
        return 'allow'
    except (ValueError,TypeError,KeyError,IndexError,AttributeError):
        return 'stop'


def terminal_allowed(run, intent):
    """Check the materialized prefix before entering the local gate or editing."""
    from . import literature, scene_pipeline_intent
    from .scene_resume import known_origin_history
    try:
        frozen = intent.get('execution_graph')
        if frozen is None or frozen.get('version') in {V1, V2}:
            return True  # Historic runs retain their terminal contract.
        graph = active_graph(frozen, run.kind, intent['initial_routing'], run.routing)
        if not scene_pipeline_intent.valid_stage_cursor(run, intent['initial_routing'], at_end=True):
            return False
        terminal = graph['terminal']
        sequence = run.routing['sequence']
        predecessor_role = 'style_reviewer' if run.kind == 'review' else 'quality_verifier'
        predecessor_index = len(sequence) - 1
        if terminal['requires'] != [f'{predecessor_index}:{predecessor_role}']:
            return False
        if not known_origin_history(run):
            return False
        predecessor = next(step for step in run.steps if step.get('stage_index') == predecessor_index
                           and step['status'] in {'succeeded', 'reused'})
        return (predecessor.get('revision_id') == run.source['scene_revision_id']
                and predecessor.get('source_manifest_hash') == literature.manifest_hash(run.source)
                and bool(predecessor.get('validation_id') if run.kind == 'review'
                         else isinstance(predecessor.get('verification_quality'), dict)))
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, StopIteration):
        return False
