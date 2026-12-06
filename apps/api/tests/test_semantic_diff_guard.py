"""Synthetic, offline checks; mocked reviews are not provider evidence."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from bookfactory import jobs, literature, semantic_diff_guard as guard
from test_private_workspace import site, login, P  # noqa: F401


def revision(identifier, text, parent=None):
    return SimpleNamespace(id=identifier, scene_id="s", text=text, parent_id=parent,
                           sha256=literature.digest(text))


def extraction(value="показать письмо", modality="narrated_intention"):
    return {"output": {"facts": [{"subject": "Тим", "predicate": "intention", "value": value,
                                  "modality": modality, "holder": None, "basis_event_id": None,
                                  "quote": "Тим решил показать письмо"}]}}


@pytest.fixture
def scenario(monkeypatch):
    old = revision("old", "x" * 100)
    new = revision("new", "x" * 99 + "y", "old")
    old_run = SimpleNamespace(id="run-old", source={"project_id": "p", "scene_id": "s",
                              "scene_revision_id": "old", "text": old.text, "world": {"facts": []}})
    new_run = SimpleNamespace(id="run-new", source={**old_run.source, "scene_revision_id": "new", "text": new.text})
    data = {"old": [old_run, extraction()], "new": [new_run, extraction()]}
    monkeypatch.setattr(literature, "project", lambda *_: SimpleNamespace(status="active"))
    monkeypatch.setattr(literature, "scene", lambda *_: SimpleNamespace(revision_id="new"))
    monkeypatch.setattr(guard, "_review", lambda db, p, s, rev, report: data[rev.id])
    monkeypatch.setattr(jobs, "current_run_source", lambda db, run: deepcopy(run.source))
    def run():
        return guard.assess(None, "p", "s", old, new, "old-report", "new-report")
    return old, new, data, run


def test_matching_extractions_still_stale_without_portable_complete_evidence(scenario):
    _, _, _, run = scenario
    result = run()
    assert result["status"] == "stale"
    assert result["reason"] == "portable_complete_evidence_unavailable"
    assert result["observation"] == "matching_reviewed_extractions"
    assert result["before_run_id"] == "run-old" and result["after_run_id"] == "run-new"
    assert result["before_extraction_hash"] == result["after_extraction_hash"]
    assert "provable_complete_extraction" in result["missing_evidence"]
    assert result["can_reuse_checks"] is False and result["canon_changed"] is False


@pytest.mark.parametrize("count,reason", [(4, "portable_complete_evidence_unavailable"), (5, "change_at_least_five_percent"), (6, "change_at_least_five_percent")])
def test_five_percent_is_strict(scenario, count, reason):
    old, new, data, run = scenario
    new.text = "x" * (100-count) + "y" * count
    new.sha256 = literature.digest(new.text)
    data["new"][0].source["text"] = new.text
    assert run()["status"] == "stale" and run()["reason"] == reason


def test_change_of_intention_or_fact_is_stale(scenario):
    _, _, data, run = scenario
    data["new"][1] = extraction(modality="narrated_observation")
    result = run()
    assert result["reason"] == "facts_changed"
    diff = result["fact_difference"]
    assert diff["observation"] == "changed"
    assert diff["removed"][0]["modality"] == "narrated_intention"
    assert diff["added"][0]["modality"] == "narrated_observation"
    assert diff["removed"][0]["quote"] == "Тим решил показать письмо"
    assert diff["added_count"] == diff["removed_count"] == 1
    assert result["can_reuse_checks"] is False
    data["new"][1] = extraction(value="не показывать письмо")
    assert run()["reason"] == "facts_changed"


def test_extraction_difference_is_bounded_and_includes_exact_counts():
    old = {"output": {"facts": []}}
    new = {"output": {"facts": [
        {"subject": "Тим", "predicate": "event", "value": str(i),
         "modality": "narrated_observation", "quote": str(i)} for i in range(60)]}}
    result = guard._fact_difference(old, new)
    assert result["added_count"] == 60 and len(result["added"]) == 50
    assert result["truncated"] is True
    assert result["added"][0]["quote"] == "0"


def test_same_extracted_facts_are_not_equivalence_proof(scenario):
    _, _, _, run = scenario
    result = run()
    assert result["fact_difference"]["observation"] == "no_difference_detected"
    assert result["fact_difference"]["added_count"] == 0
    assert result["fact_difference"]["removed_count"] == 0
    assert result["can_reuse_checks"] is False


def test_diagnostic_fingerprints_are_bound_to_both_reviewed_outputs(scenario):
    old, new, data, run = scenario
    result = run()
    assert result["before_revision_hash"] == old.sha256
    assert result["after_revision_hash"] == new.sha256
    assert result["before_source_hash"] != result["after_source_hash"]
    data["new"][1]["output"]["facts"][0]["quote"] = "Другая цитата"
    changed = run()
    assert changed["status"] == "stale" and changed["can_reuse_checks"] is False
    assert changed["before_extraction_hash"] == result["before_extraction_hash"]
    assert changed["after_extraction_hash"] != result["after_extraction_hash"]


def test_mismatched_version_and_context_are_stale(scenario, monkeypatch):
    old, new, data, run = scenario
    new.parent_id = "other"
    assert run()["status"] == "stale"
    new.parent_id = old.id
    data["new"][0].source["world"] = {"facts": ["changed"]}
    assert run()["reason"] == "context_changed"
    data["new"][0].source["world"] = {"facts": []}
    monkeypatch.setattr(jobs, "current_run_source", lambda *_: {"changed": True})
    assert run()["reason"] == "current_context_changed"


def test_unclassified_or_duplicate_facts_are_stale(scenario):
    _, _, data, run = scenario
    facts = data["new"][1]["output"]["facts"]
    facts.append(deepcopy(facts[0]))
    assert run()["reason"] == "duplicate_facts"
    facts.pop()
    facts[0]["predicate"] = "unclassified"
    assert run()["reason"] == "unclassified_fact"


def test_wrong_quote_or_revision_fails_real_proposal_verifier():
    text = "Тим решил показать письмо."
    rev = revision("new", text, "old")
    item = {"subject": "Тим", "predicate": "intention", "value": "показать письмо",
            "modality": "narrated_intention", "holder": None, "basis_event_id": None,
            "quote": "Тим решил показать письмо"}
    fact = SimpleNamespace(project_id="p", source_revision_id="new", **item,
                           quote_sha256=literature.digest(item["quote"]), start_offset=0,
                           end_offset=len(item["quote"]))
    class DB:
        def get(self, cls, identifier): return fact
    step = {"extraction": {"ids": ["f"], "rejected": []}, "output": {"facts": [item]}}
    literature.verify_reviewed_proposals(DB(), "p", rev, step, ["f"])
    fact.source_revision_id = "old"
    with pytest.raises(HTTPException):
        literature.verify_reviewed_proposals(DB(), "p", rev, step, ["f"])
    fact.source_revision_id = "new"
    fact.start_offset = 1
    with pytest.raises(HTTPException):
        literature.verify_reviewed_proposals(DB(), "p", rev, step, ["f"])


def test_review_pipeline_checks_revision_and_quotes_with_test_records(monkeypatch):
    text = "Тим решил показать письмо."
    rev = revision("new", text, "old")
    item = {"subject": "Тим", "predicate": "intention", "value": "показать письмо",
            "modality": "narrated_intention", "holder": None, "basis_event_id": None,
            "quote": "Тим решил показать письмо"}
    fact = SimpleNamespace(project_id="p", source_revision_id="new", **item,
                           quote_sha256=literature.digest(item["quote"]), start_offset=0,
                           end_offset=len(item["quote"]))
    report = SimpleNamespace(id="report", project_id="p", scene_id="s", revision_id="new",
                             status="PASS", issues=[], coverage={"canon_fact_ids": ["f"],
                             "extraction_span_coverage": {"method": "independent-scene-spans-v1"}})
    source = {"project_id": "p", "scene_id": "s", "scene_revision_id": "new", "text": text}
    steps = [{"role": role, "status": "succeeded", "target_revision_id": "new", "transport": "test",
              "source_manifest_hash": literature.manifest_hash(source), "provider": provider,
              "model": model, "actual_model": model} for role, provider, model in
             (("extractor", "ollama", "a"), ("continuity_reviewer", "deepseek", "b"),
              ("style_reviewer", "openai", "c"))]
    steps[0].update(output={"facts": [item]}, extraction={"ids": ["f"], "rejected": []})
    steps.append({"role": "final_validate", "output": {"id": "report"}})
    run = SimpleNamespace(id="run", project_id="p", scene_id="s", kind="review", status="succeeded",
                          error=None, source=source, steps=steps,
                          routing={"extraction_span_method": "independent-scene-spans-v1"})
    class Rows:
        def all(self): return [run]
    class DB:
        def get(self, cls, identifier):
            return report if cls is literature.Validation else fact
        def scalars(self, statement): return Rows()
    # Only the identity gate and unrelated reviewer provenance are substituted;
    # every recorded transport remains explicitly synthetic.
    monkeypatch.setattr(literature, "scene_step_identity", lambda run, role, step: step)
    def verify_quotes(db, project_id, scene_id, report):
        literature.verify_reviewed_proposals(db, project_id, rev, steps[0], report.coverage["canon_fact_ids"])
    monkeypatch.setattr(literature, "require_current_scene_review_method", verify_quotes)
    assert guard._review(DB(), "p", "s", rev, "report")[1] is steps[0]
    # No author decisions is valid only when independent verifier and span
    # coverage are still present; the mock above was called on the happy path.
    span = report.coverage.pop("extraction_span_coverage")
    with pytest.raises(ValueError, match="unverified_extraction_or_review"):
        guard._review(DB(), "p", "s", rev, "report")
    report.coverage["extraction_span_coverage"] = span
    source["accepted_scene_anchor_evidence"] = [{"anchor_id": "missing-proof"}]
    for step in steps[:-1]:
        step["source_manifest_hash"] = literature.manifest_hash(source)
    def reject_anchor(*args, **kwargs):
        raise HTTPException(409, "unverified anchor")
    monkeypatch.setattr(literature, "require_current_scene_review_method", reject_anchor)
    with pytest.raises(ValueError, match="unverified_extraction_or_review"):
        guard._review(DB(), "p", "s", rev, "report")
    monkeypatch.setattr(literature, "require_current_scene_review_method", verify_quotes)
    del source["accepted_scene_anchor_evidence"]
    from bookfactory import decision_review
    source["extraction_decisions"] = [{"id": "decision"}]
    for step in steps[:-1]:
        step["source_manifest_hash"] = literature.manifest_hash(source)
    monkeypatch.setattr(decision_review, "decision_review_provenance", lambda *a: False)
    with pytest.raises(ValueError, match="unverified_extraction_or_review"):
        guard._review(DB(), "p", "s", rev, "report")
    del source["extraction_decisions"]
    for step in steps[:-1]:
        step["source_manifest_hash"] = literature.manifest_hash(source)
    steps.insert(-1, {**steps[0], "status": "reused"})
    with pytest.raises(ValueError, match="fresh_review_missing"):
        guard._review(DB(), "p", "s", rev, "report")
    steps.pop(-2)
    fact.quote = "цитаты нет в тексте"
    with pytest.raises(ValueError, match="unverified_extraction_or_review"):
        guard._review(DB(), "p", "s", rev, "report")


def test_test_transport_and_google_cannot_be_evidence(monkeypatch):
    source = {"project_id": "p"}
    step = {"role": "extractor", "status": "succeeded", "target_revision_id": "r",
            "source_manifest_hash": literature.manifest_hash(source), "transport": "test",
            "provider": "ollama", "model": "model", "actual_model": "model"}
    run = SimpleNamespace(source=source, steps=[step], routing={"bindings": {"extractor":
                          {"provider": "ollama", "model": "model"}}})
    with pytest.raises(ValueError, match="unverified_model"):
        guard._selected(run, "r")
    # Isolate the explicit provider policy without calling any model.
    monkeypatch.setattr(literature, "scene_step_identity", lambda *_: {"provider": "gemini"})
    with pytest.raises(ValueError, match="unverified_model"):
        guard._selected(run, "r")


def test_unresolved_alias_does_not_accept_different_actual_model(monkeypatch):
    source = {"project_id": "p"}
    step = {"role": "extractor", "status": "succeeded", "target_revision_id": "r",
            "source_manifest_hash": literature.manifest_hash(source), "transport": "test",
            "provider": "ollama", "model": "model-a", "actual_model": "model-b"}
    run = SimpleNamespace(source=source, steps=[step])
    monkeypatch.setattr(literature, "scene_step_identity", lambda *_: step)
    with pytest.raises(ValueError, match="unverified_model"):
        guard._selected(run, "r")
def test_endpoint_requires_owner(site):
    client, _, _ = site
    response = client.get(P + "/projects/p/scenes/s/semantic-diff-guard", params={
        "before_revision_id": "a", "after_revision_id": "b",
        "before_report_id": "c", "after_report_id": "d"})
    assert response.status_code == 401
    response = client.get(P + "/projects/p/scenes/s/reviewed-semantic-impact", params={
        "before_revision_id": "a", "after_revision_id": "b",
        "before_report_id": "c", "after_report_id": "d"})
    assert response.status_code == 401


def test_http_missing_fresh_reports_stays_stale_without_mutation(site):
    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P + "/projects", json={"title": "Мир"}).json()["id"]
    book = client.post(P + f"/projects/{project}/books", json={"title": "Книга"}).json()["id"]
    scene = client.post(P + f"/projects/{project}/books/{book}/scenes",
                        json={"title": "Сцена", "text": "x" * 100}).json()
    path = P + f"/projects/{project}/scenes/{scene['id']}"
    updated = client.put(path, json={"text": "x" * 99 + "y",
                                    "expected_revision_id": scene["revision_id"]}).json()
    with factory() as db:
        before = db.get(literature.Scene, scene["id"]).revision_id
        from sqlalchemy import func, select
        count = db.scalar(select(func.count()).select_from(literature.Fact))
    response = client.get(path + "/semantic-diff-guard", params={
        "before_revision_id": scene["revision_id"], "after_revision_id": updated["revision_id"],
        "before_report_id": "missing", "after_report_id": "missing"})
    assert response.status_code == 200 and response.json()["status"] == "stale"
    assert response.json()["reason"] == "review_missing_or_not_passed"
    response = client.get(path + "/reviewed-semantic-impact", params={
        "before_revision_id": scene["revision_id"], "after_revision_id": updated["revision_id"],
        "before_report_id": "missing", "after_report_id": "missing"})
    assert response.status_code == 200 and response.json()["status"] == "stale"
    assert response.json()["reason"] == "invalid_or_unverified_evidence"
    with factory() as db:
        assert db.get(literature.Scene, scene["id"]).revision_id == before
        assert db.scalar(select(func.count()).select_from(literature.Fact)) == count


def test_real_save_and_verify_extractions_on_both_versions(site):
    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P + "/projects", json={"title": "Мир"}).json()["id"]
    book = client.post(P + f"/projects/{project}/books", json={"title": "Книга"}).json()["id"]
    text = "Тим решил показать письмо Соне. " + "x" * 100
    scene = client.post(P + f"/projects/{project}/books/{book}/scenes",
                        json={"title": "Сцена", "text": text}).json()
    item = {"subject": "Тим", "predicate": "intention", "value": "показать письмо Соне",
            "modality": "plan", "holder": None, "basis_event_id": None,
            "quote": "Тим решил показать письмо Соне."}
    with factory.begin() as db:
        old_result = literature.save_ai_extractions(db, project, scene["id"], scene["revision_id"], [item])
        assert old_result["status"] == "PROPOSED"
    path = P + f"/projects/{project}/scenes/{scene['id']}"
    updated = client.put(path, json={"text": text[:-1] + "y",
                                    "expected_revision_id": scene["revision_id"]}).json()
    with factory.begin() as db:
        new_result = literature.save_ai_extractions(db, project, scene["id"], updated["revision_id"], [item])
        assert new_result["status"] == "PROPOSED"
        old_step = {"extraction": old_result, "output": {"facts": [item]}}
        new_step = {"extraction": new_result, "output": {"facts": [item]}}
        old_rev = db.get(literature.Revision, scene["revision_id"])
        new_rev = db.get(literature.Revision, updated["revision_id"])
        literature.verify_reviewed_proposals(db, project, old_rev, old_step, old_result["ids"])
        literature.verify_reviewed_proposals(db, project, new_rev, new_step, new_result["ids"])
        assert guard._facts(old_step) == guard._facts(new_step)
        assert db.get(literature.Fact, old_result["ids"][0]).status == "proposal"
        assert db.get(literature.Fact, new_result["ids"][0]).status == "proposal"
        wrong_quote = deepcopy(new_step)
        wrong_quote["output"]["facts"][0]["quote"] = "неверная цитата"
        with pytest.raises(HTTPException):
            literature.verify_reviewed_proposals(db, project, new_rev, wrong_quote, new_result["ids"])
        with pytest.raises(HTTPException):
            literature.verify_reviewed_proposals(db, project, old_rev, new_step, new_result["ids"])


def test_reviewed_semantic_changes_explain_modality_without_reuse(scenario):
    old,new,data,_=scenario
    data['new'][1]=extraction(modality='narrated_observation')
    result=guard.assess_semantic_changes(None,'p','s',old,new,'old-report','new-report')
    assert result['status']=='observed' and result['can_reuse_checks'] is False
    assert result['canon_changed'] is False
    stages={entry['stage']:entry for entry in result['stage_impact']}
    assert stages['extractor']['state']=='fresh_evidence_on_after_revision'
    assert stages['quality']['state']=='not_established'
    assert stages['publication_gate']['state']=='not_established'
    assert all(not stage['reuse_from_before'] for stage in stages.values())
    observations=result['fact_difference']['interpretation']['paired_changes']
    assert len(observations)==1 and observations[0]['changed_fields']==['modality']
    assert observations[0]['before']['modality']=='narrated_intention'
    assert observations[0]['after']['modality']=='narrated_observation'
    assert observations[0]['before']['quote']=='Тим решил показать письмо'
    assert observations[0]['after']['quote']=='Тим решил показать письмо'
    assert 'не подтверждает' in observations[0]['limitation']


def test_reviewed_semantic_changes_do_not_claim_identical_meaning(scenario):
    old,new,_,_=scenario
    result=guard.assess_semantic_changes(None,'p','s',old,new,'old-report','new-report')
    explanation=result['fact_difference']['interpretation']
    assert explanation['observation']=='no_difference_detected'
    assert explanation['can_reuse_checks'] is False and result['can_reuse_checks'] is False
    assert any('не доказывает' in text for text in explanation['limitations'])


def test_reviewed_semantic_changes_cover_large_edits_and_reject_stale_context(scenario):
    old,new,data,_=scenario
    new.text='y'*100; new.sha256=literature.digest(new.text); data['new'][0].source['text']=new.text
    result=guard.assess_semantic_changes(None,'p','s',old,new,'old-report','new-report')
    assert result['status']=='observed' and result['change']['enclosing_changed_characters']==100
    data['new'][0].source['world']={'facts':['different']}
    result=guard.assess_semantic_changes(None,'p','s',old,new,'old-report','new-report')
    assert result['status']=='stale' and result['reason']=='context_changed' and result['can_reuse_checks'] is False


def test_ambiguous_assertions_are_not_paired():
    old={'output':{'facts':[{'subject':'Тим','predicate':'place','value':value,'modality':'narrated_intention','quote':value}
                            for value in ('парк','дом')]}}
    new={'output':{'facts':[{'subject':'Тим','predicate':'place','value':value,'modality':'narrated_observation','quote':value}
                            for value in ('лес','сад')]}}
    result=guard._fact_difference(old,new)['interpretation']
    assert result['paired_changes']==[] and result['ambiguous_group_count']>0
    assert result['unpaired_removed_count']==result['unpaired_added_count']==2
    assert result['can_reuse_checks'] is False


def test_reviewed_semantic_changes_reject_unverified_reports(scenario,monkeypatch):
    old,new,_,_=scenario
    def fail(*_args): raise ValueError('unverified_extraction_or_review')
    monkeypatch.setattr(guard,'_review',fail)
    result=guard.assess_semantic_changes(None,'p','s',old,new,'old-report','new-report')
    assert result['status']=='stale' and result['reason']=='invalid_or_unverified_evidence'
    assert result['can_reuse_checks'] is False


def test_unchanged_assertion_with_changed_quote_surfaces_evidence():
    old=extraction(); new=extraction()
    new['output']['facts'][0]['quote']='Соня услышала решение Тима.'
    result=guard._fact_difference(old,new)
    assert result['observation']=='no_difference_detected'
    assert result['changed_evidence_count']==1
    assert result['changed_evidence'][0]['before_quote']=='Тим решил показать письмо'
    assert result['changed_evidence'][0]['after_quote']=='Соня услышала решение Тима.'
    assert result['interpretation']['can_reuse_checks'] is False
