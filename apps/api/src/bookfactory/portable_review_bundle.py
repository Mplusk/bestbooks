"""Verify historical review calls without treating an archive as current canon.

The archive must retain exact model inputs, route identities and outputs. A
stored PASS, digest, or author's claim is not a substitute for those calls.
This module does not import history or authorise accepting any fact.
"""

from types import SimpleNamespace
import copy

from fastapi import HTTPException

from .literature import manifest_hash, scene_step_identity


def _run_dict(obj):
    if not obj or not isinstance(obj.routing, dict) or not isinstance(obj.routing.get("bindings"), dict):
        raise ValueError("Исходный запуск отсутствует")
    configuration = obj.routing.get("configuration", {})
    configuration = {key: copy.deepcopy(configuration[key]) for key in ("limits", "prompts", "output_schemas") if key in configuration}
    return {"id": obj.id, "project_id": obj.project_id, "scene_id": obj.scene_id,
            "kind": obj.kind, "status": obj.status, "source": copy.deepcopy(obj.source),
            "routing": {"bindings": copy.deepcopy(obj.routing["bindings"]), "configuration": configuration},
            "steps": copy.deepcopy(obj.steps), "instructions": obj.instructions}


def verify(bundle, revision_text):
    """Revalidate a frozen candidate and its two independent review runs.

    Reuse is checked against the single original provider run and frozen
    extractor input, configuration, bindings, facts and revision.
    """
    from .correction_snapshot_review import verify as parent_verify
    from .corrected_span_coverage import verify as derivative_verify
    from .omission_provenance import validate_portable_proofs

    def reject():
        raise ValueError("Не подтверждены переносимые ответы моделей")

    try:
        if not isinstance(bundle, dict) or set(bundle) != {
            "proof_id", "record", "snapshot", "original_report", "proof", "extractor_run", "origin_run", "parent_run", "derivative_run"
        }:
            reject()
        if not isinstance(bundle["proof_id"], str) or not bundle["proof_id"]:
            reject()
        record, snapshot, original_report = bundle["record"], bundle["snapshot"], bundle["original_report"]
        proof = bundle["proof"]
        if not isinstance(revision_text, str) or not isinstance(record, dict) or not isinstance(snapshot, dict):
            reject()
        validate_portable_proofs(record, snapshot, [proof])
        evidence = proof["evidence"]
        if (not isinstance(original_report, dict) or original_report.get("id") != record.get("validation_id")
            or original_report.get("project_id") != record.get("project_id")
            or original_report.get("scene_id") != record.get("scene_id")
            or original_report.get("revision_id") != record.get("revision_id")
            or not isinstance(original_report.get("coverage"), dict)
            or original_report["coverage"].get("extraction_snapshot_v1") != snapshot):
            reject()
        from .literature import digest as revision_digest
        revision = SimpleNamespace(id=record["revision_id"], scene_id=record["scene_id"], text=revision_text,
                                   sha256=revision_digest(revision_text))
        runs = []
        for key in ("extractor_run", "parent_run", "derivative_run"):
            raw = bundle[key]
            if not isinstance(raw, dict) or set(raw) != {"id", "project_id", "scene_id", "kind", "status", "source", "routing", "steps", "instructions"}:
                reject()
            if raw["project_id"] != record["project_id"] or raw["scene_id"] != record["scene_id"]:
                reject()
            runs.append(SimpleNamespace(**raw))
        original, parent, derivative = runs
        if (original.id != snapshot.get("review_run_id")
            or parent.id != evidence.get("parent_review_run_id") or derivative.id != evidence.get("derivative_review_run_id")
            or not isinstance(original.source, dict) or manifest_hash(original.source) != snapshot.get("source_manifest_hash")):
            reject()
        if (not isinstance(parent.source, dict) or not isinstance(derivative.source, dict)
            or {k: v for k, v in parent.source.items() if k != "correction_snapshot"} != original.source
            or {k: v for k, v in derivative.source.items()
                if k not in {"correction_snapshot", "corrected_span_method", "omission_proposal_versions"}} != original.source):
            reject()
        wanted = manifest_hash(original.source)
        extraction = [s for s in original.steps if isinstance(s, dict) and s.get("role") == "extractor"
                      and s.get("status") in {"succeeded", "reused"} and s.get("target_revision_id") == revision.id]
        finals = [s for s in original.steps if isinstance(s, dict) and s.get("role") == "final_validate"
                  and isinstance(s.get("output"), dict) and s["output"].get("id") == original_report["id"]
                  and s["output"].get("coverage") == original_report["coverage"]]
        if (len(extraction) != 1 or len(finals) != 1
            or extraction[0].get("output") != snapshot.get("original_output")
            or extraction[0].get("extraction", {}).get("ids") != snapshot.get("original_fact_ids")):
            reject()
        step = extraction[0]
        from .extraction_quotes import verify as verify_selected_quotes, verify_input
        if not verify_selected_quotes(revision_text, step):
            reject()
        origin_data = bundle["origin_run"]
        if step["status"] == "succeeded":
            if (origin_data is not None or snapshot.get("origin_run_id") != original.id
                or step.get("source_manifest_hash") != wanted
                or not verify_input(original, step)
                or not scene_step_identity(original, "extractor", step)):
                reject()
        else:
            from .jobs import reusable_extraction, reusable_extractor_identity, reusable_source_status
            from .literature import Fact, Revision
            import hashlib

            if (not isinstance(origin_data, dict) or set(origin_data) != set(bundle["extractor_run"])
                or origin_data.get("id") in {None, original.id, parent.id, derivative.id}
                or origin_data.get("id") != snapshot.get("origin_run_id")
                or origin_data.get("id") != step.get("origin_run_id")):
                reject()
            origin = SimpleNamespace(**origin_data)
            raw_facts, fact_ids = snapshot["original_output"].get("facts"), snapshot.get("original_fact_ids")
            if not isinstance(raw_facts, list) or not isinstance(fact_ids, list) or len(raw_facts) != len(fact_ids):
                reject()
            facts = {}
            for fact_id, raw in zip(fact_ids, raw_facts):
                if not isinstance(raw, dict) or not isinstance(raw.get("quote"), str) or revision_text.count(raw["quote"]) != 1:
                    reject()
                quote = raw["quote"]
                start = revision_text.index(quote)
                facts[fact_id] = SimpleNamespace(**{key: raw.get(key) for key in
                    ("subject", "predicate", "value", "quote", "modality", "holder", "basis_event_id")},
                    project_id=record["project_id"], source_revision_id=revision.id, source_type="model_extraction",
                    start_offset=start, end_offset=start + len(quote), quote_sha256=hashlib.sha256(quote.encode()).hexdigest())
            class EvidenceDB:
                def get(self, cls, key):
                    return revision if cls is Revision and key == revision.id else facts.get(key) if cls is Fact else None
            source_step = reusable_extraction(EvidenceDB(), origin, original)
            if (not reusable_source_status(origin) or not source_step or not reusable_extractor_identity(origin, source_step)
                or step != dict(source_step, status="reused", origin_run_id=origin.id,
                                reused_for_manifest_hash=wanted)):
                reject()
        for role in ("snapshot_reviewer_a", "snapshot_reviewer_b"):
            if parent.routing.get("bindings", {}).get(role, {}).get("provider") not in {"openai", "deepseek", "gigachat", "ollama"}:
                reject()
        if parent_verify(parent, snapshot, revision, wanted) != evidence.get("snapshot_hash"):
            reject()
        derived = derivative.source.get("correction_snapshot")
        if (not isinstance(derived, dict) or derived.get("parent_snapshot_hash") != snapshot.get("snapshot_hash")
            or derivative_verify(derivative, derived, revision) != proof["review_report"]["coverage"].get("corrected_span_coverage")
            or derived.get("snapshot_hash") != evidence.get("derivative_hash")
            or evidence.get("effective_fact") not in derived.get("effective_facts", [])):
            reject()
    except (HTTPException, KeyError, TypeError, AttributeError, IndexError, ValueError) as exc:
        raise ValueError("Не подтверждены переносимые ответы моделей") from exc
    return True


def capture(db, row, proposal_record, snapshot, original_report, revision):
    """Freeze a reviewed proof after recomputing its live provenance.

    Original extraction reuse retains its one-hop origin and frozen input
    configuration. Never strip inputs that participate in hashes.
    """
    from .jobs import Run
    from .literature import Validation
    from .omission_provenance import read

    read(db, row.project_id, row.scene_id, row.id)
    evidence = copy.deepcopy(row.evidence)
    report = db.get(Validation, row.review_report_id)
    if not report:
        raise ValueError("Отчёт проверки отсутствует")
    def report_dict(obj):
        return {key: copy.deepcopy(getattr(obj, key)) for key in
                ("id", "project_id", "scene_id", "revision_id", "status", "coverage", "issues")}
    def run_dict(id):
        obj = db.get(Run, id)
        return _run_dict(obj)
    bundle = {"proof_id": row.id, "record": copy.deepcopy(proposal_record), "snapshot": copy.deepcopy(snapshot),
              "original_report": copy.deepcopy(original_report),
              "proof": {"evidence": evidence, "evidence_hash": row.evidence_hash, "review_report": report_dict(report)},
              "extractor_run": run_dict(snapshot.get("review_run_id")),
              "origin_run": (run_dict(snapshot.get("origin_run_id"))
                             if snapshot.get("origin_run_id") != snapshot.get("review_run_id") else None),
              "parent_run": run_dict(evidence.get("parent_review_run_id")),
              "derivative_run": run_dict(evidence.get("derivative_review_run_id"))}
    verify(bundle, revision.text)
    return bundle


def verify_intention(bundle, run_data, revision_text):
    """Verify historical intention identities and independent model responses.

    IDs remain the original IDs. This is not a mapping into a restored project
    and cannot by itself authorise a canonical fact.
    """
    from .intention_review import verify as review_intention
    from .intentions import validate_entities
    from .semantic import Entity

    try:
        verify(bundle, revision_text)
        if not isinstance(run_data, dict) or set(run_data) != set(bundle["extractor_run"]):
            raise ValueError("invalid run")
        run = SimpleNamespace(**run_data)
        source = run.source
        if not isinstance(source, dict):
            raise ValueError("invalid source")
        context = source.get("intention_review_context")
        original_source = bundle["extractor_run"]["source"]
        if ({k: v for k, v in source.items() if k not in {
                "intention_evidence", "intention_fact", "intention_entities", "intention_review_context"}} != original_source
            or not isinstance(context, dict) or context != {
                "validation_id": bundle["record"]["validation_id"],
                "parent_review_run_id": bundle["parent_run"]["id"],
                "derivative_run_id": bundle["derivative_run"]["id"],
                "proposal_id": bundle["record"]["id"]}):
            raise ValueError("stale source")
        fact = source.get("intention_fact")
        derivative = bundle["derivative_run"]["source"]["correction_snapshot"]
        if not isinstance(fact, dict) or fact not in derivative.get("effective_facts", []):
            raise ValueError("unknown intention")
        entities = source.get("intention_entities")
        intent = fact.get("intention")
        if not isinstance(entities, dict) or set(entities) != {"actor", "object", "recipient"} or not isinstance(intent, dict):
            raise ValueError("invalid identities")
        refs = {"actor": "actor_entity_id", "object": "object_entity_id", "recipient": "recipient_entity_id"}
        by_id = {}
        for role, key in refs.items():
            item = entities[role]
            if (not isinstance(item, dict) or set(item) != {"id", "name", "aliases", "kind"}
                or item["id"] != intent.get(key) or not isinstance(item["name"], str)
                or not isinstance(item["aliases"], list) or any(not isinstance(x, str) for x in item["aliases"])):
                raise ValueError("invalid identity")
            existing = by_id.get(item["id"])
            if existing is not None and existing != item:
                raise ValueError("ambiguous identity")
            by_id[item["id"]] = item
        class EvidenceDB:
            def get(self, cls, key):
                return SimpleNamespace(**by_id[key], project_id=run.project_id) if cls is Entity and key in by_id else None
        validate_entities(EvidenceDB(), run.project_id, fact["subject_entity_id"], intent, fact["quote"], revision_text)
        revision = SimpleNamespace(id=bundle["record"]["revision_id"], scene_id=bundle["record"]["scene_id"], text=revision_text)
        return review_intention(run, revision, fact)
    except (HTTPException, KeyError, TypeError, AttributeError, IndexError, ValueError) as exc:
        raise ValueError("Не подтверждены переносимые ответы о намерении") from exc


def capture_intention(db, run_id, bundle, revision_text):
    """Capture only a currently reproducible intention review into a bundle."""
    from .intention_source import build
    from .intention_review import verify as review_intention
    from .jobs import Run

    run = db.get(Run, run_id)
    if not run or not isinstance(run.source, dict):
        raise ValueError("Запуск проверки намерения отсутствует")
    source, args = build(db, run.project_id, run.scene_id, run.source.get("intention_review_context"))
    if source != run.source:
        raise ValueError("Источник проверки намерения устарел")
    review_intention(run, *args)
    data = _run_dict(run)
    verify_intention(bundle, data, revision_text)
    return data


def verify_canonical(original, revision_text):
    """Verify historical canonical intent as original-ID evidence, never live state."""
    import hashlib
    try:
        if not isinstance(original, dict) or set(original) != {"link", "fact", "commit", "acceptance_report"}:
            raise ValueError("bad canonical record")
        link, fact, commit, report = (original[k] for k in ("link", "fact", "commit", "acceptance_report"))
        if not all(isinstance(item, dict) for item in (link, fact, commit, report)):
            raise ValueError("bad canonical fields")
        evidence, coverage = link.get("evidence"), report.get("coverage")
        if not isinstance(evidence, dict) or not isinstance(coverage, dict):
            raise ValueError("bad canonical evidence")
        bundle, intent_run = evidence.get("proof_bundle"), evidence.get("intention_review_run")
        verify(bundle, revision_text)
        verdict = verify_intention(bundle, intent_run, revision_text)
        proof, atom = bundle["proof"]["evidence"], bundle["proof"]["evidence"]["effective_fact"]
        intent = atom.get("intention")
        actor = intent_run["source"]["intention_entities"]["actor"]
        quote = atom.get("quote")
        if (not isinstance(intent, dict) or not isinstance(quote, str) or not quote or revision_text.count(quote) != 1
            or manifest_hash(evidence) != link.get("evidence_hash")
            or any(link.get(key) != bundle["record"].get(key) for key in ("project_id", "scene_id", "revision_id"))
            or link.get("proof_id") != bundle.get("proof_id") or link.get("fact_id") != fact.get("id")
            or link.get("commit_id") != commit.get("id") or link.get("scene_id") != fact.get("source_scene_id")
            or any(link.get(k) != fact.get(k) for k in ("project_id",))
            or fact.get("source_revision_id") != link.get("revision_id")
            or fact.get("source_type") != "omission_correction" or fact.get("status") != "accepted"
            or fact.get("predicate") != "intention" or fact.get("modality") != "narrated_intention"
            or fact.get("subject") != actor.get("name") or fact.get("holder") != actor.get("name")
            or fact.get("basis_event_id") is not None or fact.get("value") != atom.get("value")
            or fact.get("quote") != quote or fact.get("start_offset") != revision_text.index(quote)
            or fact.get("end_offset") != revision_text.index(quote) + len(quote)
            or fact.get("quote_sha256") != hashlib.sha256(quote.encode()).hexdigest()
            or evidence.get("fact_id") != fact.get("id") or evidence.get("commit_id") != commit.get("id")
            or evidence.get("report_id") != report.get("id") or evidence.get("proof_id") != bundle.get("proof_id")
            or evidence.get("reviewed_evidence_hash") != bundle["proof"].get("evidence_hash")
            or evidence.get("intention_review_run_id") != intent_run.get("id")
            or verdict.get("fact_hash") != manifest_hash(atom)
            or report.get("status") != "PASS" or coverage.get("kind") != "omission_acceptance_v1"
            or coverage.get("not_run") != [] or coverage.get("base_canon_head_id") != commit.get("parent_id")
            or manifest_hash({k: v for k, v in coverage.items() if k != "evidence_hash"}) != coverage.get("evidence_hash")
            or proof.get("base_canon_head_id") != commit.get("parent_id")
            or proof.get("source_manifest_hash") != coverage.get("source_manifest_hash")
            or commit.get("project_id") != link.get("project_id")
            or commit.get("scene_id") != link.get("scene_id") or commit.get("revision_id") != link.get("revision_id")
            or commit.get("validation_id") != report.get("id") or fact.get("id") not in commit.get("fact_ids", [])
            or commit.get("snapshot", {}).get(link.get("scene_id"), {}).get("accepted_revision_id") != link.get("revision_id")
            or any(report.get(k) != link.get(k) for k in ("project_id", "scene_id", "revision_id"))
            or not isinstance(report.get("issues"), list)
            or any(not isinstance(issue, dict) or issue.get("severity") in {"major", "blocker"} for issue in report["issues"])):
            raise ValueError("invalid canonical intent")
        approvals = coverage.get("approved_omissions")
        if (not isinstance(approvals, list) or not isinstance(coverage.get("approved_omission_proof_ids"), list)
            or not isinstance(coverage.get("canon_fact_ids"), list)
            or any(not isinstance(item, dict) for item in approvals)
            or any(not isinstance(item.get("proof_id"), str) or not item["proof_id"]
                   or not isinstance(item.get("fact_id"), str) or not item["fact_id"] for item in approvals)
            or len({item["proof_id"] for item in approvals}) != len(approvals)
            or len({item["fact_id"] for item in approvals}) != len(approvals)
            or coverage["approved_omission_proof_ids"] != [item["proof_id"] for item in approvals]
            or coverage["canon_fact_ids"] != [item["fact_id"] for item in approvals]
            or link["proof_id"] not in coverage["approved_omission_proof_ids"]
            or fact["id"] not in coverage["canon_fact_ids"]):
            raise ValueError("invalid approvals")
        matches = [item for item in approvals if isinstance(item, dict)
                   and item.get("proof_id") == link["proof_id"] and item.get("fact_id") == fact["id"]
                   and item.get("effective_fact_hash") == manifest_hash(atom)
                   and item.get("intention_review_run_id") == intent_run.get("id")
                   and item.get("intention_review_source_hash") == manifest_hash(intent_run["source"])
                   and item.get("actor_entity_id") == intent.get("actor_entity_id")
                   and item.get("object_entity_id") == intent.get("object_entity_id")
                   and item.get("recipient_entity_id") == intent.get("recipient_entity_id")
                   and item.get("proof_bundle") == bundle and item.get("intention_review_run") == intent_run]
        if len(matches) != 1:
            raise ValueError("invalid canonical approval")
    except (HTTPException, KeyError, TypeError, AttributeError, IndexError, ValueError) as exc:
        raise ValueError("Не подтверждено переносимое происхождение канонического намерения") from exc
    return True


def canonical_passport(original, revision_text):
    """Freeze verified original evidence under a stable, content-derived ID.

    The passport records original IDs and does not attest any mapping to a
    restored project's rows. It must not be used to activate imported canon.
    """
    import uuid

    verify_canonical(original, revision_text)
    evidence = copy.deepcopy(original)
    digest = manifest_hash(evidence)
    identity = str(uuid.uuid5(uuid.NAMESPACE_URL, "bookfactory:canonical-intention:v1:" + digest))
    return {"format": "canonical-intention-v1", "id": identity,
            "evidence_sha256": digest, "evidence": evidence}


def verify_canonical_passport(passport, revision_text):
    """Recheck content and provenance without interpreting local database IDs."""
    if not isinstance(passport, dict) or set(passport) != {"format", "id", "evidence_sha256", "evidence"}:
        raise ValueError("Некорректный паспорт канонического намерения")
    if passport.get("format") != "canonical-intention-v1":
        raise ValueError("Неизвестный формат паспорта канонического намерения")
    expected = canonical_passport(passport.get("evidence"), revision_text)
    if passport != expected:
        raise ValueError("Паспорт не соответствует сохранённым доказательствам")
    return True


def verify_local_canonical_view(passport, revision_text, trusted_ids, local_view):
    """Compare complete local rows with a passport using a trusted ID mapping.

    The caller must establish that every pair belongs to the appropriate
    project and record type. An archive-provided mapping is not trusted.
    This comparison alone must never enable import or activate canon.
    """
    from .archive_full import remap_refs

    verify_canonical_passport(passport, revision_text)
    if (not isinstance(trusted_ids, dict) or not trusted_ids
        or any(not isinstance(k, str) or not k or not isinstance(v, str) or not v
               for k, v in trusted_ids.items())
        or len(set(trusted_ids.values())) != len(trusted_ids)):
        raise ValueError("Некорректное сопоставление идентификаторов")
    if not isinstance(local_view, dict) or set(local_view) != {"fact", "commit", "acceptance_report"}:
        raise ValueError("Неполное представление локальной истории")
    evidence = passport["evidence"]
    # Require the root identities to be remapped. Nested IDs are checked by
    # full structural equality and by the caller's independently trusted map.
    for value in (evidence["fact"]["id"], evidence["commit"]["id"],
                  evidence["acceptance_report"]["id"], evidence["link"]["project_id"],
                  evidence["link"]["scene_id"], evidence["link"]["revision_id"]):
        if value not in trusted_ids:
            raise ValueError("В сопоставлении отсутствует обязательная ссылка")
    expected = {key: remap_refs(evidence[key], trusted_ids) for key in local_view}
    if local_view != expected:
        raise ValueError("Локальная история не соответствует исходным доказательствам")
    return True
