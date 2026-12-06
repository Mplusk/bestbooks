"""Atomic internal application of already verified assertion corrections.

No HTTP endpoint calls this yet. The caller owns the outer transaction. This
does not support omitted events; a complete reviewed event contract is needed.
"""

import hashlib

from fastapi import HTTPException
from sqlalchemy import select

from .branches import Branch, BranchHead, CanonCommit
from .literature import Fact, Revision, Scene, Validation, project, uid


def apply(db, project_id, scene_id, expected_revision_id, expected_canon_head_id,
          validation_id, snapshot_review_run_id, items):
    """Append corrections without replacing any accepted fact or scene head.

    All evidence is independently rechecked by stage_correction_provenance;
    savepoint rollback covers the facts, provenance, commit and branch head.
    Each item contains preallocated fact_id, decision_id, original_fact_id.
    """
    from .anchor_local_certificate import chain_to_scene
    from .decision_canon import stage_correction_provenance
    from .revalidation import enqueue_snapshot_change
    from .semantic import Entity
    from .temporal_facts import assert_no_temporal_conflicts, fact_identity_factory

    def reject(message="Исправление канона требует актуальной проверки"):
        raise HTTPException(409, message)

    with db.begin_nested():
        project(db, project_id, writable=True)
        from .canon_fact_link import require_no_active_carry
        require_no_active_carry(db, project_id, expected_revision_id)
        branch = db.scalar(select(Branch).where(Branch.project_id == project_id,
            Branch.is_main.is_(True)).with_for_update())
        scene = db.scalar(select(Scene).where(Scene.id == scene_id,
            Scene.project_id == project_id).with_for_update())
        if not branch or branch.archived or not scene:
            reject()
        head = db.scalar(select(BranchHead).where(BranchHead.branch_id == branch.id,
            BranchHead.scene_id == scene_id).with_for_update())
        revision = db.get(Revision, expected_revision_id)
        report = db.get(Validation, validation_id)
        if (branch.canon_head_id != expected_canon_head_id or not expected_canon_head_id
            or not head or head.accepted_revision_id != expected_revision_id
            or head.draft_revision_id != expected_revision_id
            or scene.revision_id != expected_revision_id or scene.accepted_revision_id != expected_revision_id
            or not revision or revision.scene_id != scene_id or not report
            or report.project_id != project_id or report.scene_id != scene_id
            or report.revision_id != expected_revision_id or report.status != "PASS"
            or not isinstance(report.coverage, dict) or report.coverage.get("not_run") != []
            or report.coverage.get("base_canon_head_id") != expected_canon_head_id):
            reject("Ревизия, проверка или канон изменились")
        old = list(db.scalars(select(Fact).where(Fact.project_id == project_id,
            Fact.source_revision_id == expected_revision_id, Fact.status == "accepted").with_for_update()))
        old_ids = [f.id for f in old]
        cursor, seen, previous_scene_commit = branch.canon_head_id, set(), None
        while cursor and cursor not in seen:
            seen.add(cursor)
            node = db.get(CanonCommit, cursor)
            if not node or node.project_id != project_id or node.branch_id != branch.id:
                reject("Повреждена цепочка канона")
            if node.scene_id == scene_id:
                previous_scene_commit = node
                break
            cursor = node.parent_id
        if (not previous_scene_commit or previous_scene_commit.revision_id != expected_revision_id
            or not isinstance(previous_scene_commit.fact_ids, list)
            or len(previous_scene_commit.fact_ids) != len(set(previous_scene_commit.fact_ids))
            or set(previous_scene_commit.fact_ids) != set(old_ids)):
            reject("Состав прежнего канона сцены изменился")
        if not old_ids or len(old_ids) != len(set(old_ids)) or any(
            not chain_to_scene(db, branch, scene_id, expected_revision_id, f.id) for f in old
        ):
            reject("Прежний канон сцены не подтверждён")
        if not isinstance(items, list) or not items or len(items) > 100:
            reject()
        proposals = report.coverage.get("decision_proposals")
        allowed = report.coverage.get("canon_fact_ids")
        if not isinstance(proposals, list) or not isinstance(allowed, list):
            reject()
        new_ids = []
        rows = []
        for item in items:
            if not isinstance(item, dict) or set(item) != {"fact_id", "decision_id", "original_fact_id"}:
                reject()
            fact_id = item["fact_id"]
            if (not isinstance(fact_id, str) or not fact_id or len(fact_id) > 36
                or fact_id in old_ids or fact_id in new_ids or fact_id not in allowed or db.get(Fact, fact_id)):
                reject()
            matches = [p for p in proposals if isinstance(p, dict) and p.get("kind") == "correct_assertion"
                       and p.get("decision_id") == item["decision_id"]
                       and p.get("original_fact_id") == item["original_fact_id"]]
            # This narrow first implementation accepts one atom per decision.
            if len(matches) != 1:
                reject()
            candidate = matches[0]
            entity = db.get(Entity, candidate.get("entity_id"))
            holder = db.get(Entity, candidate.get("holder_entity_id")) if candidate.get("holder_entity_id") else None
            quote = candidate.get("quote")
            if (not entity or entity.project_id != project_id or (holder and holder.project_id != project_id)
                or (candidate.get("holder_entity_id") and not holder)
                or not isinstance(quote, str) or not quote or revision.text.count(quote) != 1
                or not isinstance(candidate.get("predicate"), str) or not candidate["predicate"].strip()
                or not isinstance(candidate.get("value"), str) or not candidate["value"].strip()):
                reject()
            start = revision.text.index(quote)
            fact = Fact(id=fact_id, project_id=project_id, subject=entity.name,
                predicate=candidate["predicate"], value=candidate["value"], source_type="author_correction",
                # Do not expose it through the old context before provenance
                # has been checked and the new canon head is installed.
                status="proposal", source_revision_id=revision.id, quote=quote,
                quote_sha256=hashlib.sha256(quote.encode()).hexdigest(), start_offset=start,
                end_offset=start + len(quote), modality="narrated_observation",
                holder=holder.name if holder else None, basis_event_id=candidate.get("basis_event_id"))
            db.add(fact)
            rows.append((item, fact))
            new_ids.append(fact_id)
        db.flush()
        heads = db.scalars(select(BranchHead).where(BranchHead.branch_id == branch.id).with_for_update()).all()
        snapshot = {h.scene_id: {"draft_revision_id": h.draft_revision_id,
                    "accepted_revision_id": h.accepted_revision_id} for h in heads}
        commit = CanonCommit(id=uid(), project_id=project_id, branch_id=branch.id,
            parent_id=branch.canon_head_id, scene_id=scene_id, revision_id=revision.id,
            validation_id=report.id, snapshot=snapshot, fact_ids=sorted(old_ids + new_ids))
        db.add(commit)
        db.flush()
        for item, fact in rows:
            stage_correction_provenance(db, project_id, commit.id, item["original_fact_id"],
                item["decision_id"], report.id, fact.id, snapshot_review_run_id=snapshot_review_run_id,
                pending=True)
        for _, fact in rows:
            fact.status = "accepted"
        branch.canon_head_id = commit.id
        db.flush()
        accepted = list(db.scalars(select(Fact).where(Fact.project_id == project_id,
            Fact.status == "accepted")))
        assert_no_temporal_conflicts(db, project_id, accepted)
        compare, _, _ = fact_identity_factory(db, project_id)
        prior_keys = {compare(f) for f in old}
        new_keys = [compare(f) for _, f in rows]
        if any(key in prior_keys for key in new_keys) or len(new_keys) != len(set(new_keys)):
            reject("Исправление повторяет уже принятый факт")
        enqueue_snapshot_change(db, project_id, "commit:" + commit.id, "canon_commit")
        db.flush()
        return commit.id
