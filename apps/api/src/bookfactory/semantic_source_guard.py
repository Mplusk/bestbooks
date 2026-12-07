"""Fail-closed runtime check for the PostgreSQL source-write guards."""
from sqlalchemy import text

# Must exactly match the versioned 0073 migration. A schema missing any guard
# is not authorised to dispatch fact-review content to a provider.
GUARD_TABLES = frozenset((
    'literature_projects','literature_books','literature_branches','literature_facts',
    'literature_planning_documents','literature_scenes','literature_chapters',
    'world_entities','world_events','world_scene_scopes','style_card_revisions',
    'protected_passages','extraction_decisions','literature_validations','editorial_runs',
    'archive_history','canon_change_requests','canon_revalidations',
    'accepted_candidate_resolutions','archived_candidate_resolutions','archived_extraction_decisions',
    'archived_omission_proposals','canon_fact_revision_links','literature_canon_commits',
    'world_assertion_time_anchors','decision_canon_provenance','decision_canon_events',
    'archived_decision_canon','archived_decision_events','omission_proposals',
    'omission_review_provenance','omission_canon_provenance','retrieval_builds',
    'historical_book_sources','restored_evidence','scene_stage_evidence',
    'auto_fact_state_origins','literature_restore_attestations',
    'stage_attempt_plans','stage_attempt_dispatches','stage_checkpoints',
    'stage_reuse_intents','stage_reuse_chain_intents','stage_reuse_decisions',
    'literature_revisions','literature_branch_heads','literature_chapter_scenes',
    'retrieval_chunks','retrieval_vectors',
))

DIRECT = frozenset(('literature_projects',))
PROJECT_ID = frozenset((
    'literature_books','literature_branches','literature_facts','literature_planning_documents',
    'literature_scenes','literature_chapters','world_entities','world_events','world_scene_scopes',
    'style_card_revisions','protected_passages','extraction_decisions','literature_validations',
    'editorial_runs','archive_history','canon_change_requests','canon_revalidations',
    'accepted_candidate_resolutions','archived_candidate_resolutions','archived_extraction_decisions',
    'archived_omission_proposals','canon_fact_revision_links','literature_canon_commits',
    'world_assertion_time_anchors','decision_canon_provenance','decision_canon_events',
    'archived_decision_canon','archived_decision_events','omission_proposals',
    'omission_review_provenance','omission_canon_provenance','retrieval_builds',
    'historical_book_sources','restored_evidence','scene_stage_evidence',
    'auto_fact_state_origins','literature_restore_attestations',
    'stage_attempt_plans','stage_attempt_dispatches','stage_checkpoints',
    'stage_reuse_intents','stage_reuse_chain_intents','stage_reuse_decisions',
))
SCENE_ID = frozenset((
    'literature_revisions','literature_branch_heads','literature_chapter_scenes','retrieval_chunks',
    'world_scene_scopes','protected_passages','extraction_decisions','literature_validations',
    'accepted_candidate_resolutions','archived_candidate_resolutions','archived_extraction_decisions',
    'archived_omission_proposals','canon_revalidations','canon_fact_revision_links',
    'literature_canon_commits','world_assertion_time_anchors','decision_canon_provenance',
    'decision_canon_events','archived_decision_canon','archived_decision_events',
    'omission_proposals','omission_review_provenance','omission_canon_provenance',
))
BRANCH_ID = frozenset(('literature_branch_heads',))
BUILD_ID = frozenset(('retrieval_chunks',))
CHUNK_ID = frozenset(('retrieval_vectors',))
CHAPTER_ID = frozenset(('literature_chapter_scenes',))
BOOK_ID = frozenset(('literature_scenes','literature_chapters','historical_book_sources'))


def arguments(table):
    pairs=((DIRECT,'direct:id'),(PROJECT_ID,'direct:project_id'),(SCENE_ID,'scene:scene_id'),
           (BRANCH_ID,'branch:branch_id'),(BUILD_ID,'build:build_id'),(CHUNK_ID,'chunk:chunk_id'),
           (CHAPTER_ID,'chapter:chapter_id'),(BOOK_ID,'book:book_id'))
    return tuple(value for tables,value in pairs if table in tables)


def installed(db):
    if db.get_bind().dialect.name != 'postgresql':
        return False
    if db.scalar(text('SHOW transaction_isolation')) != 'read committed':
        return False
    # The only nested cascade exception depends on this exact, enforced FK:
    # its guarded parent DELETE must be what invokes the vector DELETE.
    fk_ok=db.scalar(text('''SELECT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint AS fk
        JOIN pg_catalog.pg_class AS child ON child.oid=fk.conrelid
        JOIN pg_catalog.pg_class AS parent ON parent.oid=fk.confrelid
        JOIN pg_catalog.pg_namespace AS cn ON cn.oid=child.relnamespace
        JOIN pg_catalog.pg_namespace AS pn ON pn.oid=parent.relnamespace
        WHERE cn.nspname=current_schema() AND pn.nspname=current_schema()
          AND child.relname='retrieval_vectors' AND parent.relname='retrieval_chunks'
          AND fk.contype='f' AND fk.confdeltype='c' AND fk.convalidated
          AND fk.conkey=ARRAY[(SELECT attnum FROM pg_catalog.pg_attribute
                              WHERE attrelid=child.oid AND attname='chunk_id' AND NOT attisdropped)]::smallint[]
          AND fk.confkey=ARRAY[(SELECT attnum FROM pg_catalog.pg_attribute
                               WHERE attrelid=parent.oid AND attname='id' AND NOT attisdropped)]::smallint[]
          AND (SELECT count(*) FROM pg_catalog.pg_trigger AS ri WHERE ri.tgconstraint=fk.oid AND ri.tgisinternal)>=4
          AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_trigger AS ri WHERE ri.tgconstraint=fk.oid
                          AND ri.tgisinternal AND ri.tgenabled NOT IN ('O','A'))
    )'''))
    if fk_ok is not True:
        return False
    rows=db.execute(text('''SELECT c.relname, t.tgargs FROM pg_catalog.pg_trigger AS t
        JOIN pg_catalog.pg_class AS c ON c.oid=t.tgrelid
        JOIN pg_catalog.pg_namespace AS n ON n.oid=c.relnamespace
        JOIN pg_catalog.pg_proc AS p ON p.oid=t.tgfoid
        JOIN pg_catalog.pg_namespace AS pn ON pn.oid=p.pronamespace
        WHERE n.nspname=current_schema() AND pn.nspname=current_schema()
          AND t.tgname=('semantic_source_guard_' || c.relname)
          AND p.proname='semantic_source_write_guard' AND NOT t.tgisinternal
          AND t.tgenabled IN ('O','A') AND t.tgtype=31 AND t.tgqual IS NULL''')).all()
    if len(rows)!=len(GUARD_TABLES) or {row[0] for row in rows}!=GUARD_TABLES:
        return False
    return all(bytes(row[1]) == b''.join(value.encode('utf-8')+b'\0' for value in arguments(row[0]))
               for row in rows)
