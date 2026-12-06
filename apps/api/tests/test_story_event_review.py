"""Synthetic provider traces exercise immutable story event evidence."""

import copy
import hashlib
from types import SimpleNamespace

import pytest

from bookfactory import jobs, literature, semantic, story_event_review
from test_private_workspace import P, login, site  # noqa: F401


@pytest.fixture
def evidence(site):
    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P + "/projects", json={"title": "Серия"}).json()["id"]
    book = client.post(P + f"/projects/{project}/books", json={"title": "Книга"}).json()["id"]
    scene = client.post(P + f"/projects/{project}/books/{book}/scenes", json={
        "title": "Тропинка", "text": "Тим увидел мостик. Тим позвал Топу."}).json()
    quote = "Тим увидел мостик."
    with factory.begin() as db:
        actor = semantic.Entity(id=literature.uid(), project_id=project, name="Тим", kind="character", aliases=[])
        fact = literature.Fact(id=literature.uid(), project_id=project, subject="Тим", predicate="story_event",
            value="увидел мостик", source_type="ai", status="proposal", source_revision_id=scene["revision_id"],
            quote=quote, quote_sha256=hashlib.sha256(quote.encode()).hexdigest(),
            modality="narrated_observation", holder=None, basis_event_id=None)
        db.add_all([actor, fact])
        db.flush()
        source = jobs.scene_context(db, project, scene["id"])
        frame = {"at": 1, "reading_order": 1, "layer": "reality"}
        outputs = {"subject": "Тим", "quote": quote, "value": "увидел мостик", "status": "PASS", "actor_reason": "Тим — актор.",
                   "event_reason": "Он увидел мостик.", "consequence_reason": "Только увиденное действие."}
        selected = {}
        routes = {}
        for role, model in (("continuity_reviewer", "glm"), ("style_reviewer", "deepseek")):
            routes[role] = {"provider": "ollama", "model": model}
            selected[role] = {"role": role, "status": "succeeded", "provider": "ollama", "model": model,
                "actual_model": model, "transport": "provider", "source_manifest_hash": literature.manifest_hash(source),
                "target_revision_id": scene["revision_id"], "output": {"story_event_assessments": [dict(outputs)]}}
        run = SimpleNamespace(project_id=project, scene_id=scene["id"], source=source, routing={"bindings": routes})
        db.expunge(fact)
        db.expunge(actor)
        yield fact, actor, frame, source, selected, run


def test_story_event_requires_two_bound_independent_reviews(evidence):
    fact, actor, frame, source, selected, run = evidence
    missing, issues, result = story_event_review.assess_story_event(*evidence)
    assert not missing and not issues
    assert result["fact_id"] == fact.id and result["actor_id"] == actor.id
    assert result["source_hash"] == literature.manifest_hash(source)
    assert set(result["reviews"]) == {"continuity_reviewer", "style_reviewer"}


@pytest.mark.parametrize("problem", ["quote", "value", "revision", "actor", "model", "transport", "source_hash", "status", "reason"])
def test_changed_or_insufficient_evidence_is_never_confirmed(evidence, problem):
    fact, actor, frame, source, selected, run = evidence
    selected = copy.deepcopy(selected)
    run = copy.deepcopy(run)
    if problem == "quote": fact.quote = "Тим увидел другое."
    if problem == "value": fact.value = "уничтожил мостик"
    if problem == "revision": fact.source_revision_id = "other"
    if problem == "actor": actor.project_id = "other"
    if problem == "model":
        selected["style_reviewer"]["model"] = "glm"
        selected["style_reviewer"]["actual_model"] = "glm"
        run.routing["bindings"]["style_reviewer"]["model"] = "glm"
    if problem == "transport": selected["style_reviewer"]["transport"] = "test"
    if problem == "source_hash": selected["style_reviewer"]["source_manifest_hash"] = "other"
    if problem == "status": selected["style_reviewer"]["output"]["story_event_assessments"][0]["status"] = "FAIL"
    if problem == "reason": selected["style_reviewer"]["output"]["story_event_assessments"][0]["event_reason"] = ""
    missing, issues, result = story_event_review.assess_story_event(fact, actor, frame, source, selected, run)
    assert (missing or issues) and not result


def test_story_event_review_without_world_snapshot_is_blocked(site):
    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P + "/projects", json={"title": "Серия"}).json()["id"]
    book = client.post(P + f"/projects/{project}/books", json={"title": "Книга"}).json()["id"]
    path = P + f"/projects/{project}"
    quote = "Тим увидел мостик."
    scene = client.post(path + f"/books/{book}/scenes", json={"title": "Тропинка", "text": quote}).json()
    actor = client.post(path + "/entities", json={"kind": "character", "name": "Тим"}).json()
    for kind in ("style", "plan"):
        doc = client.post(path + "/documents", json={"kind": kind, "title": kind, "content": "Тест"}).json()
        assert client.post(path + f"/documents/{doc['id']}/approve").status_code == 200
    assert client.put(path + f"/scenes/{scene['id']}/scope", json={"plan_id": doc["id"],
        "at": 1, "reading_order": 1, "layer": "reality"}).status_code == 200
    with factory.begin() as db:
        source = jobs.scene_context(db, project, scene["id"])
        raw = {"subject": "Тим", "predicate": "story_event", "value": "увидел мостик", "quote": quote,
               "modality": "narrated_observation", "holder": None, "basis_event_id": None}
        extraction = literature.save_ai_extractions(db, project, scene["id"], scene["revision_id"], [raw])
        assessment = {"subject": "Тим", "quote": quote, "value": raw["value"], "status": "PASS",
                      "actor_reason": "Тим назван", "event_reason": "Он увидел мостик",
                      "consequence_reason": "Других последствий не утверждается"}
        common = {"status": "succeeded", "target_revision_id": scene["revision_id"],
                  "source_manifest_hash": literature.manifest_hash(source), "transport": "provider"}
        steps = [dict(common, role="extractor", provider="ollama", model="flash", actual_model="flash",
                      output={"facts": [raw]}, extraction=extraction)]
        for role, model in (("continuity_reviewer", "glm"), ("style_reviewer", "deepseek")):
            output = {"findings": [], "occurrence_assessments": [], "story_event_assessments": [assessment]}
            if role == "continuity_reviewer":
                output.update(plan_compliance={"status": "PASS", "reason": "Да", "quote": quote},
                              extraction_coverage={"status": "PASS", "reason": "Да"})
            steps.append(dict(common, role=role, provider="ollama", model=model, actual_model=model, output=output))
        run = jobs.Run(id=literature.uid(), project_id=project, scene_id=scene["id"], kind="review",
                       body_hash="synthetic", status="running", source=source, instructions="", steps=steps,
                       routing={"bindings": {step["role"]: {"provider": step["provider"], "model": step["model"]}
                                             for step in steps}})
        db.add(run)
        result = literature.final_validate(db, project, scene["id"], scene["revision_id"], source, steps, run)
        assert result["status"] == "INCONCLUSIVE", result
        assert "story_event_world_snapshot" in result["coverage"]["not_run"]
        assert "story_events" not in result["coverage"]
        assert not result["coverage"]["canon_fact_ids"]


def test_story_event_acceptance_and_archive_roundtrip(tmp_path):
    """Exercise normal HTTP acceptance and archive with synthetic provider responses."""
    from fastapi.encoders import jsonable_encoder
    from sqlalchemy.orm import Session
    from bookfactory.branches import main_branch
    from test_restore_original_ids import client_for, post_archive

    source_client, source_engine = client_for(tmp_path / "source.db")
    target_client, target_engine = client_for(tmp_path / "target.db")
    try:
        project = source_client.post('/api/v1/projects', json={'title': 'Серия'}).json()['id']
        path = f'/api/v1/projects/{project}'
        book = source_client.post(path + '/books', json={'title': 'Книга'}).json()['id']
        quote = 'Тим увидел мостик.'
        scene = source_client.post(path + f'/books/{book}/scenes', json={'title': 'Тропинка', 'text': quote}).json()
        with Session(source_engine) as db:
            actor = semantic.Entity(id=literature.uid(), project_id=project, name='Тим', kind='character', aliases=['Тимур'])
            db.add(actor)
            for kind in ('style', 'plan'):
                document = literature.PlanningDocument(id=literature.uid(), project_id=project, kind=kind,
                    title=kind, content='Тест', sha256=literature.digest('Тест'), approved_at=literature.now())
                db.add(document)
            db.flush()
            from bookfactory.semantic import SceneScope
            db.add(SceneScope(project_id=project, scene_id=scene['id'], plan_id=document.id,
                              at=1, reading_order=1, layer='reality'))
            db.commit()
            source = jobs.scene_context(db, project, scene['id'])
            raw = {'subject': 'Тим', 'predicate': 'story_event', 'value': 'увидел мостик', 'quote': quote,
                   'modality': 'narrated_observation', 'holder': None, 'basis_event_id': None}
            extraction = literature.save_ai_extractions(db, project, scene['id'], scene['revision_id'], [raw])
            assessment = {'subject': 'Тим', 'quote': quote, 'value': raw['value'], 'status': 'PASS',
                          'actor_reason': 'Тим назван', 'event_reason': 'Он увидел мостик',
                          'consequence_reason': 'Других последствий не утверждается'}
            common = {'status': 'succeeded', 'target_revision_id': scene['revision_id'],
                      'source_manifest_hash': literature.manifest_hash(source), 'transport': 'provider'}
            steps = [dict(common, role='extractor', provider='ollama', model='flash', actual_model='flash',
                          output={'facts': [raw]}, extraction=extraction)]
            for role, model in (('continuity_reviewer', 'glm'), ('style_reviewer', 'deepseek')):
                output = {'findings': [], 'occurrence_assessments': [], 'story_event_assessments': [assessment]}
                if role == 'continuity_reviewer':
                    output.update(plan_compliance={'status': 'PASS', 'reason': 'Да', 'quote': quote},
                                  extraction_coverage={'status': 'PASS', 'reason': 'Да'})
                else:
                    output['findings'] = [{'severity': 'minor', 'category': 'STYLE', 'quote': quote,
                                           'message': 'Обратить внимание на ритм'}]
                steps.append(dict(common, role=role, provider='ollama', model=model, actual_model=model, output=output))
            run = jobs.Run(id=literature.uid(), project_id=project, scene_id=scene['id'], kind='review',
                body_hash='synthetic', status='running', source=source, instructions='', steps=steps,
                routing={'bindings': {step['role']: {'provider': step['provider'], 'model': step['model'],
                                                      'resolved_model': step['model']}
                                      for step in steps}, 'story_event_world_snapshot': semantic.world_snapshot(db, project),
                         'triage_method': 'triage-v1'})
            db.add(run)
            result = literature.final_validate(
                db, project, scene['id'], scene['revision_id'], source, steps, run)
            assert result['status'] == 'PASS', result
            assert result['coverage']['triage']['version'] == 'triage-v1'
            assert len(result['coverage']['triage']['soft_warnings']) == 1
            assert not result['coverage']['triage']['hard_blockers']
            run.steps = [*steps, {'role': 'final_validate', 'status': 'PASS', 'output': jsonable_encoder(result)}]
            head = main_branch(db, project).canon_head_id
            run_id = run.id
            db.commit()
        for role, field, altered in (('extractor', 'actual_model', 'forged'),
                                     ('continuity_reviewer', 'actual_model', 'forged'),
                                     ('style_reviewer', 'transport', 'test')):
            with Session(source_engine) as db:
                saved = db.get(jobs.Run, run_id)
                original_steps = copy.deepcopy(saved.steps)
                bad = copy.deepcopy(original_steps)
                next(step for step in bad if step['role'] == role)[field] = altered
                saved.steps = bad
                db.commit()
            refused = source_client.post(path + f"/scenes/{scene['id']}/accept", json={
                'expected_revision_id': scene['revision_id'], 'check_id': result['id'], 'expected_canon_head_id': head,
                'warnings_acknowledged': True})
            assert refused.status_code == 409, refused.text
            with Session(source_engine) as db:
                db.get(jobs.Run, run_id).steps = original_steps
                db.commit()
        with Session(source_engine) as db:
            saved = db.get(jobs.Run, run_id)
            original_routing = copy.deepcopy(saved.routing)
            altered_routing = copy.deepcopy(original_routing)
            altered_routing['story_event_world_snapshot']['entities'][0]['name'] = 'Другой персонаж'
            saved.routing = altered_routing
            db.commit()
        refused = source_client.post(path + f"/scenes/{scene['id']}/accept", json={
            'expected_revision_id': scene['revision_id'], 'check_id': result['id'], 'expected_canon_head_id': head,
            'warnings_acknowledged': True})
        assert refused.status_code == 409, refused.text
        with Session(source_engine) as db:
            assert db.get(literature.Scene, scene['id']).accepted_revision_id is None
            assert db.get(literature.Fact, extraction['ids'][0]).status == 'proposal'
            assert main_branch(db, project).canon_head_id == head
            db.get(jobs.Run, run_id).routing = original_routing
            db.commit()
        with Session(source_engine) as db:
            reloaded = jobs.scene_context(db, project, scene['id'])
            assert {k: (source.get(k), reloaded.get(k)) for k in set(source) | set(reloaded) if source.get(k) != reloaded.get(k)} == {}
        without_ack = source_client.post(path + f"/scenes/{scene['id']}/accept", json={
            'expected_revision_id': scene['revision_id'], 'check_id': result['id'], 'expected_canon_head_id': head})
        assert without_ack.status_code == 409
        accepted = source_client.post(path + f"/scenes/{scene['id']}/accept", json={
            'expected_revision_id': scene['revision_id'], 'check_id': result['id'], 'expected_canon_head_id': head,
            'warnings_acknowledged': True})
        assert accepted.status_code == 200, accepted.text
        # Adding an alias later is supported by the world API. The archived
        # evidence must still retain the original actor snapshot.
        with Session(source_engine) as db:
            live_actor = db.get(semantic.Entity, result['coverage']['story_events'][0]['actor_id'])
            live_actor.aliases = ['Тимур', 'Тимка']
            db.commit()
        exported = source_client.get(path + '/archive-export?include_evidence=true')
        assert exported.status_code == 200, exported.text
        from test_disclosure_archive_portability import _edit_zip
        def drop_original_alias(data):
            data['entities'][0]['aliases'] = ['Тимка']
        assert post_archive(target_client, _edit_zip(exported.content, drop_original_alias)).status_code == 422
        def alter_ack_digest(data):
            commit = next(x for x in data['canon_commits'] if x['validation_id'] == result['id'])
            commit['snapshot'][scene['id']]['acknowledged_warning_digest'] = '0' * 64
        assert post_archive(target_client, _edit_zip(exported.content, alter_ack_digest)).status_code == 422
        def fake_reviewer_source(data):
            # Keep triage and warning digest intact, but move the same finding
            # to the other reviewer: the attributed role must be replayed.
            bundle = next(h for h in data['history'] if h['kind'] == 'scene_triage')['data']['archived_scene_triage_bundle']
            finding = bundle['steps']['style_reviewer']['output']['findings'].pop()
            bundle['steps']['continuity_reviewer']['output']['findings'].append(finding)
        assert post_archive(target_client, _edit_zip(exported.content, fake_reviewer_source)).status_code == 422
        def change_role_and_recalculate(data):
            from bookfactory.review_triage import build
            report = next(x for x in data['validations'] if x['id'] == result['id'])
            report['issues'][0]['reviewer_role'] = 'continuity_reviewer'
            coverage = report['coverage']
            coverage['triage'] = build(report['issues'], coverage['not_run'], coverage['blocked_facts'], quote)
            commit = next(x for x in data['canon_commits'] if x['validation_id'] == result['id'])
            commit['snapshot'][scene['id']]['acknowledged_warning_digest'] = literature.manifest_hash(coverage['triage']['soft_warnings'])
        assert post_archive(target_client, _edit_zip(exported.content, change_role_and_recalculate)).status_code == 422
        def drop_warning_from_report_and_bundle(data):
            report = next(x for x in data['validations'] if x['id'] == result['id'])
            report['issues'] = []
            report['coverage']['triage']['soft_warnings'] = []
            bundle = report['coverage']['archived_story_event_bundle']
            final = next(x for x in bundle['steps'] if x['role'] == 'final_validate')
            final['output']['issues'] = []
            final['output']['coverage']['triage']['soft_warnings'] = []
        assert post_archive(target_client, _edit_zip(exported.content, drop_warning_from_report_and_bundle)).status_code == 422
        def conceal_hard_issue(data):
            report = next(x for x in data['validations'] if x['id'] == result['id'])
            bundle = report['coverage']['archived_story_event_bundle']
            style = next(x for x in bundle['steps'] if x['role'] == 'style_reviewer')
            style['output']['findings'][0]['category'] = 'FORMAL_CANON'
            report['issues'][0]['category'] = 'FORMAL_CANON'
            report['coverage']['triage']['soft_warnings'][0]['category'] = 'FORMAL_CANON'
            final = next(x for x in bundle['steps'] if x['role'] == 'final_validate')
            final['output']['issues'][0]['category'] = 'FORMAL_CANON'
            final['output']['coverage']['triage']['soft_warnings'][0]['category'] = 'FORMAL_CANON'
        assert post_archive(target_client, _edit_zip(exported.content, conceal_hard_issue)).status_code == 422
        def change_triage_version(data):
            report = next(x for x in data['validations'] if x['id'] == result['id'])
            report['coverage']['archived_story_event_bundle']['routing']['triage_method'] = 'future-unknown'
        assert post_archive(target_client, _edit_zip(exported.content, change_triage_version)).status_code == 422
        assert target_client.get('/api/v1/projects').json() == []
        remapped = target_client.post('/api/v1/archives/import',
            files={'file': ('book.zip', exported.content, 'application/zip')})
        assert remapped.status_code == 422
        assert target_client.get('/api/v1/projects').json() == []
        restored = post_archive(target_client, exported.content)
        assert restored.status_code == 201, restored.text
        again = target_client.get(path + '/archive-export?include_evidence=true')
        assert again.status_code == 200, again.text
        import io, json, zipfile
        with zipfile.ZipFile(io.BytesIO(again.content)) as archive:
            data = json.loads(archive.read('project.json'))
        saved = next(x for x in data['validations'] if x['id'] == result['id'])
        assert saved['coverage']['triage'] == result['coverage']['triage']
        assert saved['issues'] == result['issues']
    finally:
        source_client.close()
        target_client.close()
        source_engine.dispose()
        target_engine.dispose()
