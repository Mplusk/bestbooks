"""Synthetic independent review; this test does not call an AI provider."""

import copy
from types import SimpleNamespace
import pytest
from sqlalchemy.orm import sessionmaker

from bookfactory import chapter_finding_adjudication as adjudication
from test_lqe_chapters import client, setup  # noqa: F401


def examples():
    quote = "Ася открыла рот, потом закрыла его."
    scene = {"scenes": [{"revision_id": "revision", "source": {"text": quote}}]}
    finding = {"criterion": "style", "severity": "INFO", "quote": quote,
               "explanation": "В тексте ошибочно написано «закрыл».", "recommendation": "Исправить глагол."}
    report = {"output": {"findings": [finding], "_actual_model": "glm-5.3"}}
    request = adjudication.manifest(scene, report)
    decision = {"finding_sha256": request["findings"][0]["finding_sha256"],
                "verdict": "UNSUPPORTED", "claim_quote": "закрыл", "source_quote": "закрыла",
                "reason": "В исходной цитате указана форма женского рода."}
    return request, {"decisions": [decision]}


def check(request, response, **overrides):
    context = {"author_model": "glm-5.3", "requested_model": "deepseek-v4-pro",
               "actual_model": "deepseek-v4-pro"}
    return adjudication.validate(request, response, **(context | overrides))


def seed_audit(db, project_id, audit_id):
    """Use actual parent rows so FK enforcement remains enabled on both engines."""
    from bookfactory import campaigns, chapter_audits, literature
    from bookfactory.branches import Branch

    db.add(literature.Project(id=project_id, title="Тест"))
    db.flush()
    db.add_all([literature.Book(id="book", project_id=project_id, title="Книга"),
                Branch(id="branch", project_id=project_id, title="main", is_main=True)])
    db.flush()
    db.add(campaigns.Chapter(id="chapter", project_id=project_id, book_id="book", title="Глава"))
    db.flush()
    db.add(chapter_audits.ChapterAudit(id=audit_id, project_id=project_id, chapter_id="chapter",
                                     branch_id="branch", binding={}, manifest={}, manifest_sha256="fixture"))
    db.flush()


def test_precise_independent_opinion_and_uncertainty_are_preserved():
    request, response = examples()
    assert check(request, response)["decisions"][0]["verdict"] == "UNSUPPORTED"
    response["decisions"][0].update(verdict="INCONCLUSIVE", claim_quote="")
    assert check(request, response)["decisions"][0]["verdict"] == "INCONCLUSIVE"
    response["decisions"][0]["verdict"] = "SUPPORTED"
    assert check(request, response)["decisions"][0]["verdict"] == "SUPPORTED"


def test_same_model_missing_finding_or_forged_evidence_are_rejected():
    request, response = examples()
    with pytest.raises(ValueError):
        check(request, response, actual_model="glm-5.3", requested_model="glm-5.3")
    with pytest.raises(ValueError):
        check(request, {"decisions": []})
    bad = copy.deepcopy(response)
    bad["decisions"][0]["source_quote"] = "закрыли"
    with pytest.raises(ValueError):
        check(request, bad)
    bad = copy.deepcopy(response)
    bad["decisions"][0]["claim_quote"] = "выдуманная ошибка"
    with pytest.raises(ValueError):
        check(request, bad)


def test_forged_or_nonunique_source_prevents_request():
    request, _ = examples()
    finding = request["findings"][0]["finding"]
    scene = {"scenes": [{"revision_id": "revision", "source": {"text": finding["quote"] * 2}}]}
    with pytest.raises(ValueError):
        adjudication.manifest(scene, {"output": {"findings": [finding]}})


def test_new_speech_after_author_period_requires_full_paragraph_and_independent_opinion():
    paragraph = "— Ты? — Тим бережно протянул ей письмо. — Тогда почему без адреса?"
    scene = {"scenes": [{"revision_id": "revision", "source": {"text": paragraph}}]}
    finding = {"criterion": "style", "severity": "INFO", "quote": "— Тогда почему без адреса?",
               "explanation": "После слов автора требуется строчная: «— тогда почему без адреса?».",
               "recommendation": "Изменить регистр или добавить глагол речи."}
    request = adjudication.manifest(scene, {"output": {"findings": [finding]}})
    decision = {"finding_sha256": request["findings"][0]["finding_sha256"], "verdict": "UNSUPPORTED",
                "claim_quote": "— тогда почему без адреса?", "source_quote": paragraph,
                "reason": "После завершённых авторских слов начинается новая реплика."}
    assert check(request, {"decisions": [decision]})["decisions"][0]["verdict"] == "UNSUPPORTED"
    wrapped = {**decision, "claim_quote": "«— тогда почему без адреса?»"}
    replayed = check(request, {"decisions": [wrapped]})
    assert replayed["decisions"][0]["claim_quote"] == wrapped["claim_quote"]
    assert check(request, replayed) == replayed
    assert check(request, {"decisions": [decision]}, validator_version=adjudication.VALIDATOR_V1)
    with pytest.raises(ValueError):
        check(request, {"decisions": [wrapped]}, validator_version=adjudication.VALIDATOR_V1)
    with pytest.raises(ValueError):
        check(request, {"decisions": [decision]}, validator_version="unknown")
    for bad_quote in ("««— тогда почему без адреса?»»", "«— тогда почему без адреса?\"",
                      "«— Тогда почему без адреса?»", "«— тогда почему без адреса!»"):
        with pytest.raises(ValueError):
            check(request, {"decisions": [{**decision, "claim_quote": bad_quote}]})
    missing_context = {**decision, "source_quote": finding["quote"]}
    with pytest.raises(ValueError):
        check(request, {"decisions": [missing_context]})
    changed = paragraph.replace("письмо.", "письмо,")
    scene["scenes"][0]["source"]["text"] = changed
    new_request = adjudication.manifest(scene, {"output": {"findings": [finding]}})
    with pytest.raises(ValueError):
        check(new_request, {"decisions": [{**decision, "source_quote": changed}]})


def test_fenced_delivery_is_idempotent_and_marks_stale(isolated_engine, monkeypatch):
    request, response = examples()
    factory = sessionmaker(isolated_engine, expire_on_commit=False)
    snapshot = {"request": request, "binding": {"model": "deepseek-v4-pro"},
                "author_model": "glm-5.3", "reviewer_model": "deepseek-v4-pro"}
    monkeypatch.setattr(adjudication, "current", lambda *_: True)
    with factory.begin() as db:
        seed_audit(db, "p", "a")
        db.add(adjudication.FindingReview(id="fixture", project_id="p", audit_id="a", side="verification",
            status="queued", snapshot=snapshot, snapshot_sha256="hash", created_at=1, fence=0, lease=0, due=0))
    with factory.begin() as db:
        first = adjudication.claim(db, "fixture")
        assert first["fence"] == 1
        assert adjudication.claim(db, "fixture") is None
        assert adjudication.complete(db, "fixture", 0, output=response) is None
    with factory.begin() as db:
        task = adjudication.complete(db, "fixture", 1, output=response, actual_model="deepseek-v4-pro",
                                     response_id="test", transport="test")
        assert task.status == "succeeded" and task.result["transport"] == "test"
        assert adjudication.complete(db, "fixture", 1, output=response) is None
    with factory.begin() as db:
        db.add(adjudication.FindingReview(id="stale", project_id="p", audit_id="a", side="verification",
            status="queued", snapshot=snapshot, snapshot_sha256="hash2", created_at=1, fence=0, lease=0, due=0))
        db.add(adjudication.FindingReview(id="stale_during", project_id="p", audit_id="a", side="verification",
            status="queued", snapshot=snapshot, snapshot_sha256="hash3", created_at=1, fence=0, lease=0, due=0))
        db.add(adjudication.FindingReview(id="invalid", project_id="p", audit_id="a", side="verification",
            status="queued", snapshot=snapshot, snapshot_sha256="hash4", created_at=1, fence=0, lease=0, due=0))
    with factory.begin() as db:
        assert adjudication.claim(db, "stale_during")["fence"] == 1
        assert adjudication.claim(db, "invalid")["fence"] == 1
        bad = copy.deepcopy(response)
        bad["decisions"][0]["source_quote"] = "выдумка"
        result = adjudication.complete(db, "invalid", 1, output=bad, actual_model="deepseek-v4-pro",
                                       response_id="fixture-1", transport="test")
        assert result.status == "INCONCLUSIVE"
        assert result.result["validation_error"] == "Нет точного исходного доказательства"
        assert result.result["actual_model"] == "deepseek-v4-pro" and result.result["response_id"] == "fixture-1"
        assert result.result["transport"] == "test" and "PRIVATE-CHAIN" not in repr(result.result)
        dirty = {**bad, "reasoning_content": "PRIVATE-CHAIN"}
        dirty["decisions"][0]["private"] = "PRIVATE-CHAIN"
        assert "PRIVATE-CHAIN" not in repr(adjudication.safe_unverified_output(dirty))
    monkeypatch.setattr(adjudication, "current", lambda *_: False)
    with factory.begin() as db:
        assert adjudication.claim(db, "stale") is None
        assert db.get(adjudication.FindingReview, "stale").status == "paused_stale"
        task = adjudication.complete(db, "stale_during", 1, output=response, actual_model="deepseek-v4-pro")
        assert task.status == "paused_stale" and task.result is None


def test_versioned_snapshot_creates_new_task_without_changing_old_outcome(isolated_engine, monkeypatch):
    factory = sessionmaker(isolated_engine, expire_on_commit=False)
    version = {"value": adjudication.VALIDATOR_V1}
    monkeypatch.setattr(adjudication, "freeze", lambda *_: {"validator_version": version["value"]})
    audit = SimpleNamespace(id="audit", project_id="project")
    with factory.begin() as db:
        seed_audit(db, audit.project_id, audit.id)
        old = adjudication.create(db, audit, "verification")
        old.status, old.error = "INCONCLUSIVE", "historical"
        old_id = old.id
    version["value"] = adjudication.VALIDATOR_VERSION
    with factory.begin() as db:
        new = adjudication.create(db, audit, "verification")
        assert new.id != old_id and new.status == "queued"
        assert adjudication.create(db, audit, "verification").id == new.id
        old = db.get(adjudication.FindingReview, old_id)
        assert old.status == "INCONCLUSIVE" and old.error == "historical"


def test_frozen_real_audit_uses_opposite_model_and_is_idempotent(client, monkeypatch, tmp_path):  # noqa: F811
    import json
    from types import SimpleNamespace
    from bookfactory import chapter_audits

    base, path, first, _, raw, project_id, _ = setup(client, monkeypatch)
    finding = {"criterion": "style", "severity": "INFO", "quote": first["text"],
               "explanation": "В тексте ошибочно написано «закрыл».", "recommendation": "Исправить."}
    class Transport:
        def count_tokens(self, *_): return 100
        def generate(self, model, family, system, payload, limit, schema):
            output = copy.deepcopy(raw)
            if model == "v": output["findings"] = [finding]
            return SimpleNamespace(text=json.dumps(output), model="resolved-" + model, response_id="test")
        def close(self): pass
    monkeypatch.setattr(chapter_audits, "adapter", lambda _: Transport())
    run = client.post(path).json()["id"]
    chapter_audits.audit_chapter.run(run)
    chapter_audits.audit_chapter.run(run)
    with client.factory.begin() as db:
        audit = db.get(chapter_audits.ChapterAudit, run)
        assert audit.audit_phase == "complete"
        task = adjudication.create(db, audit, "verification")
        task_id = task.id
        assert task.snapshot["author_model"] == "resolved-v"
        assert task.snapshot["validator_version"] == adjudication.VALIDATOR_VERSION
        assert task.snapshot["reviewer_model"] == "resolved-m"
        assert task.snapshot["binding"]["model"] == "m"
        assert adjudication.create(db, audit, "verification").id == task_id
    client.app.include_router(adjudication.router, prefix="/api/v1")
    endpoint = base + "/chapter-audits/" + run + "/finding-reviews/verification"
    assert client.post(endpoint).status_code == 202
    assert client.post(endpoint).json()["id"] == task_id
    with client.factory.begin() as db:
        work = adjudication.claim(db, task_id)
        assert work is not None
        decision = {"finding_sha256": work["snapshot"]["request"]["findings"][0]["finding_sha256"],
                    "verdict": "UNSUPPORTED", "claim_quote": "«закрыл»", "source_quote": first["text"],
                    "reason": "Такого слова в подтверждённом тексте нет."}
        result = adjudication.complete(db, task_id, work["fence"], output={"decisions": [decision]},
                                       actual_model="resolved-m", transport="test")
        assert result.status == "succeeded" and result.result["transport"] == "test"
    from test_restore_original_ids import client_for, post_archive
    from test_disclosure_archive_portability import _edit_zip
    assert client.get(base + '/archive-export').status_code == 409
    exported = client.get(base + '/archive-export?include_evidence=true')
    assert exported.status_code == 200, exported.text
    target, engine = client_for(tmp_path / 'finding-restore.db')
    try:
        def alter_review(data):
            row = next(h for h in data['history'] if h['kind'] == 'chapter_finding_review')
            row['data']['archived_chapter_finding_bundle']['result']['output']['decisions'][0]['source_quote'] = 'подмена'
        assert post_archive(target, _edit_zip(exported.content, alter_review)).status_code == 422
        def alter_source(data):
            row = next(h for h in data['history'] if h['kind'] == 'chapter_finding_review')
            row['data']['archived_chapter_finding_bundle']['chapter_manifest']['scenes'][0]['source']['text'] = 'подмена'
        assert post_archive(target, _edit_zip(exported.content, alter_source)).status_code == 422
        def alter_model(data):
            row = next(h for h in data['history'] if h['kind'] == 'chapter_finding_review')
            row['data']['archived_chapter_finding_bundle']['result']['actual_model'] = 'resolved-v'
        assert post_archive(target, _edit_zip(exported.content, alter_model)).status_code == 422
        def alter_schema(data):
            row = next(h for h in data['history'] if h['kind'] == 'chapter_finding_review')
            row['data']['archived_chapter_finding_bundle']['schema']['type'] = 'array'
        assert post_archive(target, _edit_zip(exported.content, alter_schema)).status_code == 422
        def altered_quotes(value):
            def change(data):
                row = next(h for h in data['history'] if h['kind'] == 'chapter_finding_review')
                row['data']['archived_chapter_finding_bundle']['result']['output']['decisions'][0]['claim_quote'] = value
            return change
        for value in ('««закрыл»»', '«закрыл"', '»закрыл«'):
            assert post_archive(target, _edit_zip(exported.content, altered_quotes(value))).status_code == 422
        def remove_parent(data):
            data['history'] = [h for h in data['history'] if h['kind'] != 'chapter_audit']
        assert post_archive(target, _edit_zip(exported.content, remove_parent)).status_code == 422
        assert target.get('/api/v1/projects').json() == []
        remapped = target.post('/api/v1/archives/import', files={'file': ('book.zip', exported.content, 'application/zip')})
        assert remapped.status_code == 422
        restored = post_archive(target, exported.content)
        assert restored.status_code == 201, restored.text
        again = target.get(f'/api/v1/projects/{project_id}/archive-export?include_evidence=true')
        assert again.status_code == 200, again.text
        import io, zipfile
        with zipfile.ZipFile(io.BytesIO(again.content)) as archive:
            data = json.loads(archive.read('project.json'))
        history = next(h for h in data['history'] if h['kind'] == 'chapter_finding_review')
        assert history['data']['archived_chapter_finding_bundle']['result']['transport'] == 'test'
        assert history['data']['archived_chapter_finding_bundle']['result']['output']['decisions'][0]['claim_quote'] == '«закрыл»'
        with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
            original = json.loads(archive.read('project.json'))
        original_history = next(h for h in original['history'] if h['kind'] == 'chapter_finding_review')
        assert history['data'] == original_history['data']
        target2, engine2 = client_for(tmp_path / 'finding-restore-again.db')
        try:
            second = post_archive(target2, again.content)
            assert second.status_code == 201, second.text
        finally:
            target2.close()
            engine2.dispose()
        # A structurally invalid model reply is retained as unverified, with
        # bounded fields and reason, and cannot become an admission result.
        with client.factory.begin() as db:
            record = db.get(adjudication.FindingReview, task_id)
            record.status = 'INCONCLUSIVE'
            record.error = 'Не все замечания проверены'
            record.result = {**record.result, 'output': {'decisions': []}, 'validation_error': record.error}
        invalid = client.get(base + '/archive-export?include_evidence=true')
        assert invalid.status_code == 200, invalid.text
        target3, engine3 = client_for(tmp_path / 'finding-invalid.db')
        try:
            def forge_unverified(data):
                row = next(h for h in data['history'] if h['kind'] == 'chapter_finding_review')
                row['data']['archived_chapter_finding_bundle']['result']['output']['reasoning_content'] = 'private'
            assert post_archive(target3, _edit_zip(invalid.content, forge_unverified)).status_code == 422
            third = post_archive(target3, invalid.content)
            assert third.status_code == 201, third.text
        finally:
            target3.close()
            engine3.dispose()
        # A legacy snapshot without a version uses the original exact-claim
        # validator. Restore and replay it without silently upgrading its rules.
        with client.factory.begin() as db:
            record = db.get(adjudication.FindingReview, task_id)
            snapshot = copy.deepcopy(record.snapshot)
            snapshot.pop('validator_version', None)
            record.snapshot = snapshot
            record.snapshot_sha256 = adjudication.manifest_hash(snapshot)
            legacy_result = copy.deepcopy(original_history['data']['archived_chapter_finding_bundle']['result'])
            legacy_result['snapshot_sha256'] = record.snapshot_sha256
            legacy_result['output']['decisions'][0]['claim_quote'] = 'закрыл'
            record.result, record.status, record.error = legacy_result, 'succeeded', None
        legacy = client.get(base + '/archive-export?include_evidence=true')
        assert legacy.status_code == 200, legacy.text
        target4, engine4 = client_for(tmp_path / 'finding-legacy.db')
        try:
            def forge_version(data):
                row = next(h for h in data['history'] if h['kind'] == 'chapter_finding_review')
                bundle = row['data']['archived_chapter_finding_bundle']
                bundle['snapshot']['validator_version'] = 'unknown-v100'
                bundle['snapshot_sha256'] = adjudication.manifest_hash(bundle['snapshot'])
                bundle['result']['snapshot_sha256'] = bundle['snapshot_sha256']
            def forge_legacy_quotes(data):
                row = next(h for h in data['history'] if h['kind'] == 'chapter_finding_review')
                row['data']['archived_chapter_finding_bundle']['result']['output']['decisions'][0]['claim_quote'] = '«закрыл»'
            assert post_archive(target4, _edit_zip(legacy.content, forge_version)).status_code == 422
            assert post_archive(target4, _edit_zip(legacy.content, forge_legacy_quotes)).status_code == 422
            fourth = post_archive(target4, legacy.content)
            assert fourth.status_code == 201, fourth.text
            legacy_again = target4.get(f'/api/v1/projects/{project_id}/archive-export?include_evidence=true')
            assert legacy_again.status_code == 200, legacy_again.text
        finally:
            target4.close()
            engine4.dispose()
    finally:
        target.close()
        engine.dispose()


def test_worker_uses_one_synthetic_call_and_preserves_no_publication_claim(client, monkeypatch):  # noqa: F811
    import json
    from contextlib import nullcontext
    from types import SimpleNamespace
    from bookfactory import chapter_audits, db as database, permits, providers

    _, path, first, _, raw, _, _ = setup(client, monkeypatch)
    finding = {"criterion": "style", "severity": "INFO", "quote": first["text"],
               "explanation": "В тексте ошибочно написано «закрыл».", "recommendation": "Исправить."}
    class Blind:
        def count_tokens(self, *_): return 100
        def generate(self, model, family, system, payload, limit, schema):
            output = copy.deepcopy(raw)
            if model == "v": output["findings"] = [finding]
            return SimpleNamespace(text=json.dumps(output), model="resolved-" + model, response_id="test")
        def close(self): pass
    monkeypatch.setattr(chapter_audits, "adapter", lambda _: Blind())
    run = client.post(path).json()["id"]
    chapter_audits.audit_chapter.run(run)
    chapter_audits.audit_chapter.run(run)
    with client.factory.begin() as session:
        audit = session.get(chapter_audits.ChapterAudit, run)
        task_id = adjudication.create(session, audit, "verification").id
    calls = []
    class Independent:
        def count_tokens(self, *_): return 100
        def generate(self, model, family, system, payload, limit, schema):
            request = json.loads(payload)
            calls.append(model)
            decision = {"finding_sha256": request["findings"][0]["finding_sha256"],
                        "verdict": "UNSUPPORTED", "claim_quote": "закрыл", "source_quote": first["text"],
                        "reason": "Такого слова в подтверждённом тексте нет."}
            return SimpleNamespace(text=json.dumps({"decisions": [decision]}), model="resolved-m", response_id="test")
        def close(self): pass
    monkeypatch.setattr(providers, "adapter", lambda _: Independent())
    monkeypatch.setattr(database, "SessionLocal", client.factory)
    monkeypatch.setattr(adjudication, "heartbeat", lambda *_: nullcontext())
    monkeypatch.setattr(permits, "permit", lambda: nullcontext())
    adjudication.run_review.run(task_id)
    adjudication.run_review.run(task_id)
    with client.factory() as session:
        result = session.get(adjudication.FindingReview, task_id)
        assert result.status == "succeeded" and result.result["transport"] == "test"
        assert result.result["output"]["decisions"][0]["verdict"] == "UNSUPPORTED"
    assert calls == ["m"]


@pytest.mark.parametrize("verdict,punctuation,status_verdict,expected", [
    ("UNSUPPORTED", "CLEAR", None, True), ("SUPPORTED", "CLEAR", None, False),
    ("INCONCLUSIVE", "CLEAR", None, False), ("UNSUPPORTED", "ISSUES", "CLEAR", True),
    ("UNSUPPORTED", "ISSUES", "ISSUES", False), ("UNSUPPORTED", "ISSUES", "INCONCLUSIVE", False),
    ("UNSUPPORTED", "ISSUES", None, False),
])
def test_admission_replays_punctuation_evidence_without_rewriting_reports(client, monkeypatch, verdict, punctuation, status_verdict, expected):  # noqa: F811
    """Provider provenance below is simulated: no external request is made."""
    import json
    from types import SimpleNamespace
    from bookfactory import chapter_audits, lqe_chapters

    base, path, first, _, raw, project_id, book_id = setup(client, monkeypatch)
    paragraph = "— Ты? — Тим бережно протянул ей письмо. — Тогда почему без адреса?"
    changed = client.put(base + "/scenes/" + first["id"], json={
        "expected_revision_id": first["revision_id"], "text": paragraph}).json()
    for row in raw["coverage"]:
        row["quote"] = paragraph
    raw["transitions"][0]["left_revision_id"] = changed["revision_id"]
    raw["transitions"][0]["left_quote"] = paragraph
    finding = {"criterion": "style", "severity": "HIGH", "quote": "— Тогда почему без адреса?",
               "explanation": "После слов автора требуется строчная: «— тогда почему без адреса?».",
               "recommendation": "Изменить регистр или добавить глагол речи."}
    class Blind:
        def count_tokens(self, *_): return 100
        def generate(self, model, family, system, payload, limit, schema):
            output = copy.deepcopy(raw)
            if model == "v":
                output["findings"] = [finding]
                output["punctuation"] = punctuation
            return SimpleNamespace(text=json.dumps(output), model="resolved-" + model, response_id="test")
        def close(self): pass
    monkeypatch.setattr(chapter_audits, "adapter", lambda _: Blind())
    run = client.post(path).json()["id"]
    chapter_audits.audit_chapter.run(run)
    chapter_audits.audit_chapter.run(run)
    with client.factory.begin() as db:
        audit = db.get(chapter_audits.ChapterAudit, run)
        assert audit.status == "FAIL" and not lqe_chapters.ensure_current(db, audit)
        original = copy.deepcopy(audit.verification_report)
        task = adjudication.create(db, audit, "verification")
        task_id = task.id
        work = adjudication.claim(db, task_id)
        decision = {"finding_sha256": work["snapshot"]["request"]["findings"][0]["finding_sha256"],
                    "verdict": verdict, "claim_quote": "— тогда почему без адреса?", "source_quote": paragraph,
                    "reason": "Следующая реплика начинается после законченных авторских слов."}
        checks = ([{"name": "punctuation", "verdict": status_verdict, "source_quote": paragraph,
                    "reason": "Пунктуация проверена по тексту главы."}] if status_verdict else [])
        task = adjudication.complete(db, task_id, work["fence"], output={"decisions": [decision], "check_assessments": checks},
                                     actual_model="resolved-m", transport="test")
        db.flush()
        assert not lqe_chapters.ensure_current(db, audit)  # Test transport never grants admission.
        if task.result:
            task.result = {**task.result, "transport": "provider"}  # Simulated provider evidence only.
            db.flush()
        assert lqe_chapters.ensure_current(db, audit) is expected
        evidence = {}
        blockers = lqe_chapters.publication_blockers(db, project_id, book_id, evidence)
        assert bool(blockers) is not expected
        if expected:
            assert all(len(item["finding_reviews_sha256"]) == 64 for item in evidence.values())
            from bookfactory.lqe_publication import Readiness
            ready = Readiness(status="BLOCKED", blockers=[], scenes=[], limitations=[], book_audit_id=None,
                              series_audit_id=None, chapters=evidence, policy={})
            assert ready.chapters == evidence
        assert audit.verification_report == original and audit.status == "FAIL"
    view = client.get(path).json()["reports"][0]
    assert view["admission_confirmed"] is expected
    assert view["finding_reviews"][0]["current"] is True
    if status_verdict == "INCONCLUSIVE":
        # An inconclusive independent check remains exportable as inert,
        # explicitly inconclusive evidence, not a passed result.
        import io, zipfile
        exported = client.get(base + "/archive-export?include_evidence=true")
        assert exported.status_code == 200, exported.text
        with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
            data = json.loads(archive.read("project.json"))
        record = next(h for h in data["history"] if h["kind"] == "chapter_finding_review")
        bundle = record["data"]["archived_chapter_finding_bundle"]
        assert bundle["status"] == "INCONCLUSIVE"
        assert bundle["result"]["output"]["check_assessments"][0]["verdict"] == "INCONCLUSIVE"
