"""Advisory, versioned scene graph and conservative invalidation projection.

This is not a scheduler, a checkpoint, or permission to reuse prior results.
One editing pass is unrolled explicitly: a further pass needs a new graph.
"""
from collections import defaultdict, deque

from . import literature, semantic_pair_archive

VERSION = 'scene-impact-graph-v1'
NODES = (
    'writer', 'revision', 'preflight', 'extractor', 'fact_verifier', 'continuity', 'style',
    'specialists', 'quality', 'quality_verifier', 'editor', 'regression', 'edited_revision',
    'postedit_preflight', 'postedit_extractor', 'postedit_fact_verifier', 'postedit_continuity',
    'postedit_style', 'postedit_specialists', 'postedit_quality', 'postedit_quality_verifier', 'final_validation', 'chapter_audit',
    'publication_gate',
)
EDGES = (
    ('writer', 'revision'), ('revision', 'preflight'), ('preflight', 'extractor'),
    ('extractor', 'fact_verifier'), ('fact_verifier', 'continuity'),
    ('revision', 'style'), ('style', 'specialists'), ('specialists', 'quality'),
    ('continuity', 'quality'), ('quality', 'quality_verifier'), ('quality_verifier', 'final_validation'),
    ('quality_verifier', 'editor'), ('editor', 'regression'),
    ('regression', 'edited_revision'), ('edited_revision', 'postedit_preflight'),
    ('postedit_preflight', 'postedit_extractor'),
    ('postedit_extractor', 'postedit_fact_verifier'), ('postedit_fact_verifier', 'postedit_continuity'),
    ('edited_revision', 'postedit_style'), ('postedit_style', 'postedit_specialists'),
    ('postedit_specialists', 'postedit_quality'), ('postedit_continuity', 'postedit_quality'),
    ('postedit_quality', 'postedit_quality_verifier'), ('postedit_quality_verifier', 'final_validation'),
    ('revision', 'final_validation'), ('final_validation', 'chapter_audit'),
    ('chapter_audit', 'publication_gate'),
)


def graph():
    """Return a fresh immutable-by-convention specification, not run history."""
    nodes, edges = list(NODES), [list(edge) for edge in EDGES]
    if len(set(nodes)) != len(nodes):
        raise ValueError('Duplicate graph node')
    known, seen = set(nodes), set()
    adjacency, degree = defaultdict(list), dict.fromkeys(nodes, 0)
    for pair in edges:
        edge = tuple(pair)
        if len(edge) != 2 or edge in seen or any(x not in known for x in edge) or edge[0] == edge[1]:
            raise ValueError('Invalid graph edge')
        seen.add(edge); adjacency[edge[0]].append(edge[1]); degree[edge[1]] += 1
    ready = deque(node for node in nodes if degree[node] == 0)
    count = 0
    while ready:
        node = ready.popleft(); count += 1
        for successor in adjacency[node]:
            degree[successor] -= 1
            if not degree[successor]: ready.append(successor)
    if count != len(nodes): raise ValueError('Cyclic graph')
    contract = {'version': VERSION, 'nodes': nodes, 'edges': edges,
                'editing_passes': 1, 'executable': False}
    return {**contract, 'graph_hash': literature.manifest_hash(contract)}


def descendants(roots):
    contract = graph(); known = set(contract['nodes'])
    if not roots or any(root not in known for root in roots): raise ValueError('Unknown invalidation root')
    pending = list(roots); affected = set(roots)
    adjacency = defaultdict(list)
    for source, target in contract['edges']: adjacency[source].append(target)
    while pending:
        for successor in adjacency[pending.pop()]:
            if successor not in affected:
                affected.add(successor); pending.append(successor)
    return [node for node in contract['nodes'] if node in affected]


def plan(project_id, scene_id, before_revision_id, after_revision_id, package=None):
    """Project a revision change; corrupt, missing or inconclusive evidence is unknown.

    Verified archive structure alone does not establish current DB state or
    external authenticity. Imported/test evidence grants no execution authority.
    """
    if any(not isinstance(value, str) or not value for value in
           (project_id, scene_id, before_revision_id, after_revision_id)):
        raise ValueError('Missing source identity')
    impact, provenance = 'unconfirmed', 'none'
    if package is not None:
        try:
            semantic_pair_archive.verify_package(package)
            source = package['snapshot']; result = package['result']; attempts = package['attempts']
            if (package['status'] != 'succeeded' or package['project_id'] != project_id
                or package['scene_id'] != scene_id or source['before_revision_id'] != before_revision_id
                or source['after_revision_id'] != after_revision_id or not isinstance(result, dict)):
                raise ValueError('Evidence belongs to another change')
            fact_source = source['fact_review_source']
            assessment = result['assessment']; items = assessment['items']
            if (not isinstance(items, list) or not items or len(attempts) != 2
                or any(item['record']['transport'] != 'provider' for item in attempts)):
                raise ValueError('Unconfirmed or synthetic model responses')
            agreements = [item['agreement'] for item in items]
            if (fact_source['method'] == 'semantic-fact-no-difference-v1'
                and all(a == 'no_difference_supported_by_two_models' for a in agreements)):
                impact = 'no_difference_supported'
            elif (fact_source['method'] == 'semantic-fact-assessments-v1'
                  and all(a == 'supported_by_two_models' for a in agreements)):
                impact = 'confirmed_fact_changes'
            else:
                raise ValueError('Incomplete model agreement')
            provenance = 'verified_historical_package'
        except (ValueError, KeyError, TypeError, AttributeError, IndexError):
            impact, provenance = 'unconfirmed', 'unverified'
    # Even agreement on facts cannot certify tone, completeness, current
    # settings, or that a prior result applies to this changed revision.
    affected = descendants(['revision'])
    return {'version': VERSION, 'graph_hash': graph()['graph_hash'],
            'project_id': project_id, 'scene_id': scene_id,
            'before_revision_id': before_revision_id, 'after_revision_id': after_revision_id,
            'semantic_impact': impact, 'evidence': provenance,
            'stale_nodes': affected, 'can_reuse_checks': False, 'executable': False}
