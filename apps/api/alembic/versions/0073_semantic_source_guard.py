"""Protect project data while semantic fact source is dispatched.

PostgreSQL only. Missing parent scope, isolation mismatch and lock contention
are intentionally fail-closed. No database lock is held across model I/O.
"""
from alembic import op

revision = '0073_semantic_source_guard'
down_revision = '0072_semantic_pair_barrier'
branch_labels = None
depends_on = None

# Stable names are also consumed by the runtime integrity check. Project data
# includes current context as well as immutable reports and their provenance.
DIRECT = ('literature_projects',)
PROJECT_ID = (
    'literature_books','literature_branches','literature_facts','literature_planning_documents',
    'literature_scenes','literature_chapters','world_entities','world_events','world_scene_scopes',
    'style_card_revisions','protected_passages','extraction_decisions','literature_validations',
    'editorial_runs','archive_history','canon_change_requests','canon_revalidations',
    'accepted_candidate_resolutions','archived_candidate_resolutions','archived_extraction_decisions',
    'archived_omission_proposals','canon_fact_revision_links','literature_canon_commits',
    'world_assertion_time_anchors','decision_canon_provenance','decision_canon_events',
    'archived_decision_canon','archived_decision_events','omission_proposals',
    'omission_review_provenance','omission_canon_provenance','retrieval_builds',
    'historical_book_sources','restored_evidence','literature_restore_attestations',
    'auto_fact_state_origins','scene_stage_evidence',
    'stage_attempt_plans','stage_attempt_dispatches','stage_checkpoints',
    'stage_reuse_intents','stage_reuse_chain_intents','stage_reuse_decisions',
)
SCENE_ID = ('literature_revisions','literature_branch_heads','literature_chapter_scenes','retrieval_chunks',
    'world_scene_scopes','protected_passages','extraction_decisions','literature_validations',
    'accepted_candidate_resolutions','archived_candidate_resolutions','archived_extraction_decisions',
    'archived_omission_proposals','canon_revalidations','canon_fact_revision_links',
    'literature_canon_commits','world_assertion_time_anchors','decision_canon_provenance',
    'decision_canon_events','archived_decision_canon','archived_decision_events',
    'omission_proposals','omission_review_provenance','omission_canon_provenance')
BRANCH_ID = ('literature_branch_heads',)
BUILD_ID = ('retrieval_chunks',)
CHUNK_ID = ('retrieval_vectors',)
CHAPTER_ID = ('literature_chapter_scenes',)
BOOK_ID = ('literature_scenes','literature_chapters','historical_book_sources')
GUARD_TABLES = tuple(dict.fromkeys((*DIRECT,*PROJECT_ID,*SCENE_ID,*BRANCH_ID,*BUILD_ID,*CHUNK_ID,*CHAPTER_ID,*BOOK_ID)))
FUNCTION_NAME = 'semantic_source_write_guard'


def _arguments(table):
    args=[]
    if table in DIRECT: args.append('direct:id')
    if table in PROJECT_ID: args.append('direct:project_id')
    if table in SCENE_ID: args.append('scene:scene_id')
    if table in BRANCH_ID: args.append('branch:branch_id')
    if table in BUILD_ID: args.append('build:build_id')
    if table in CHUNK_ID: args.append('chunk:chunk_id')
    if table in CHAPTER_ID: args.append('chapter:chapter_id')
    if table in BOOK_ID: args.append('book:book_id')
    return args


def function_ddl(q):
    return f'''CREATE FUNCTION {q}.{FUNCTION_NAME}() RETURNS trigger AS $$
    DECLARE payload jsonb; spec text; part text; kind text; field_name text;
            ref text; project_ref text; i integer;
    BEGIN
        -- Heartbeats do not contribute to any semantic source/report. They
        -- must be able to renew a lease while another comparison is active.
        IF TG_TABLE_NAME='editorial_runs' AND TG_OP='UPDATE'
           AND (to_jsonb(OLD)-'lease'-'due') = (to_jsonb(NEW)-'lease'-'due') THEN
            RETURN NEW;
        END IF;
        IF current_setting('transaction_isolation') <> 'read committed' THEN
            RAISE EXCEPTION 'Semantic source guard requires READ COMMITTED' USING ERRCODE='40001';
        END IF;
        FOR payload IN SELECT p FROM (VALUES
            (CASE WHEN TG_OP <> 'INSERT' THEN to_jsonb(OLD) ELSE NULL END),
            (CASE WHEN TG_OP <> 'DELETE' THEN to_jsonb(NEW) ELSE NULL END)
        ) AS source_rows(p) WHERE p IS NOT NULL LOOP
            FOR i IN 0..TG_NARGS-1 LOOP
                spec := TG_ARGV[i]; kind := split_part(spec,':',1); field_name := split_part(spec,':',2);
                ref := payload ->> field_name; project_ref := NULL;
                IF ref IS NULL OR ref = '' THEN
                    RAISE EXCEPTION 'Semantic source guard missing scope' USING ERRCODE='23503';
                END IF;
                IF kind = 'direct' THEN project_ref := ref;
                ELSIF kind = 'scene' THEN SELECT project_id INTO project_ref FROM {q}.literature_scenes WHERE id=ref;
                ELSIF kind = 'branch' THEN SELECT project_id INTO project_ref FROM {q}.literature_branches WHERE id=ref;
                ELSIF kind = 'chapter' THEN SELECT project_id INTO project_ref FROM {q}.literature_chapters WHERE id=ref;
                ELSIF kind = 'book' THEN SELECT project_id INTO project_ref FROM {q}.literature_books WHERE id=ref;
                ELSIF kind = 'build' THEN SELECT project_id INTO project_ref FROM {q}.retrieval_builds WHERE id=ref;
                ELSIF kind = 'chunk' THEN
                    SELECT b.project_id INTO project_ref FROM {q}.retrieval_chunks c
                    JOIN {q}.retrieval_builds b ON b.id=c.build_id WHERE c.id=ref;
                ELSE RAISE EXCEPTION 'Unknown semantic source guard scope'; END IF;
                IF project_ref IS NULL OR project_ref = '' THEN
                    -- A validated, enabled FK cascades removal of vectors
                    -- after its guarded chunk was deleted in this transaction.
                    -- The chunk trigger already holds the same project lock.
                    -- Runtime readiness MUST verify the FK and both triggers.
                    IF TG_TABLE_NAME='retrieval_vectors' AND TG_OP='DELETE'
                       AND kind='chunk' AND pg_trigger_depth()>1 THEN
                        RETURN OLD;
                    END IF;
                    RAISE EXCEPTION 'Semantic source guard unknown parent' USING ERRCODE='23503';
                END IF;
                IF NOT pg_try_advisory_xact_lock_shared(hashtextextended('bookfactory:semantic-source:'||project_ref,0)) THEN
                    RAISE EXCEPTION 'Semantic source guard busy' USING ERRCODE='40001';
                END IF;
                IF EXISTS (SELECT 1 FROM {q}.semantic_pair_tasks task
                    WHERE task.project_id=project_ref AND (task.snapshot->>'fact_review_source' IS NOT NULL
                        OR task.snapshot->>'source_guard_version'='semantic-source-guard-v1')
                    AND (task.status='running' OR (task.status='unknown_remote_outcome' AND NOT EXISTS
                        (SELECT 1 FROM {q}.semantic_pair_releases release
                         WHERE release.task_id=task.id AND release.fence=task.fence)))) THEN
                    RAISE EXCEPTION 'Semantic source guard active' USING ERRCODE='55000';
                END IF;
            END LOOP;
        END LOOP;
        IF TG_OP='DELETE' THEN RETURN OLD; END IF;
        RETURN NEW;
    END; $$ LANGUAGE plpgsql SET search_path = pg_catalog'''


def upgrade():
    bind=op.get_bind()
    if bind.dialect.name!='postgresql':
        return
    schema=bind.exec_driver_sql('SELECT current_schema()').scalar_one()
    if not schema: raise RuntimeError('No current schema for semantic source guard')
    q=bind.dialect.identifier_preparer.quote_schema(schema)
    op.execute(function_ddl(q))
    for table in GUARD_TABLES:
        trigger='semantic_source_guard_'+table
        if len(trigger)>63: raise RuntimeError('Semantic source trigger name exceeds PostgreSQL limit')
        args=','.join("'"+arg+"'" for arg in _arguments(table))
        op.execute(f'CREATE TRIGGER {trigger} BEFORE INSERT OR UPDATE OR DELETE ON {q}.{table} '
                   f'FOR EACH ROW EXECUTE FUNCTION {q}.{FUNCTION_NAME}({args})')


def downgrade():
    bind=op.get_bind()
    if bind.dialect.name!='postgresql': return
    schema=bind.exec_driver_sql('SELECT current_schema()').scalar_one()
    if not schema: raise RuntimeError('No current schema for semantic source guard')
    q=bind.dialect.identifier_preparer.quote_schema(schema)
    for table in GUARD_TABLES:
        op.execute(f'DROP TRIGGER IF EXISTS semantic_source_guard_{table} ON {q}.{table}')
    op.execute(f'DROP FUNCTION IF EXISTS {q}.{FUNCTION_NAME}()')
