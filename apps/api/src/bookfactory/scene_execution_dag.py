"""Versioned execution graph for the frozen initial scene pipeline.

Only the local-preflight -> extractor transition is executed here. Other
nodes remain under their existing stage-specific guards until migrated.
"""
from . import lqe_specialists

VERSION = 'scene-execution-dag-v1'
LOCAL = 'scene_local_preflight'


def compile_graph(kind, routing):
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
    nodes=[]
    for index, role in enumerate(sequence):
        nodes.append({'id':f'{index}:{role}', 'role':role,
                      'requires':[] if index == 0 else [f'{index-1}:{sequence[index-1]}'],
                      'transition':'current_local_preflight' if role == 'extractor' else 'legacy_guard'})
    return {'version':VERSION, 'kind':kind, 'nodes':nodes}


def valid_frozen_graph(graph, kind, routing):
    try:
        return graph == compile_graph(kind,routing)
    except (ValueError,TypeError,KeyError,AttributeError):
        return False


def extraction_transition(db, run, graph):
    """Return allow/wait/stop; never infer permission from an unknown result."""
    try:
        index=run.stage
        sequence=run.routing['sequence']
        nodes=graph['nodes']
        if (graph.get('version') != VERSION or type(index) is not int or index < 1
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
