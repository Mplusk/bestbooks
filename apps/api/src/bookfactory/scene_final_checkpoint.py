"""Immutable local final result, informational only and never publication authority."""
import copy
from fastapi.encoders import jsonable_encoder
from . import literature, scene_pipeline_preflight

METHOD='scene-final-checkpoint-v1'


def build(run, report, revision, validation):
    if (not isinstance(run.routing,dict) or not isinstance(run.routing.get('sequence'),list)
        or type(run.stage) is not int or run.stage!=len(run.routing['sequence'])
        or not isinstance(run.source,dict) or not isinstance(report,dict)
        or not revision or revision.id!=run.source.get('scene_revision_id')
        or revision.scene_id!=run.scene_id or revision.text!=run.source.get('text')
        or revision.sha256!=literature.digest(revision.text)
        or not validation or validation.id!=report.get('id')
        or validation.project_id!=run.project_id or validation.scene_id!=run.scene_id
        or validation.revision_id!=revision.id
        or jsonable_encoder(literature.validation_json(validation))!=jsonable_encoder(report)):
        raise ValueError('Final validation is not bound to the current revision')
    return {'method':METHOD,'stage_index':run.stage,'project_id':run.project_id,'scene_id':run.scene_id,
            'run_id':run.id,'revision_id':revision.id,'source_snapshot':copy.deepcopy(run.source),
            'source_hash':literature.manifest_hash(run.source),'result':jsonable_encoder(report),'transport':'local'}


def capture(db,run,report):
    revision=db.get(literature.Revision,run.source.get('scene_revision_id'))
    validation=db.get(literature.Validation,report.get('id'))
    return scene_pipeline_preflight.checkpoint(db,run,build(run,report,revision,validation))
