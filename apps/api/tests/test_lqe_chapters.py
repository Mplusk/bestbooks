"""Complete chapter review with a synthetic provider and actual durable task."""

import json
from contextlib import nullcontext
from types import SimpleNamespace

from test_literature import client, make_scene  # noqa: F401

from bookfactory import (
    campaigns,
    permits,
    providers,
)
from bookfactory import (
    chapter_audits as audits,
)
from bookfactory import (
    lqe_chapters as chapters,
)
from bookfactory.lqe_metrics import KEYS


def setup(client, monkeypatch, *, requested=None, observed=None):  # noqa: F811
    client.app.include_router(campaigns.router, prefix="/api/v1")
    client.app.include_router(audits.router, prefix="/api/v1")
    p, b, first = make_scene(client)
    base = "/api/v1/projects/" + p["id"]
    book = base + "/books/" + b["id"]
    second = client.post(
        book + "/scenes", json={"title": "Письмо", "text": "Листок упал на тропу."}
    ).json()
    ch = client.post(book + "/chapters", json={"title": "Переход"}).json()
    path = base + "/chapters/" + ch["id"]
    for ix, s in enumerate([first, second]):
        assert (
            client.post(
                path + "/scenes", json={"scene_id": s["id"], "order": ix}
            ).status_code
            == 201
        )
    monkeypatch.setattr(
        providers,
        "effective",
        lambda *_: {
            "preset": "custom",
            "version": 1,
            "bindings": {"style_reviewer": {"model": "m", "connection_id": "c", "output_limit": requested},
                         "continuity_reviewer": {"model": "v", "connection_id": "c"}},
        },
    )
    binding = (
        SimpleNamespace(generation=1, provider="openai"),
        SimpleNamespace(input_limit=64000, output_limit=8000),
        "responses",
    )
    for module in (providers, audits):
        monkeypatch.setattr(module, "get_binding", lambda *_: binding)
    monkeypatch.setattr(providers, "require_operation", lambda *_: None)
    monkeypatch.setattr(audits, "SessionLocal", client.factory)
    monkeypatch.setattr(audits, "heartbeat", lambda *_: nullcontext())
    monkeypatch.setattr(permits, "permit", lambda: nullcontext())
    raw = {
        "spelling": "CLEAR",
        "punctuation": "CLEAR",
        "contradictions": "CLEAR",
        "findings": [],
        "coverage": [
            {
                "criterion": k,
                "status": "CHECKED",
                "quote": first["text"],
                "reason": "Основание",
            }
            for k in KEYS
        ],
        "transitions": [
            {
                "left_revision_id": first["revision_id"],
                "right_revision_id": second["revision_id"],
                "left_quote": first["text"],
                "right_quote": second["text"],
                "reason": "Связаны",
                "status": "PASS",
            }
        ],
    }

    class Transport:
        def count_tokens(self, *args):
            return 100

        def generate(self, model, family, system, payload, limit, schema):
            if observed is not None:
                observed.append(limit)
            assert "transitions" in schema["properties"]
            assert [s["text"] for s in json.loads(payload)["scenes"]] == [
                first["text"],
                second["text"],
            ]
            assert "connection_id" not in payload
            return SimpleNamespace(
                text=json.dumps(raw), model="resolved-" + model, response_id="fixture"
            )

        def close(self):
            pass

    monkeypatch.setattr(audits, "adapter", lambda _: Transport())
    return base, path + "/quality", first, second, raw, p["id"], b["id"]


def test_chapter_role_budget_and_shared_window(client, monkeypatch):  # noqa: F811
    from bookfactory import capabilities

    observed = []
    _, path, *_ = setup(client, monkeypatch, requested=32000, observed=observed)
    # This scenario exercises a manual limit below the provider's limit.
    binding = (SimpleNamespace(generation=1, provider="openai"),
               SimpleNamespace(input_limit=64000, output_limit=32000), "responses")
    for module in (providers, audits):
        monkeypatch.setattr(module, "get_binding", lambda *_: binding)
    flags = {"output_limit": 24000, "shared_window": 64000}
    monkeypatch.setattr(capabilities, "manual", lambda *_: SimpleNamespace(id=1, flags=flags))

    def run():
        rid = client.post(path).json()["id"]
        audits.audit_chapter.run(rid)
        if client.get(path).json()["reports"][0]["status"] == "queued":
            audits.audit_chapter.run(rid)
        return client.get(path).json()["reports"][0]

    assert run()["status"] == "PASS"
    assert observed == [24000, 8000]
    flags["shared_window"] = 26048
    assert run()["error"] == "context_overflow_required"
    assert observed == [24000, 8000]


def test_literary_journal_preserves_both_synthetic_calls_in_archive(client, monkeypatch, tmp_path):
    import pytest
    from sqlalchemy import select
    from sqlalchemy.orm import sessionmaker
    from bookfactory import chapter_audit_ledger, independent_audits
    from bookfactory.chapter_audit_ledger import ChapterAuditEvidence
    from bookfactory.history import ArchiveHistory
    from test_restore_original_ids import client_for, post_archive

    _, path, *_rest, project, _book = setup(client, monkeypatch)
    audit_id = client.post(path).json()['id']
    audits.audit_chapter.run(audit_id)
    audits.audit_chapter.run(audit_id)
    assert client.get(path).json()['reports'][0]['status'] == 'PASS'
    with client.factory() as db:
        rows = db.scalars(select(ChapterAuditEvidence).where(ChapterAuditEvidence.audit_id == audit_id)).all()
        assert len(rows) == 4
        plans = [row for row in rows if row.kind == 'plan']
        receipts = [row for row in rows if row.kind == 'receipt']
        assert {row.evidence['phase'] for row in plans} == {'primary', 'verification'}
        assert all(row.evidence['transport'] == 'unknown' for row in rows)
        assert {row.evidence['plan_id'] for row in receipts} == {row.id for row in plans}
        audit = db.get(audits.ChapterAudit, audit_id)
        audit.verification_binding = {**audit.verification_binding,
                                      'primary_resolved_model': 'resolved-m', 'resolved_model': 'resolved-v'}
        monkeypatch.setattr(independent_audits, 'verified', lambda *_: True)
        with pytest.raises(ValueError, match='Literary receipt or request does not match'):
            chapter_audit_ledger.verify_literary_live(db, audit)
        db.rollback()
    route = f'/api/v1/projects/{project}/archive-export?include_evidence=true'
    exported = client.get(route)
    assert exported.status_code == 200, exported.text
    target, engine = client_for(tmp_path / 'literary-archive.db')
    try:
        restored = post_archive(target, exported.content)
        assert restored.status_code == 201, restored.text
        with sessionmaker(engine)() as db:
            evidence = db.scalars(select(ArchiveHistory).where(ArchiveHistory.kind == 'chapter_audit_evidence')).all()
            assert len(evidence) == 2
            assert all(row.data['archived_chapter_audit_evidence']['plan']['transport'] == 'unknown' for row in evidence)
            assert not db.scalars(select(ChapterAuditEvidence)).all()
        assert target.get(route).status_code == 200
    finally:
        target.close()
        engine.dispose()


def test_synthetic_segmented_journal_replay_and_tamper(client, monkeypatch, tmp_path):
    """Exercise replay with an explicitly overridden test-only trust boundary."""
    import copy
    import pytest
    from sqlalchemy import select
    from bookfactory import chapter_audit_ledger as ledger, independent_audits, literature

    _, path, first, second, raw, project, _b = setup(client, monkeypatch)
    class SyntheticAdapter:
        def count_tokens(self, _model, material):
            return 100000 if first['text'] in material and second['text'] in material and 'opening' not in material else 100
        def generate(self, model, _family, _system, payload, _limit, _schema):
            scenes = json.loads(payload)['scenes']
            output = copy.deepcopy(raw)
            if len(scenes) == 1:
                output['transitions'] = []
                for item in output['coverage']:
                    item['quote'] = scenes[0]['text']
            return SimpleNamespace(text=json.dumps(output), model='resolved-'+model, response_id='synthetic')
        def close(self): pass
    monkeypatch.setattr(audits, 'adapter', lambda _: SyntheticAdapter())
    audit_id = client.post(path).json()['id']
    for _ in range(6):
        audits.audit_chapter.run(audit_id)
    assert client.get(path).json()['reports'][0]['status'] == 'PASS'
    with client.factory() as db, db.no_autoflush:
        audit = db.get(audits.ChapterAudit, audit_id)
        audit.verification_binding = {**audit.verification_binding,
            'primary_resolved_model': 'resolved-m', 'resolved_model': 'resolved-v'}
        rows = db.scalars(select(ledger.ChapterAuditEvidence).where(ledger.ChapterAuditEvidence.audit_id == audit_id)).all()
        assert len(rows) == 12 and all(row.evidence['transport'] == 'unknown' for row in rows)
        # Test-only modification: no database commit and no real call is claimed.
        for plan in [row for row in rows if row.kind == 'plan' and row.evidence['phase'] == 'verification']:
            plan.evidence = {**plan.evidence, 'binding': audit.verification_binding}
            plan.evidence_sha256 = literature.manifest_hash(plan.evidence)
            receipt = next(row for row in rows if row.kind == 'receipt' and row.fence == plan.fence)
            receipt.evidence = {**receipt.evidence, 'plan_sha256': plan.evidence_sha256}
            receipt.evidence_sha256 = literature.manifest_hash(receipt.evidence)
        monkeypatch.setattr(independent_audits, 'verified', lambda *_: True)
        with pytest.raises(ValueError, match='Literary receipt or request does not match'):
            ledger.verify_literary_live(db, audit)
        monkeypatch.setattr(ledger, 'provider_transport', lambda label: label == 'unknown')
        proof = ledger.verify_literary_live(db, audit)
        assert proof['fences'] == [1, 2, 3, 4, 5, 6] and proof['can_reuse_checks'] is False
        original_primary = audit.primary_report
        audit.primary_report = {**original_primary, 'segments': original_primary['segments'][::-1]}
        with pytest.raises(ValueError):
            ledger.verify_literary_live(db, audit)
        audit.primary_report = original_primary
        old_route = audit.binding
        audit.binding = {**old_route, 'provider': 'gemini'}
        with pytest.raises(ValueError, match='Unsupported literary audit evidence'):
            ledger.verify_literary_live(db, audit)
        audit.binding = old_route
        receipt = next(row for row in rows if row.kind == 'receipt')
        receipt.evidence = {**receipt.evidence, 'response_text': '{}'}
        receipt.evidence_sha256 = literature.manifest_hash(receipt.evidence)
        with pytest.raises(ValueError):
            ledger.verify_literary_live(db, audit)
        db.rollback()
    from sqlalchemy.orm import sessionmaker
    from bookfactory.history import ArchiveHistory
    from test_restore_original_ids import client_for, post_archive
    route = f'/api/v1/projects/{project}/archive-export?include_evidence=true'
    exported = client.get(route)
    assert exported.status_code == 200, exported.text
    target, engine = client_for(tmp_path / 'segments-archive.db')
    try:
        restored = post_archive(target, exported.content)
        assert restored.status_code == 201, restored.text
        with sessionmaker(engine)() as db:
            history = db.scalars(select(ArchiveHistory).where(ArchiveHistory.kind == 'chapter_audit_evidence')).all()
            assert len(history) == 6
            assert all(item.data['archived_chapter_audit_evidence']['plan']['transport'] == 'unknown' for item in history)
            assert not db.scalars(select(ledger.ChapterAuditEvidence)).all()
        assert target.get(route).status_code == 200
    finally:
        target.close()
        engine.dispose()


def test_synthetic_whole_chapter_quote_retry_replay(client, monkeypatch):
    import pytest
    from sqlalchemy import select
    from bookfactory import chapter_audit_ledger as ledger, independent_audits, literature

    _, path, _first, second, raw, _project, _book = setup(client, monkeypatch)
    audit_id = client.post(path).json()['id']
    raw['transitions'][0]['right_quote'] = 'Выдумка'
    audits.audit_chapter.run(audit_id)
    raw['transitions'][0]['right_quote'] = second['text']
    audits.audit_chapter.run(audit_id)
    audits.audit_chapter.run(audit_id)
    assert client.get(path).json()['reports'][0]['status'] == 'PASS'
    with client.factory() as db, db.no_autoflush, monkeypatch.context() as replay:
        audit = db.get(audits.ChapterAudit, audit_id)
        audit.verification_binding = {**audit.verification_binding,
            'primary_resolved_model': 'resolved-m', 'resolved_model': 'resolved-v'}
        entries = db.scalars(select(ledger.ChapterAuditEvidence).where(ledger.ChapterAuditEvidence.audit_id == audit_id)).all()
        plan = next(item for item in entries if item.kind == 'plan' and item.evidence['phase'] == 'verification')
        plan.evidence = {**plan.evidence, 'binding': audit.verification_binding}
        plan.evidence_sha256 = literature.manifest_hash(plan.evidence)
        receipt = next(item for item in entries if item.kind == 'receipt' and item.fence == plan.fence)
        receipt.evidence = {**receipt.evidence, 'plan_sha256': plan.evidence_sha256}
        receipt.evidence_sha256 = literature.manifest_hash(receipt.evidence)
        replay.setattr(independent_audits, 'verified', lambda *_: True)
        with pytest.raises(ValueError, match='Literary receipt or request does not match'):
            ledger.verify_literary_live(db, audit)
        replay.setattr(ledger, 'provider_transport', lambda label: label == 'unknown')
        assert ledger.verify_literary_live(db, audit)['fences'] == [1, 2, 3]
        audit.primary_report = {key: value for key, value in audit.primary_report.items() if key != 'first_invalid'}
        with pytest.raises(ValueError):
            ledger.verify_literary_live(db, audit)
        db.rollback()
def test_whole_chapter_and_freshness(client, monkeypatch):  # noqa: F811
    base, path, first, second, raw, p, b = setup(client, monkeypatch)
    assert client.get(path).json()["reports"] == []

    def queue():
        res = client.post(path)
        assert res.status_code == 202, res.text
        return res.json()["id"]

    def latest():
        return client.get(path).json()["reports"][0]

    def blocked():
        with client.factory() as db:
            return bool(chapters.publication_blockers(db, p, b))

    assert blocked()
    id = queue()
    assert queue() == id
    audits.audit_chapter.run(id)
    row = latest()
    assert row["status"] == "queued" and row["primary_status"] == "PASS"
    audits.audit_chapter.run(id)
    row = latest()
    assert row["status"] == "PASS", row
    assert row["current"] and row["admission_confirmed"]
    assert row["report"]["quality"]["scope"] == "chapter"
    assert row["report"]["coverage"][0]["revision_id"] == first["revision_id"]
    assert not blocked()
    with client.factory.begin() as db:
        audit = db.get(audits.ChapterAudit, id)
        verification = audit.verification_report
        audit.verification_report = {k: v for k, v in verification.items() if k != "independent_review_method"}
    old = latest()
    assert old["current"] and not old["admission_confirmed"]
    with client.factory.begin() as db:
        audit = db.get(audits.ChapterAudit, id)
        audit.verification_report = verification
    with client.factory.begin() as db:
        audit = db.get(audits.ChapterAudit, id)
        audit.verification_report = {**verification, "output": {**verification["output"], "coverage": []}}
        db.flush()
        assert chapters.publication_blockers(db, p, b)
        audit.verification_report = verification
    batch = base + "/books/" + b + "/chapter-quality"
    assert client.post(batch).json()["chapters"][0]["id"] == id
    assert client.post(batch.replace(p, "another")).status_code == 404
    assert client.get(path.replace("/quality", "/branch-audits")).json() == []
    raw["transitions"][0]["status"] = "FAIL"
    rid = queue()
    audits.audit_chapter.run(rid)
    audits.audit_chapter.run(rid)
    assert latest()["status"] == "FAIL" and blocked()
    raw["transitions"][0]["right_quote"] = "Выдумка"
    retry_id = queue()
    audits.audit_chapter.run(retry_id)
    assert latest()["status"] == "queued"
    audits.audit_chapter.run(retry_id)
    audits.audit_chapter.run(retry_id)
    audits.audit_chapter.run(retry_id)
    assert latest()["status"] == "INCONCLUSIVE"
    assert latest()["report"]["first_invalid"]
    raw["transitions"] = []
    rid = queue()
    audits.audit_chapter.run(rid)
    audits.audit_chapter.run(rid)
    assert latest()["status"] == "INCONCLUSIVE"
    id = queue()
    with client.factory.begin() as db:
        fence = audits.claim(db, id)["fence"]
    assert (
        client.put(
            base + "/scenes/" + second["id"],
            json={"expected_revision_id": second["revision_id"], "text": "Новый текст"},
        ).status_code
        == 200
    )
    with client.factory.begin() as db:
        audits.complete(db, id, fence, report=raw)
    assert (
        latest()["status"] == "paused_stale" and not latest()["current"] and blocked()
    )


def test_protect_snapshot_atomic(client, monkeypatch):  # noqa: F811
    _base, path, first, second, _, p, _b = setup(client, monkeypatch)
    revisions = {s["id"]: s["revision_id"] for s in (first, second)}
    lock = path + "/protect"
    assert (
        client.post(
            lock, json={"expected_revisions": {second["id"]: "stale"}}
        ).status_code
        == 409
    )
    assert not any(s["locked"] for s in client.get(path).json()["scenes"])
    assert client.post(lock, json={"expected_revisions": revisions, "scene_id": first["id"]}).json() == {"protected": 1}
    for count in (1, 0):
        assert client.post(lock, json={"expected_revisions": revisions}).json() == {"protected": count}
    assert all(s["locked"] for s in client.get(path).json()["scenes"])
    assert client.post(lock.replace(p, "another"), json={"expected_revisions": revisions}).status_code == 404


def test_second_stage_unknown_preserves_primary_without_retry(client, monkeypatch):  # noqa: F811
    from bookfactory.adapters import ProviderError

    _, path, _, _, raw, p, b = setup(client, monkeypatch)
    seen = []
    class Transport:
        def count_tokens(self, *_): return 100
        def generate(self, model, family, system, payload, limit, schema):
            seen.append((model, json.loads(payload), system))
            if model == 'v':
                raise ProviderError('unknown_remote_outcome')
            return SimpleNamespace(text=json.dumps(raw), model='first', response_id='first-response')
        def close(self): pass
    monkeypatch.setattr(audits, 'adapter', lambda _: Transport())
    rid = client.post(path).json()['id']
    audits.audit_chapter.run(rid)
    waiting = client.get(path).json()['reports'][0]
    assert waiting['status'] == 'queued' and waiting['primary_status'] == 'PASS'
    assert waiting['report']['quality']['scope'] == 'chapter'
    audits.audit_chapter.run(rid)
    stopped = client.get(path).json()['reports'][0]
    assert stopped['status'] == 'unknown_remote_outcome'
    assert stopped['verification_status'] == 'unknown_remote_outcome'
    assert stopped['report'] == waiting['report']
    assert 'previous_audit' not in seen[-1][1]
    assert json.dumps(waiting['report']) not in json.dumps(seen[-1][1])
    assert 'предыдущий отчёт' not in seen[-1][2]
    audits.audit_chapter.run(rid)
    assert len(seen) == 2
    with client.factory.begin() as db:
        assert chapters.publication_blockers(db, p, b)


def test_equal_actual_models_never_qualify_as_independent(client, monkeypatch):  # noqa: F811
    _, path, _, _, raw, p, b = setup(client, monkeypatch)
    class Transport:
        def count_tokens(self, *_): return 100
        def generate(self, *_): return SimpleNamespace(text=json.dumps(raw), model='same-actual', response_id='r')
        def close(self): pass
    monkeypatch.setattr(audits, 'adapter', lambda _: Transport())
    rid = client.post(path).json()['id']
    audits.audit_chapter.run(rid)
    audits.audit_chapter.run(rid)
    row = client.get(path).json()['reports'][0]
    assert row['status'] == 'INCONCLUSIVE'
    assert row['primary_status'] == row['verification_status'] == 'PASS'
    assert row['report'] and row['verification_report']
    with client.factory.begin() as db:
        assert chapters.publication_blockers(db, p, b)


def test_second_model_route_changes_before_claim_fail_closed(client, monkeypatch):  # noqa: F811
    from bookfactory import independent_audits
    _, path, _, _, _, _, _ = setup(client, monkeypatch)
    rid = client.post(path).json()['id']
    audits.audit_chapter.run(rid)
    before = client.get(path).json()['reports'][0]
    assert before['status'] == 'queued'
    monkeypatch.setattr(independent_audits, 'current', lambda *_: False)
    audits.audit_chapter.run(rid)
    row = client.get(path).json()['reports'][0]
    assert row['status'] == 'paused_stale' and row['report'] == before['report']


def test_preflight_rejects_resolved_alias_of_same_model(client, monkeypatch):  # noqa: F811
    _, path, _, _, _, _, _ = setup(client, monkeypatch)
    binding = (SimpleNamespace(generation=1, provider='openai'),
               SimpleNamespace(input_limit=64000, output_limit=8000, probes={'resolved/responses': 'same-model'}),
               'responses')
    monkeypatch.setattr(providers, 'get_binding', lambda *_: binding)
    monkeypatch.setattr(audits, 'get_binding', lambda *_: binding)
    response = client.post(path)
    assert response.status_code == 409


def test_segmented_chapter_queue_and_replay(client, monkeypatch):  # noqa: F811
    import copy

    _, path, first, second, raw, p, b = setup(client, monkeypatch)
    calls = []
    block = False

    class Transport:
        def count_tokens(self, model, material):
            return (
                100000
                if model != "v" and first["text"] in material
                and second["text"] in material
                and "opening" not in material
                else 100
            )

        def generate(self, model, family, system, payload, limit, schema):
            scenes = json.loads(payload)["scenes"]
            calls.append(scenes)
            out = copy.deepcopy(raw)
            if len(scenes) == 1:
                out["transitions"] = []
                if block and scenes[0]["text"] == first["text"]:
                    out["contradictions"] = "ISSUES"
                    out["findings"] = [
                        dict(
                            criterion="plot",
                            severity="HIGH",
                            quote=first["text"],
                            explanation="Разрыв",
                            recommendation="Сверить",
                        )
                    ]
                for item in out["coverage"]:
                    item["quote"] = "Выдумка" if len(calls) == 1 else scenes[0]["text"]
            elif "opening" in scenes[0]:
                assert [s["opening"] for s in scenes] == [first["text"], second["text"]]
                assert all(s["review"]["coverage"] for s in scenes)
            return SimpleNamespace(
                text=json.dumps(out), model="resolved-" + model, response_id="fixture"
            )

        def close(self):
            pass

    monkeypatch.setattr(audits, "adapter", lambda _: Transport())
    rid = client.post(path).json()["id"]
    for expected in ["queued", "queued", "queued", "queued", "PASS"]:
        audits.audit_chapter.run(rid)
        row = client.get(path).json()["reports"][0]
        assert row["status"] == expected, row
    assert len(calls) == 5
    assert row["report"]["segments"][0]["first_invalid"]
    from sqlalchemy import select
    from bookfactory.chapter_audit_ledger import ChapterAuditEvidence
    with client.factory() as db:
        attempts = db.scalars(select(ChapterAuditEvidence).where(ChapterAuditEvidence.audit_id == rid)).all()
        assert len(attempts) == 10
        assert {item.fence for item in attempts} == {1, 2, 3, 4, 5}
        assert all(item.evidence['transport'] == 'unknown' for item in attempts)
    # Replay a bounded invalid-quote retry with synthetic fixtures only. The
    # production trust rule rejects this adapter's unknown transport.
    import pytest
    from bookfactory import chapter_audit_ledger as ledger, independent_audits, literature
    with client.factory() as db, db.no_autoflush, monkeypatch.context() as replay:
        audit = db.get(audits.ChapterAudit, rid)
        audit.verification_binding = {**audit.verification_binding,
            'primary_resolved_model': 'resolved-m', 'resolved_model': 'resolved-v'}
        entries = db.scalars(select(ChapterAuditEvidence).where(ChapterAuditEvidence.audit_id == rid)).all()
        for plan in [item for item in entries if item.kind == 'plan' and item.evidence['phase'] == 'verification']:
            plan.evidence = {**plan.evidence, 'binding': audit.verification_binding}
            plan.evidence_sha256 = literature.manifest_hash(plan.evidence)
            receipt = next(item for item in entries if item.kind == 'receipt' and item.fence == plan.fence)
            receipt.evidence = {**receipt.evidence, 'plan_sha256': plan.evidence_sha256}
            receipt.evidence_sha256 = literature.manifest_hash(receipt.evidence)
        replay.setattr(independent_audits, 'verified', lambda *_: True)
        with pytest.raises(ValueError, match='Literary receipt or request does not match'):
            ledger.verify_literary_live(db, audit)
        replay.setattr(ledger, 'provider_transport', lambda label: label == 'unknown')
        assert ledger.verify_literary_live(db, audit)['fences'] == [1, 2, 3, 4, 5]
        original = audit.primary_report
        changed = copy.deepcopy(original)
        changed['segments'][0].pop('first_invalid')
        audit.primary_report = changed
        with pytest.raises(ValueError):
            ledger.verify_literary_live(db, audit)
        db.rollback()
    with client.factory.begin() as db:
        assert not chapters.publication_blockers(db, p, b)
        audit = db.get(audits.ChapterAudit, rid)
        audit.report = {**audit.report, "segments": audit.report["segments"][::-1]}
        assert chapters.publication_blockers(db, p, b)

    block = True
    rid = client.post(path).json()["id"]
    for _ in range(4):
        audits.audit_chapter.run(rid)
    row = client.get(path).json()["reports"][0]
    assert row["status"] == "FAIL"
    assert row["report"]["quality"]["checks"]["contradictions"] == "ISSUES"
    assert (
        row["report"]["quality"]["evidence"][0]["revision_id"] == first["revision_id"]
    )

    # A single scene that cannot fit must never be silently cut.
    monkeypatch.setattr(Transport, "count_tokens", lambda *_: 100000)
    rid = client.post(path).json()["id"]
    audits.audit_chapter.run(rid)
    row = client.get(path).json()["reports"][0]
    assert row["status"] == "paused_provider"
    assert len(calls) == 9
