"""Inert original request evidence; imports never recreate an executable Run."""
import copy
from . import literature, scene_pipeline_intent
from .archive_evidence import check_sensitive


def capture(db,row,run,revision):
    if not run or not scene_pipeline_intent.valid(db,run,row):
        raise ValueError('Не подтверждён снимок конвейера')
    bundle={'method':'scene-pipeline-intent-history-v1','id':row.id,'project_id':row.project_id,
            'run_id':row.run_id,'intent':copy.deepcopy(row.intent),'intent_hash':row.intent_hash,
            'run_status':run.status,'run_error':run.error}
    ancestry=bundle['intent'].get('editor_ancestry')
    revisions=None
    if ancestry is not None:
        from . import editor_ancestry
        current=editor_ancestry.capture(db,row.project_id,run.scene_id,ancestry.get('head_id'))
        if 'baseline_text' not in ancestry:
            current.pop('baseline_text')
        if current!=ancestry:
            raise ValueError('Изменилась редакторская история')
        ids={item['id'] for item in ancestry['revisions']}
        parent=ancestry['revisions'][-1].get('parent_id')
        if parent: ids.add(parent)
        revisions={ident:db.get(literature.Revision,ident) for ident in ids}
    verify(bundle,row.project_id,revision,revisions=revisions)
    return bundle


def verify(bundle,project_id,revision,*,revisions=None):
    fields={'method','id','project_id','run_id','intent','intent_hash','run_status','run_error'}
    if (not isinstance(bundle,dict) or set(bundle) != fields or bundle.get('method') != 'scene-pipeline-intent-history-v1'
        or bundle.get('project_id') != project_id or not isinstance(bundle.get('id'),str)
        or not isinstance(bundle.get('run_id'),str) or not isinstance(bundle.get('intent'),dict)):
        raise ValueError('Повреждена история конвейера')
    check_sensitive(bundle)
    value=bundle['intent']; source=value.get('initial_source'); routing=value.get('initial_routing')
    if (value.get('method') != scene_pipeline_intent.METHOD or value.get('project_id') != project_id
        or value.get('run_id') != bundle['run_id'] or literature.manifest_hash(value) != bundle['intent_hash']
        or not isinstance(source,dict) or not isinstance(routing,dict) or value.get('source_hash') != literature.manifest_hash(source)
        or value.get('routing_hash') != literature.manifest_hash(routing) or routing.get('scene_pipeline') != scene_pipeline_intent.METHOD
        or not scene_pipeline_intent.non_google_routes(routing) or source.get('project_id') != project_id
        or source.get('scene_id') != value.get('scene_id') or not revision or revision.id != source.get('scene_revision_id')
        or revision.scene_id != source.get('scene_id') or revision.text != source.get('text')
        or revision.sha256 != literature.digest(revision.text) or not isinstance(bundle['run_status'],str)
        or (bundle['run_error'] is not None and not isinstance(bundle['run_error'],str))):
        raise ValueError('История конвейера не соответствует источнику')
    graph=value.get('execution_graph')
    if graph is not None:
        from . import scene_execution_dag
        if not isinstance(graph,dict) or not scene_execution_dag.valid_frozen_graph(graph,graph.get('kind'),routing):
            raise ValueError('История содержит неизвестный граф конвейера')
    branch=value.get('branch_ancestry')
    ancestry=value.get('editor_ancestry')
    if ancestry is not None:
        from . import editor_ancestry, scene_editor_resume
        if (not isinstance(ancestry,dict) or ancestry.get('project_id')!=project_id
            or ancestry.get('scene_id')!=value.get('scene_id') or ancestry.get('head_id')!=revision.id
            or routing.get('editor_regression_guard_method')!=scene_editor_resume.GUARD_METHOD):
            raise ValueError('Редакторская история не связана с запуском')
        editor_ancestry.verify_archive(ancestry,revisions)
    if source.get('branch_id') is not None:
        from .scene_branch_contract import METHOD as BRANCH_METHOD
        if (not isinstance(branch,dict) or branch.get('method')!=BRANCH_METHOD
            or routing.get('scene_branch_pipeline')!=BRANCH_METHOD or branch.get('project_id')!=project_id
            or branch.get('scene_id')!=revision.scene_id or branch.get('branch_id')!=source['branch_id']
            or branch.get('initial_revision_id')!=revision.id):
            raise ValueError('История конвейера не связана с веткой')
    elif branch is not None or routing.get('scene_branch_pipeline') is not None:
        raise ValueError('История основной ветки содержит контракт другой ветки')
    return True
