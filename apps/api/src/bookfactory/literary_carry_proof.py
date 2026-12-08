"""Conservative live proof for a neighboring chapter; never authorizes reuse."""

import importlib.util
import re
from pathlib import Path
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from . import literature


def inspect_locked(db, project_id, audit_id):
    """Rebuild the live proof inside a short, nonblocking PostgreSQL fence.

    This function never starts a model, saves a decision, or authorizes reuse.
    Locks belong to the caller's transaction and must not span network calls.
    """
    from . import providers
    from .chapter_audits import ChapterAudit
    if db.get_bind().dialect.name != 'postgresql':
        raise ValueError('Literary carry requires PostgreSQL')
    if db.scalar(text('SHOW transaction_isolation')) != 'read committed':
        raise ValueError('Literary carry requires READ COMMITTED')
    # A dirty identity map may contain a newer value than its database row;
    # refreshing it silently would lose a caller's pending writes.
    if any((db.new, db.dirty, db.deleted)):
        raise ValueError('Literary carry requires a clean session')
    if not providers.try_lock_model_configuration(db):
        raise ValueError('Model configuration is busy')
    # Advisory locking coordinates normal application writers. The short
    # share-table fence additionally covers direct SQL, including INSERT of a
    # newer profile/capability row which a row lock alone cannot prevent.
    try:
        with db.begin_nested():
            db.execute(text('LOCK TABLE provider_connections, model_catalog, routing_revisions, '
                            'capability_revisions, workspace_config_revisions IN SHARE MODE NOWAIT'))
    except DBAPIError as exc:
        raise ValueError('Model configuration is busy') from exc
    if not db.scalar(text("SELECT pg_try_advisory_xact_lock(hashtextextended(:scope,0))"),
                     {'scope': 'bookfactory:semantic-source:' + project_id}):
        raise ValueError('Literary source is busy')
    project = db.scalar(select(literature.Project).where(literature.Project.id == project_id)
                        .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if not project or project.status != 'active' or project.restored_unverified:
        raise ValueError('Literary project is unavailable')
    audit = db.scalar(select(ChapterAudit).where(ChapterAudit.id == audit_id,
                        ChapterAudit.project_id == project_id)
                      .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if not audit:
        raise ValueError('Literary audit is unavailable')
    return inspect_live(db, audit)


def guards_installed(db):
    """Check exact append-only function bodies and enabled trigger bindings."""
    if db.get_bind().dialect.name != 'postgresql':
        return False
    if db.scalar(text('SHOW session_replication_role')) != 'origin':
        return False
    from .semantic_source_guard import installed as source_guard_installed
    if not source_guard_installed(db):
        return False
    schema = db.scalar(text('SELECT current_schema()'))
    if not isinstance(schema, str) or not schema:
        return False
    versions = Path(__file__).parents[2] / 'alembic' / 'versions'
    definitions = (
        ('0061_scene_pipeline_intent.py', 'prevent_scene_pipeline_intent_mutation', 'scene_pipeline_intent_immutable', 'scene_pipeline_intents', 27),
        ('0062_scene_stage_evidence.py', 'prevent_scene_stage_evidence_mutation', 'scene_stage_evidence_immutable', 'scene_stage_evidence', 27),
        ('0063_chapter_audit_evidence.py', 'protect_chapter_audit_evidence', 'chapter_audit_evidence_immutable', 'chapter_audit_evidence', 27),
        ('0065_canon_fact_revision_links.py', 'protect_canon_fact_revision_links', 'canon_fact_revision_links_immutable', 'canon_fact_revision_links', 27),
    )
    try:
        expected = {}
        for filename, function, trigger, table, event in definitions:
            content = (versions / filename).read_text(encoding='utf-8')
            match = re.search(re.escape(function) + r'\(\) RETURNS trigger AS \$\$(.*?)\$\$', content, re.DOTALL)
            if not match:
                return False
            expected[trigger] = (table, function, event, match.group(1).strip())
        path = versions / '0075_literary_commit_guard.py'
        spec = importlib.util.spec_from_file_location('bookfactory_literary_commit_guard_v75', path)
        if not spec or not spec.loader:
            return False
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        quoted = db.get_bind().dialect.identifier_preparer.quote_schema(schema)
        stamp, protect = migration.function_ddls(quoted)
        expected['literary_canon_commit_stamp'] = ('literature_canon_commits', 'stamp_literary_canon_commit', 7, stamp.split('$$')[1].strip())
        expected['literary_canon_commit_immutable'] = ('literature_canon_commits', 'protect_literary_canon_commit', 27, protect.split('$$')[1].strip())
    except (OSError, ValueError, TypeError, AttributeError, ImportError, IndexError):
        return False
    rows = db.execute(text('''SELECT t.tgname, c.relname, p.proname, t.tgtype, t.tgargs, p.prosrc, p.prosecdef, p.proconfig
        FROM pg_catalog.pg_trigger AS t JOIN pg_catalog.pg_class AS c ON c.oid=t.tgrelid
        JOIN pg_catalog.pg_namespace AS n ON n.oid=c.relnamespace
        JOIN pg_catalog.pg_proc AS p ON p.oid=t.tgfoid
        JOIN pg_catalog.pg_namespace AS pn ON pn.oid=p.pronamespace
        WHERE n.nspname=current_schema() AND pn.nspname=current_schema() AND NOT t.tgisinternal
          AND t.tgenabled IN ('O','A') AND t.tgqual IS NULL AND p.pronargs=0
          AND t.tgname IN ('scene_pipeline_intent_immutable','scene_stage_evidence_immutable',
              'chapter_audit_evidence_immutable','canon_fact_revision_links_immutable',
              'literary_canon_commit_stamp','literary_canon_commit_immutable')''')).all()
    if len(rows) != len(expected) or {row[0] for row in rows} != set(expected):
        return False
    for name, table, function, events, args, body, security_definer, config in rows:
        if ((table, function, events, body.strip()) != expected[name]
            or bytes(args) != b'' or security_definer or config is not None):
            return False
    unique = db.execute(text('''SELECT c.relname,
          ARRAY(SELECT a.attname::text FROM unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord)
                JOIN pg_catalog.pg_attribute AS a ON a.attrelid=c.oid AND a.attnum=k.attnum
                ORDER BY k.ord)
        FROM pg_catalog.pg_constraint AS con JOIN pg_catalog.pg_class AS c ON c.oid=con.conrelid
        JOIN pg_catalog.pg_namespace AS n ON n.oid=c.relnamespace
        JOIN pg_catalog.pg_index AS i ON i.indexrelid=con.conindid
        WHERE n.nspname=current_schema() AND con.contype='u' AND con.convalidated
          AND NOT con.condeferrable AND i.indisvalid AND i.indisready
          AND c.relname IN ('scene_pipeline_intents','scene_stage_evidence',
                            'chapter_audit_evidence','canon_fact_revision_links')''')).all()
    actual = {(row[0], tuple(row[1])) for row in unique}
    required = {('scene_pipeline_intents', ('run_id',)),
                ('scene_stage_evidence', ('run_id', 'fence', 'kind')),
                ('chapter_audit_evidence', ('audit_id', 'fence', 'kind')),
                ('canon_fact_revision_links', ('project_id', 'before_report_id', 'after_report_id'))}
    if not required <= actual:
        return False
    return True


def manifest_delta(before, after, changed_scene_id):
    """Allow only the canon-head ID to change, including full source hashes."""
    if not isinstance(before, dict) or not isinstance(after, dict):
        raise ValueError('Missing literary snapshots')
    if not before.get('canon_head_id') or not after.get('canon_head_id'):
        raise ValueError('Missing literary canon head')
    if before['canon_head_id'] == after['canon_head_id']:
        raise ValueError('No canon transition')
    if {k: v for k, v in before.items() if k != 'canon_head_id'} != {
        k: v for k, v in after.items() if k != 'canon_head_id'
    }:
        raise ValueError('Literary input changed')
    scenes = before.get('scenes')
    if (not isinstance(scenes, list) or not scenes
        or any(not isinstance(scene, dict) or not scene.get('scene_id') for scene in scenes)
        or changed_scene_id in {scene['scene_id'] for scene in scenes}):
        raise ValueError('Changed scene belongs to the audited chapter')


def _verify_scene_journal(db, run, revision):
    """Require original provider receipts for all three reviewed scene stages."""
    from . import (portable_scene_pipeline_intent, portable_scene_stage,
                   scene_pipeline_intent, scene_stage_evidence, semantic_diff_guard)
    # This first implementation supports ordinary review runs whose immutable
    # initial source is the reviewed revision. Writer/edit transitions require
    # their own complete predecessor graph and remain ineligible here.
    intent = db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
        scene_pipeline_intent.ScenePipelineIntent.run_id == run.id))
    if (run.kind != 'review' or not intent or not isinstance(intent.intent, dict)
        or intent.intent.get('initial_source') != run.source):
        raise ValueError('Original scene pipeline intent is unavailable')
    portable_intent = portable_scene_pipeline_intent.capture(db, intent, run, revision)
    selected = semantic_diff_guard._selected(run, revision.id)
    all_rows = db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
        scene_stage_evidence.SceneStageEvidence.run_id == run.id)).all()
    fences = []
    for role in ('extractor', 'continuity_reviewer', 'style_reviewer'):
        kind = 'extract_result' if role == 'extractor' else 'review_result'
        matches = [row for row in all_rows if row.kind == kind and isinstance(row.data, dict)
                   and row.data.get('record') == selected[role]]
        if len(matches) != 1:
            raise ValueError('Original scene result receipt is missing or ambiguous')
        fence = matches[0].fence
        group = [row for row in all_rows if row.fence == fence]
        starts = [row for row in group if row.kind == 'start']
        receipts = [row for row in group if row.kind == 'receipt']
        if (len(starts) != 1 or len(receipts) != 1 or not isinstance(starts[0].data, dict)
            or not isinstance(receipts[0].data, dict)
            or not isinstance(receipts[0].data.get('response'), dict)
            or receipts[0].data.get('response', {}).get('transport') != 'provider'):
            raise ValueError('Original scene provider receipt is unavailable')
        accepted_id = starts[0].data.get('accepted_revision_id')
        accepted = db.get(literature.Revision, accepted_id) if accepted_id else None
        portable_scene_stage.capture(group, portable_intent, revision, accepted_revision=accepted)
        fences.append(fence)
    if len(set(fences)) != 3 or fences != sorted(fences):
        raise ValueError('Scene review attempts are not ordered')
    return fences


def _verified_no_difference_pair(db, project_id, scene, before, after, before_report_id, after_report_id):
    """Require the actual two-model comparison, not just matching extractions."""
    from . import semantic_fact_review, semantic_pair_archive, semantic_pair_tasks, settings
    no_diff=getattr(semantic_fact_review,'NO_DIFF_METHOD',None)
    if not no_diff or not semantic_pair_tasks.SEMANTIC_FACT_REVIEW_ENABLED:
        raise ValueError('Semantic comparison is unavailable')
    tasks=db.scalars(select(semantic_pair_tasks.SemanticPairTask).where(
        semantic_pair_tasks.SemanticPairTask.project_id==project_id,
        semantic_pair_tasks.SemanticPairTask.scene_id==scene.id,
        semantic_pair_tasks.SemanticPairTask.status=='succeeded').order_by(
        semantic_pair_tasks.SemanticPairTask.created_at.desc(), semantic_pair_tasks.SemanticPairTask.id.desc())
        .limit(201).with_for_update(skip_locked=True).execution_options(populate_existing=True)).all()
    if len(tasks)>200: raise ValueError('Too many semantic comparisons')
    matching=[]
    for task in tasks:
        snapshot=task.snapshot if isinstance(task.snapshot,dict) else {}
        source=snapshot.get('fact_review_source') if isinstance(snapshot.get('fact_review_source'),dict) else {}
        if (source.get('method')==no_diff and source.get('before_revision_id')==before.id
            and source.get('after_revision_id')==after.id and source.get('before_report_id')==before_report_id
            and source.get('after_report_id')==after_report_id): matching.append(task)
    if len(matching)!=1: raise ValueError('A unique independent semantic comparison is required')
    task=matching[0]; snapshot=task.snapshot; source=snapshot['fact_review_source']
    if (snapshot.get('source_guard_version')!=semantic_pair_tasks.SOURCE_GUARD_VERSION
        or source.get('before_text')!=before.text or source.get('after_text')!=after.text
        or len(task.attempts or [])!=2 or any(item.get('state')!='completed'
            or item.get('record',{}).get('transport')!='provider'
            or not {'raw','raw_hash','wire','wire_hash'}.issubset(item)
            or item.get('raw',{}).get('transport')!='provider' for item in task.attempts)):
        raise ValueError('Semantic comparison lacks provider evidence')
    # Archive replay validates exact requests, outputs, quote coverage and two
    # distinct actual model identities. The result remains non-authoritative.
    semantic_pair_archive.capture(task)
    config=settings.snapshot(db); config['limits']['values']['network_attempts']=1
    if (semantic_pair_tasks._routes(db,project_id,scene.book_id)!=task.routes
        or config!=task.configuration):
        raise ValueError('Semantic model route changed')
    result=task.result if isinstance(task.result,dict) else {}
    assessment=result.get('assessment') if isinstance(result.get('assessment'),dict) else {}
    items=assessment.get('items')
    if (assessment.get('method')!=no_diff or assessment.get('can_reuse_checks') is not False
        or assessment.get('canon_changed') is not False or not isinstance(items,list) or len(items)!=1
        or items[0].get('kind')!='no_detected_fact_difference'
        or items[0].get('agreement')!='no_difference_supported_by_two_models'):
        raise ValueError('Semantic reviewers did not confirm unchanged facts')
    return {'task_id':task.id,'snapshot_hash':task.snapshot_hash,
            'result_hash':literature.manifest_hash(result)}


def inspect_live(db, audit):
    """Reconstruct all evidence without writing or granting a publication pass.

    A stored/archived hash or matching extraction alone cannot satisfy this
    check. Restored projects remain rejected until their own live reviews.
    """
    from . import chapter_audit_ledger, lqe_chapters, revalidation, semantic_diff_guard, semantic_guard_bundle
    from .branches import CanonCommit, main_branch
    from .canon_fact_link import CanonFactLink, checked_facts

    project = literature.project(db, audit.project_id, True)
    if project.restored_unverified:
        raise ValueError('Restored evidence is not live')
    if not guards_installed(db):
        raise ValueError('Literary evidence database guards are unavailable')
    live_audit = chapter_audit_ledger.verify_literary_live(db, audit)
    before_manifest = audit.manifest
    current_manifest = lqe_chapters.current_manifest(db, audit)
    branch = main_branch(db, audit.project_id)
    old = db.get(CanonCommit, before_manifest.get('canon_head_id'))
    new = db.get(CanonCommit, current_manifest.get('canon_head_id'))
    if (not old or not new or old.literary_provenance_v != 1 or new.literary_provenance_v != 1
        or branch.canon_head_id != new.id or new.parent_id != old.id
        or old.project_id != audit.project_id or new.project_id != audit.project_id
        or old.branch_id != branch.id or new.branch_id != branch.id):
        raise ValueError('Canon transition is not the immediate main-branch successor')
    manifest_delta(before_manifest, current_manifest, new.scene_id)
    changed = literature.scene(db, audit.project_id, new.scene_id)
    after = db.get(literature.Revision, new.revision_id)
    if (not after or after.scene_id != changed.id or changed.revision_id != after.id
        or changed.accepted_revision_id != after.id or not after.parent_id):
        raise ValueError('Changed scene is not the current accepted revision')
    before = db.get(literature.Revision, after.parent_id)
    if not before or before.scene_id != changed.id:
        raise ValueError('Changed scene is not a direct revision')
    cursor, visited, source = old.id, set(), None
    while cursor:
        if cursor in visited or len(visited) >= 10000:
            raise ValueError('Invalid canon history')
        visited.add(cursor)
        node = db.get(CanonCommit, cursor)
        if (not node or node.literary_provenance_v != 1
            or node.project_id != audit.project_id or node.branch_id != branch.id):
            raise ValueError('Invalid canon history')
        if node.scene_id == changed.id:
            source = node
            break
        cursor = node.parent_id
    if not source or source.revision_id != before.id:
        raise ValueError('Prior accepted scene is not established')
    links = db.scalars(select(CanonFactLink).where(
        CanonFactLink.project_id == audit.project_id, CanonFactLink.scene_id == changed.id,
        CanonFactLink.before_revision_id == before.id, CanonFactLink.after_revision_id == after.id,
        CanonFactLink.before_report_id == source.validation_id, CanonFactLink.after_report_id == new.validation_id,
    )).all()
    if len(links) != 1:
        raise ValueError('No unique reviewed fact correspondence')
    link = links[0]
    if (not isinstance(link.evidence, dict) or link.evidence.get('source_commit_id') != source.id
        or not isinstance(source.fact_ids, list) or not isinstance(new.fact_ids, list)
        or len(set(source.fact_ids)) != len(source.fact_ids)
        or len(set(new.fact_ids)) != len(new.fact_ids) or set(source.fact_ids) != set(new.fact_ids)):
        raise ValueError('Accepted canonical facts changed')
    facts = checked_facts(db, link)
    if len(facts) != len(new.fact_ids) or {fact.id for fact in facts} != set(new.fact_ids):
        raise ValueError('Accepted fact evidence changed')
    comparison = semantic_diff_guard.assess(db, audit.project_id, changed.id, before, after,
                                             link.before_report_id, link.after_report_id)
    if comparison.get('observation') != 'matching_reviewed_extractions':
        raise ValueError('Scene reviews are no longer current')
    semantic_pair=_verified_no_difference_pair(db,audit.project_id,changed,before,after,
                                                link.before_report_id,link.after_report_id)
    for rev, report_id, key in ((before, link.before_report_id, 'before_review'),
                                 (after, link.after_report_id, 'after_review')):
        run, _ = semantic_diff_guard._review(db, audit.project_id, changed.id, rev, report_id)
        report = db.get(literature.Validation, report_id)
        if (not revalidation._routing_is_current(db, audit.project_id, changed, run, run.source,
                                                 allow_protected_review=True)
            or semantic_guard_bundle.capture(db, run, report) != link.evidence.get(key)):
            raise ValueError('Scene review route or captured evidence changed')
        _verify_scene_journal(db, run, rev)
    return {'version': 'live-neighbor-literary-proof-v1', 'project_id': audit.project_id,
            'audit_id': audit.id, 'chapter_id': audit.chapter_id, 'changed_scene_id': changed.id,
            'old_canon_head_id': old.id, 'new_canon_head_id': new.id, 'source_commit_id': source.id,
            'before_revision_id': before.id, 'after_revision_id': after.id, 'fact_link_id': link.id,
            'old_manifest_sha256': literature.manifest_hash(before_manifest),
            'new_manifest_sha256': literature.manifest_hash(current_manifest),
            'live_audit': live_audit, 'semantic_pair':semantic_pair, 'can_reuse_checks': False}
