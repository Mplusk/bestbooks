"""Versioned seven-phase *observational* contract, never a scheduler or cache.

This derives only from a run's stored sequence and recorded steps. A recorded
ordering is not proof of semantic dependency, completeness, validity, reuse,
or that an unrecorded stage ran. Hashes fingerprint this projection only.
"""
import hashlib
import json
import re
from collections import defaultdict, deque
from typing import Literal

from pydantic import BaseModel, ConfigDict

VERSION = 'bookfactory-shadow-dag-v1'
Phase = Literal['draft','deterministic','facts','canon','style','edit','final']
EdgeKind = Literal['recorded_sequence','recorded_after']
NodeState = Literal['recorded','unknown','running','waiting_retry','paused','queued','stopped','unknown_outcome','waiting']
_HEX = re.compile(r'^[0-9a-f]{64}$')
_ID = re.compile(r'^[a-zA-Z0-9._:/-]{1,120}$')


class PhaseContract(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    id: Phase
    name: str
    inputs: tuple[str, ...]
    outputs: tuple[str, ...]


PHASES = (
    PhaseContract(id='draft',name='Черновик',inputs=('revision','plan','style','visible_context','route'),outputs=('draft_revision','writer_response')),
    PhaseContract(id='deterministic',name='Локальные проверки',inputs=('revision','protected_spans','policy'),outputs=('local_observations',)),
    PhaseContract(id='facts',name='Извлечение фактов',inputs=('revision','context','route'),outputs=('proposals','citations','coverage')),
    PhaseContract(id='canon',name='Проверка канона',inputs=('revision','proposals','canon','pov','chronology'),outputs=('continuity_report','findings')),
    PhaseContract(id='style',name='Литературная проверка',inputs=('revision','style','voice_anchors','route'),outputs=('style_report','quality_reports','specialist_reports')),
    PhaseContract(id='edit',name='Редактура и сравнение',inputs=('revision','findings','protected_spans','edit_budget'),outputs=('candidate','regression_evidence','revised_revision')),
    PhaseContract(id='final',name='Итоговая проверка',inputs=('revision','current_evidence','triage'),outputs=('validation','author_decision')),
)


class StageManifest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    method: Literal['shadow-input-v1']
    run_id: str | None
    project_id: str | None
    scene_id: str | None
    stage_index: int | None
    role: str | None
    revision_id: str | None
    stage_version: None = None
    route_manifest_hash: None = None
    provider: str | None
    requested_model: str | None
    actual_model: str | None
    transport: Literal['provider','test','local','unknown']
    source_manifest_hash: str | None
    request_hash: str | None
    prompt_hash: str | None
    schema_hash: str | None


class Node(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str
    kind: Literal['sequence_stage','final_validation']
    phase: Phase | None
    role: str | None
    index: int | None
    iteration: int | None
    iteration_origin: Literal['recorded_revision_ids','unknown']
    revision_id: str | None
    state: NodeState
    record_count: int
    input_manifest: StageManifest
    input_manifest_hash: str
    output_hash: str | None
    manifest_complete: Literal[False] = False
    reusable: Literal[False] = False


class Edge(BaseModel):
    model_config = ConfigDict(extra='forbid')
    source: str
    target: str
    kind: EdgeKind


def canonical_hash(value):
    """Deterministic UTF-8 JSON, not authentication or a reuse key."""
    encoded=json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def validate_dag(nodes,edges):
    """Reject duplicates, dangling references and cycles, even if untrusted."""
    ids=[n.id for n in nodes]
    if len(set(ids))!=len(ids): raise ValueError('Duplicate node')
    known=set(ids); degree=dict.fromkeys(ids,0); adj=defaultdict(list); seen=set()
    for edge in edges:
        pair=(edge.source,edge.target,edge.kind)
        if edge.source not in known or edge.target not in known or edge.source==edge.target or pair in seen:
            raise ValueError('Invalid edge')
        seen.add(pair); adj[edge.source].append(edge.target); degree[edge.target]+=1
    ready=deque(sorted(key for key,value in degree.items() if not value)); count=0
    while ready:
        source=ready.popleft(); count+=1
        for target in adj[source]:
            degree[target]-=1
            if not degree[target]: ready.append(target)
    if count!=len(ids): raise ValueError('Graph cycle')


def _id(value):
    return value if isinstance(value,str) and _ID.fullmatch(value) else None


def _digest(value):
    return value if isinstance(value,str) and _HEX.fullmatch(value) else None


def _output_hash(record):
    if not isinstance(record,dict) or record.get('output') is None: return None
    try: return canonical_hash(record['output'])
    except (TypeError, ValueError, UnicodeEncodeError): return None


def build(run, described):
    """Project a stored run; no DB writes, model calls, reuse or source replay."""
    if not isinstance(described,dict) or not isinstance(run.steps,list): raise ValueError('Bad run')
    graph=described.get('execution_graph')
    if not isinstance(graph,dict) or not isinstance(graph.get('nodes'),list) or not isinstance(graph.get('edges'),list): raise ValueError('Bad graph')
    # A legacy fallback is merely today's template, not this run's history.
    sequence_recorded=described.get('sequence_source')=='recorded'
    raw_nodes=[n for n in graph['nodes'] if isinstance(n,dict) and (sequence_recorded or n.get('type')=='server_validation')]
    if len(raw_nodes)>400: raise ValueError('Too many nodes')
    stage_info={s['index']:s for s in described.get('stages',[]) if isinstance(s,dict) and type(s.get('index')) is int}
    indexed={}
    recorded_order=[]
    for step in run.steps:
        if isinstance(step,dict) and type(step.get('stage_index')) is int:
            indexed.setdefault(step['stage_index'],[]).append(step)
            recorded_order.append(step['stage_index'])
    chronological=all(a<=b for a,b in zip(recorded_order,recorded_order[1:]))
    nodes=[]; iterations={}; current_iteration=None
    for raw in raw_nodes:
        node_id=_id(raw.get('id')); index=raw.get('index'); kind=raw.get('type')
        if not node_id or kind not in {'stage','server_validation'}: raise ValueError('Bad node')
        records=[]; role=None
        if kind=='stage':
            if type(index) is not int or index not in stage_info: raise ValueError('Bad index')
            stage=stage_info[index]; role=stage.get('role'); records=indexed.get(index,[])
            # Mismatched history is not treated as this stage's evidence.
            if not role or any(s.get('role')!=role for s in records): records=[]
            record=records[-1] if records else None
        else:
            try: history_index=int(node_id.split(':',1)[1]); record=run.steps[history_index]
            except (ValueError,IndexError,TypeError): raise ValueError('Bad final node')
            if not isinstance(record,dict) or record.get('role')!='final_validate': raise ValueError('Bad final record')
            role='final_validate'; records=[record]
        revision=_id(record.get('revision_id')) if record else None
        if kind=='server_validation' and not revision and isinstance(record.get('output'),dict):
            revision=_id(record['output'].get('revision_id'))
        if chronological and kind=='stage' and index==0 and revision and current_iteration is None:
            iterations[revision]=0; current_iteration=0
        iteration=iterations.get(revision) if revision else None
        if kind=='stage' and record and iteration is not None and record.get('status')=='succeeded':
            result_revision=_id(record.get('result_revision_id'))
            if result_revision and result_revision!=revision and role in {'writer','regression_previous','regression_original'}:
                next_iteration=iteration+(0 if role=='writer' else 1)
                if result_revision in iterations and iterations[result_revision]!=next_iteration: raise ValueError('Conflicting revision lineage')
                iterations[result_revision]=next_iteration
        phase=raw.get('phase')
        if phase not in {p.id for p in PHASES}: phase=None
        manifest={'method':'shadow-input-v1','run_id':_id(getattr(run,'id',None)),
                  'project_id':_id(getattr(run,'project_id',None)), 'scene_id':_id(getattr(run,'scene_id',None)),
                  'stage_index':index if kind=='stage' else None,'role':role,'revision_id':revision,
                  'stage_version':None, 'route_manifest_hash':None,
                  'provider':record.get('provider') if record and record.get('provider') in {'openai','deepseek','gigachat','ollama','gemini'} else None,
                  'requested_model':_id(record.get('model')) if record else None,
                  'actual_model':_id(record.get('actual_model')) if record else None,
                  'transport':record.get('transport') if record and record.get('transport') in {'provider','test','local'} else 'unknown',
                  'source_manifest_hash':_digest(record.get('source_manifest_hash')) if record else None,
                  'request_hash':_digest(record.get('source_hash')) if record else None,
                  'prompt_hash':_digest(record.get('prompt_sha256')) if record else None,
                  'schema_hash':_digest(record.get('schema_sha256')) if record else None}
        nodes.append(Node(id=node_id,kind='sequence_stage' if kind=='stage' else 'final_validation',phase=phase,
            role=role,index=index if kind=='stage' else None,iteration=iteration,
            iteration_origin='recorded_revision_ids' if iteration is not None else 'unknown',revision_id=revision,
            state=raw.get('state') if raw.get('state') in {'recorded','unknown','running','waiting_retry','paused','queued','stopped','unknown_outcome','waiting'} else 'unknown',
            record_count=len(records),input_manifest=manifest,input_manifest_hash=canonical_hash(manifest),output_hash=_output_hash(record)))
    ids={node.id for node in nodes}; edges=[]
    for edge in graph['edges']:
        if not isinstance(edge,dict) or not _id(edge.get('from')) or not _id(edge.get('to')):
            raise ValueError('Malformed edge')
        if edge.get('from') not in ids or edge.get('to') not in ids:
            if sequence_recorded: raise ValueError('Dangling edge')
            continue  # Edges of the discarded, hypothetical legacy template.
        if edge.get('kind') not in {'execution_order','recorded_after'}: raise ValueError('Unknown edge')
        edges.append(Edge(source=edge['from'],target=edge['to'],kind='recorded_sequence' if edge['kind']=='execution_order' else 'recorded_after'))
    validate_dag(nodes,edges)
    projected={'contract_version':VERSION,'run_id':_id(getattr(run,'id',None)),
        'sequence_source':described.get('sequence_source'),'phases':[p.model_dump(mode='json') for p in PHASES],
        'nodes':[n.model_dump(mode='json') for n in nodes],'edges':[e.model_dump(mode='json') for e in edges],
        'scheduler':False,'reuse_allowed':False,'future_branches_known':False,
        'limitations':['Это наблюдаемая последовательность, а не полный граф зависимостей или план будущих веток.',
            'Семь фаз — версия контракта; отсутствие узла не означает прохождение стадии.',
            'Хеши описывают доступные поля, не подтверждают полноту входов, происхождение или корректность результата.',
            'Этот граф не запускает этапы, не возобновляет задачи и не разрешает перенос проверок.']}
    return {**projected,'projection_hash':canonical_hash(projected)}
