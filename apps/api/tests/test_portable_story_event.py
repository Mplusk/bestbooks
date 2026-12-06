"""Portable evidence checks with synthetic provider traces."""
import copy
import hashlib
from sqlalchemy.orm import Session

import pytest

from test_story_event_review import evidence  # noqa: F401
from test_private_workspace import site  # noqa: F401
from bookfactory import archive_full, literature, portable_story_event, story_event_review
from bookfactory import jobs, semantic
from bookfactory.branches import BranchHead, CanonCommit, main_branch
from test_restore_original_ids import client_for, post_archive
from test_disclosure_archive_portability import _edit_zip


def test_original_ids_are_preserved_and_tampered_evidence_rejected(evidence):
    fact, actor, frame, source, selected, run = evidence
    fact.source_type = 'model_extraction'
    source = copy.deepcopy(source)
    source.setdefault("world", {})["frame"] = frame
    world = {'entities': [portable_story_event.fields(actor, portable_story_event.ACTOR_FIELDS)],
             'events': [], 'reading_manifest': {}}
    source['world']['source_hash'] = literature.manifest_hash(world)
    run.source = source
    for step in selected.values():
        step["source_manifest_hash"] = literature.manifest_hash(source)
    fact.start_offset, fact.end_offset = 0, len(fact.quote)
    run.routing['bindings']['extractor'] = {'provider': 'ollama', 'model': 'extractor'}
    extractor = {'role': 'extractor', 'status': 'succeeded', 'provider': 'ollama', 'model': 'extractor',
                 'actual_model': 'extractor', 'transport': 'provider', 'source_manifest_hash': literature.manifest_hash(source),
                 'target_revision_id': fact.source_revision_id, 'extraction': {'ids': [fact.id]}}
    _, _, marker = story_event_review.assess_story_event(fact, actor, frame, source, selected, run)
    assert marker
    extractor['output'] = {'facts': [{key: getattr(fact, key) for key in ('subject', 'predicate', 'value', 'quote', 'modality')}]}
    bundle = {"run_id": "run", "report_id": "report", "source": source, "routing": run.routing,
              "world_snapshot": world,
              "steps": [extractor, *selected.values(), {'role': 'final_validate', 'output': {'id': 'report',
                  'coverage': {'story_events': [marker], 'source_manifest_hash': literature.manifest_hash(source), 'story_event_run_id': 'run'}}}],
              "authors": [], "events": [{"fact": portable_story_event.fields(fact, portable_story_event.FACT_FIELDS),
                          "actor": portable_story_event.fields(actor, portable_story_event.ACTOR_FIELDS),
                          "evidence": marker}]}
    assert portable_story_event.verify(bundle, source["text"], [marker]) == [marker]
    # Replay an actor's frozen world state, including the uncertain and
    # contradictory cases, with every manifest rebound to the altered source.
    # Provider traces in this fixture are synthetic, not actual model calls.
    with_state = copy.deepcopy(bundle)
    status = {'id': 'status', 'project_id': source['project_id'], 'entity_id': actor.id,
              'predicate': 'status', 'value': 'жив', 'at': frame['at'],
              'reading_order': frame['reading_order'], 'layer': 'reality',
              'holder_id': None, 'source': 'fixture', 'basis_id': None, 'timing': None}
    with_state['world_snapshot']['events'] = [status]

    def rebind_world():
        with_state['source']['world']['source_hash'] = literature.manifest_hash(with_state['world_snapshot'])
        digest = literature.manifest_hash(with_state['source'])
        for step in with_state['steps']:
            if step['role'] != 'final_validate':
                step['source_manifest_hash'] = digest
        rebound = with_state['events'][0]['evidence']
        rebound['source_hash'] = digest
        final_coverage = with_state['steps'][-1]['output']['coverage']
        final_coverage['source_manifest_hash'] = digest
        final_coverage['story_events'] = [rebound]
        return rebound

    rebound = rebind_world()
    assert portable_story_event.verify(with_state, source['text'], [rebound]) == [rebound]
    status['value'] = 'мертв'
    rebound = rebind_world()
    with pytest.raises(ValueError, match='состояние участника'):
        portable_story_event.verify(with_state, source['text'], [rebound])
    status['value'] = 'жив'
    status['at'] = None
    rebound = rebind_world()
    with pytest.raises(ValueError, match='состояние участника'):
        portable_story_event.verify(with_state, source['text'], [rebound])
    remapped = archive_full.remap_refs({"archived_story_event_bundle": bundle,
                                       "scene_id": source["scene_id"]}, {source["scene_id"]: "new"})
    assert remapped["scene_id"] == "new"
    assert remapped["archived_story_event_bundle"] == bundle
    with pytest.raises(ValueError, match='автора'):
        portable_story_event.verify(bundle, source['text'], [marker], require_author=True)
    writer = {'role': 'writer', 'status': 'succeeded', 'provider': 'ollama', 'model': 'author',
              'actual_model': 'author', 'transport': 'provider', 'output': source['text'],
              'result_revision_id': source['scene_revision_id']}
    author = {'project_id': source['project_id'], 'scene_id': source['scene_id'],
              'routing': {'bindings': {'writer': {'provider': 'ollama', 'model': 'author'}}}, 'steps': [writer]}
    bundle['authors'] = [author]
    assert portable_story_event.verify(bundle, source['text'], [marker], require_author=True) == [marker]
    author['steps'][0]['output'] = 'Подменённый текст'
    with pytest.raises(ValueError, match='Ревизия'):
        portable_story_event.verify(bundle, source['text'], [marker], require_author=True)
    author['steps'][0]['output'] = source['text']
    author['steps'][0]['transport'] = 'test'
    with pytest.raises(ValueError, match='независимость'):
        portable_story_event.verify(bundle, source['text'], [marker], require_author=True)
    author['steps'][0]['transport'] = 'provider'
    editor = {'role': 'editor', 'status': 'succeeded', 'provider': 'ollama', 'model': 'editor',
              'actual_model': 'editor', 'transport': 'provider', 'candidate': source['text']}
    comparison = {'role': 'regression_original', 'status': 'succeeded',
                  'result_revision_id': source['scene_revision_id']}
    author['routing'] = {'bindings': {'editor': {'provider': 'ollama', 'model': 'editor'}}}
    author['steps'] = [editor, comparison]
    assert portable_story_event.verify(bundle, source['text'], [marker], require_author=True) == [marker]
    editor['candidate'] = 'Подменённый текст'
    with pytest.raises(ValueError, match='Ревизия'):
        portable_story_event.verify(bundle, source['text'], [marker], require_author=True)
    editor['candidate'] = source['text']
    for problem in ("quote", "model", "text"):
        altered = copy.deepcopy(bundle)
        if problem == "quote": altered["events"][0]["fact"]["quote"] = "Подделка"
        if problem == "model": altered["steps"][1]["actual_model"] = "different"
        if problem == "text": altered["source"]["text"] = "Другая сцена"
        with pytest.raises(ValueError):
            portable_story_event.verify(altered, source["text"], [marker])


def test_review_evidence_restores_and_reexports_with_original_identifiers(tmp_path):
    source_client, source_engine = client_for(tmp_path / "source.db")
    target_client, target_engine = client_for(tmp_path / "target.db")
    try:
        project = source_client.post('/api/v1/projects', json={'title': 'Книга'}).json()['id']
        book = source_client.post(f'/api/v1/projects/{project}/books', json={'title': 'Книга'}).json()['id']
        scene = source_client.post(f'/api/v1/projects/{project}/books/{book}/scenes', json={
            'title': 'Тропинка', 'text': 'Тим увидел мостик.'}).json()
        quote = 'Тим увидел мостик.'
        with Session(source_engine) as db:
            actor = semantic.Entity(id=literature.uid(), project_id=project, name='Тим', kind='character', aliases=[])
            fact = literature.Fact(id=literature.uid(), project_id=project, subject='Тим', predicate='story_event',
                value='увидел мостик', source_type='model_extraction', status='proposal', source_revision_id=scene['revision_id'],
                quote=quote, quote_sha256=hashlib.sha256(quote.encode()).hexdigest(),
                start_offset=0, end_offset=len(quote), modality='narrated_observation', holder=None, basis_event_id=None)
            db.add_all([actor, fact])
            db.flush()
            db.add(semantic.SceneScope(project_id=project, scene_id=scene['id'], at=1,
                                       reading_order=1, layer='reality'))
            db.flush()
            source = jobs.scene_context(db, project, scene['id'])
            frame = {'at': 1, 'reading_order': 1, 'layer': 'reality'}
            frame = source['world']['frame']
            world = semantic.world_snapshot(db, project)
            assessment = {'subject': 'Тим', 'quote': quote, 'value': 'увидел мостик', 'status': 'PASS', 'actor_reason': 'Тим',
                          'event_reason': 'Увидел мостик', 'consequence_reason': 'Никаких иных последствий'}
            selected, routes = {}, {}
            for role, model in (('continuity_reviewer', 'glm'), ('style_reviewer', 'deepseek')):
                routes[role] = {'provider': 'ollama', 'model': model}
                selected[role] = {'role': role, 'status': 'succeeded', 'provider': 'ollama', 'model': model,
                    'actual_model': model, 'transport': 'provider', 'source_manifest_hash': literature.manifest_hash(source),
                    'target_revision_id': scene['revision_id'], 'output': {'story_event_assessments': [assessment]}}
            routes['extractor'] = {'provider': 'ollama', 'model': 'extractor'}
            extractor = {'role': 'extractor', 'status': 'succeeded', 'provider': 'ollama', 'model': 'extractor',
                'actual_model': 'extractor', 'transport': 'provider', 'source_manifest_hash': literature.manifest_hash(source),
                'target_revision_id': scene['revision_id'], 'extraction': {'ids': [fact.id]}}
            report_id = literature.uid()
            run_id = literature.uid()
            extractor['output'] = {'facts': [{key: getattr(fact, key) for key in ('subject', 'predicate', 'value', 'quote', 'modality')}]}
            run = jobs.Run(id=run_id, project_id=project, scene_id=scene['id'], kind='review',
                status='succeeded', body_hash='fixture', source=source,
                routing={'bindings': routes, 'story_event_world_snapshot': world},
                steps=[extractor, *selected.values()])
            missing, issues, marker = story_event_review.assess_story_event(fact, actor, frame, source, selected, run)
            assert not missing and not issues
            report = literature.Validation(id=report_id, project_id=project, scene_id=scene['id'],
                revision_id=scene['revision_id'], status='INCONCLUSIVE',
                coverage={'story_event_run_id': run.id, 'story_events': [marker], 'source_manifest_hash': literature.manifest_hash(source)}, issues=[])
            run.steps = [*run.steps, {'role': 'final_validate', 'status': 'INCONCLUSIVE',
                'output': {'id': report_id, 'status': 'INCONCLUSIVE', 'scene_id': scene['id'],
                           'revision_id': scene['revision_id'], 'issues': [], 'coverage': report.coverage}}]
            db.add_all([run, report])
            db.commit()
        denied = source_client.get(f'/api/v1/projects/{project}/archive-export')
        assert denied.status_code == 409
        exported = source_client.get(f'/api/v1/projects/{project}/archive-export?include_evidence=true')
        assert exported.status_code == 200, exported.text
        remapped = target_client.post('/api/v1/archives/import', files={'file': ('project.zip', exported.content, 'application/zip')})
        assert remapped.status_code == 422

        def alter_fact(data):
            data['facts'][0]['value'] = 'выдуманное событие'

        rejected = post_archive(target_client, _edit_zip(exported.content, alter_fact))
        assert rejected.status_code == 422
        assert target_client.get('/api/v1/projects').json() == []

        def alter_holder(data):
            data['facts'][0]['holder'] = 'Тим'

        rejected = post_archive(target_client, _edit_zip(exported.content, alter_holder))
        assert rejected.status_code == 422
        assert target_client.get('/api/v1/projects').json() == []

        def alter_source_type(data):
            data['facts'][0]['source_type'] = 'author_declaration'

        rejected = post_archive(target_client, _edit_zip(exported.content, alter_source_type))
        assert rejected.status_code == 422
        assert target_client.get('/api/v1/projects').json() == []
        restored = post_archive(target_client, exported.content)
        assert restored.status_code == 201, restored.text
        again = target_client.get(f'/api/v1/projects/{project}/archive-export?include_evidence=true')
        assert again.status_code == 200, again.text
        # Isolated fixture creates the canonical commit directly while the real
        # acceptance gate for story events remains closed.
        with Session(source_engine) as db:
            run = db.get(jobs.Run, run_id)
            report = db.get(literature.Validation, report_id)
            fact = db.get(literature.Fact, marker['fact_id'])
            branch = main_branch(db, project)
            head = db.get(BranchHead, (branch.id, scene['id']))
            parent_id = branch.canon_head_id
            report.status = 'PASS'
            report.coverage = {**report.coverage, 'base_canon_head_id': parent_id, 'canon_fact_ids': [fact.id],
                               'kind': 'final_validation', 'not_run': [], 'independent_review': 'PASS',
                               'scene_review_method': 'two-actual-reviewers-v1'}
            run.steps = [*run.steps[:-1], {**run.steps[-1], 'status': 'PASS',
                'output': {**run.steps[-1]['output'], 'status': 'PASS', 'coverage': report.coverage}}]
            fact.status = 'accepted'
            head.accepted_revision_id = scene['revision_id']
            db.get(literature.Scene, scene['id']).accepted_revision_id = scene['revision_id']
            commit = CanonCommit(id=literature.uid(), project_id=project, branch_id=branch.id, parent_id=parent_id,
                scene_id=scene['id'], revision_id=scene['revision_id'], validation_id=report.id,
                fact_ids=[fact.id], snapshot={scene['id']: {'draft_revision_id': scene['revision_id'],
                                                          'accepted_revision_id': scene['revision_id']}})
            db.add(commit)
            branch.canon_head_id = commit.id
            db.commit()
        canonical = source_client.get(f'/api/v1/projects/{project}/archive-export?include_evidence=true')
        assert canonical.status_code == 200, canonical.text
        canonical_client, canonical_engine = client_for(tmp_path / 'canonical.db')
        try:
            def remove_fact_from_commit(data):
                original = next(row for row in data['canon_commits'] if row['validation_id'] == report_id)
                original['fact_ids'] = []

            tampered = post_archive(canonical_client, _edit_zip(canonical.content, remove_fact_from_commit))
            assert tampered.status_code == 422
            assert canonical_client.get('/api/v1/projects').json() == []
            imported = post_archive(canonical_client, canonical.content)
            assert imported.status_code == 201, imported.text
            second = canonical_client.get(f'/api/v1/projects/{project}/archive-export?include_evidence=true')
            assert second.status_code == 200, second.text
        finally:
            canonical_client.close()
            canonical_engine.dispose()
    finally:
        source_client.close()
        target_client.close()
        source_engine.dispose()
        target_engine.dispose()
