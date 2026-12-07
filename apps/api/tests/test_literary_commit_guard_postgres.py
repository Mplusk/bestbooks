"""Disposable PostgreSQL guard checks, no live model calls."""
import importlib.util
import re
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

# Load the API's model/router registry first so this file can run alone.
from bookfactory import literature, branches, literary_carry_proof
from test_postgres_integration import postgres  # noqa:F401


def migration():
    path = Path(__file__).parents[1] / 'alembic' / 'versions' / '0075_literary_commit_guard.py'
    spec = importlib.util.spec_from_file_location('literary_commit_guard_test', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_sqlite_migration_never_backfills_old_commits(monkeypatch):
    engine = sa.create_engine('sqlite://')
    m = migration()
    with engine.begin() as conn:
        conn.exec_driver_sql('CREATE TABLE literature_canon_commits (id VARCHAR(36) PRIMARY KEY)')
        conn.exec_driver_sql("INSERT INTO literature_canon_commits(id) VALUES ('old')")
        monkeypatch.setattr(m, 'op', Operations(MigrationContext.configure(conn)))
        m.upgrade()
        assert conn.exec_driver_sql("SELECT literary_provenance_v FROM literature_canon_commits WHERE id='old'").scalar_one() is None
        m.downgrade()
    engine.dispose()


def test_sqlite_downgrade_refuses_to_discard_provenance(monkeypatch):
    engine = sa.create_engine('sqlite://')
    m = migration()
    with engine.begin() as conn:
        conn.exec_driver_sql('CREATE TABLE literature_canon_commits (id VARCHAR(36) PRIMARY KEY)')
        monkeypatch.setattr(m, 'op', Operations(MigrationContext.configure(conn)))
        m.upgrade()
        conn.exec_driver_sql("INSERT INTO literature_canon_commits VALUES ('protected', 1)")
        with pytest.raises(RuntimeError, match='Cannot discard'):
            m.downgrade()
        assert conn.exec_driver_sql('SELECT literary_provenance_v FROM literature_canon_commits').scalar_one() == 1
    engine.dispose()


def test_sqlite_carry_downgrade_refuses_to_discard_evidence(monkeypatch):
    path = Path(__file__).parents[1] / 'alembic' / 'versions' / '0077_semantic_carry.py'
    spec = importlib.util.spec_from_file_location('carry_sqlite_migration_test', path)
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    engine = sa.create_engine('sqlite://')
    with engine.begin() as conn:
        for table in ('literature_projects', 'literature_chapter_audits', 'literature_canon_commits'):
            conn.exec_driver_sql(f'CREATE TABLE {table} (id VARCHAR(36) PRIMARY KEY)')
        monkeypatch.setattr(m, 'op', Operations(MigrationContext.configure(conn)))
        m.upgrade()
        conn.exec_driver_sql("INSERT INTO literary_carry_records VALUES ('id','p','a','c','{}','hash')")
        with pytest.raises(RuntimeError, match='Cannot discard'):
            m.downgrade()
        assert conn.exec_driver_sql('SELECT proof_hash FROM literary_carry_records').scalar_one() == 'hash'
    engine.dispose()


def test_historical_migration_helper_never_drops_nonempty_journal():
    from migration_test_helpers import drop_empty_semantic_carry_journal
    engine = sa.create_engine('sqlite://')
    with engine.begin() as conn:
        conn.exec_driver_sql('CREATE TABLE semantic_auto_carry_attempts (id VARCHAR PRIMARY KEY)')
        conn.exec_driver_sql("INSERT INTO semantic_auto_carry_attempts VALUES ('evidence')")
        with pytest.raises(AssertionError):
            drop_empty_semantic_carry_journal(conn, None)
        assert conn.exec_driver_sql('SELECT COUNT(*) FROM semantic_auto_carry_attempts').scalar_one() == 1
    engine.dispose()


def install_earlier_immutability(conn):
    schema = conn.exec_driver_sql('SELECT current_schema()').scalar_one()
    q = conn.dialect.identifier_preparer.quote_schema(schema)
    versions = Path(__file__).parents[1] / 'alembic' / 'versions'
    definitions = (
        ('0061_scene_pipeline_intent.py', 'prevent_scene_pipeline_intent_mutation', 'scene_pipeline_intent_immutable', 'scene_pipeline_intents'),
        ('0062_scene_stage_evidence.py', 'prevent_scene_stage_evidence_mutation', 'scene_stage_evidence_immutable', 'scene_stage_evidence'),
        ('0063_chapter_audit_evidence.py', 'protect_chapter_audit_evidence', 'chapter_audit_evidence_immutable', 'chapter_audit_evidence'),
        ('0065_canon_fact_revision_links.py', 'protect_canon_fact_revision_links', 'canon_fact_revision_links_immutable', 'canon_fact_revision_links'),
    )
    for filename, function, trigger, table in definitions:
        source = (versions / filename).read_text(encoding='utf-8')
        body = re.search(re.escape(function) + r'\(\) RETURNS trigger AS \$\$(.*?)\$\$', source, re.DOTALL).group(1)
        conn.exec_driver_sql(f'CREATE FUNCTION {q}.{function}() RETURNS trigger AS $body${body}$body$ LANGUAGE plpgsql')
        conn.exec_driver_sql(f'CREATE TRIGGER {trigger} BEFORE UPDATE OR DELETE ON {q}.{table} FOR EACH ROW EXECUTE FUNCTION {q}.{function}()')
    return schema, definitions


def test_postgres_no_backfill_restore_and_guard_tampering(postgres, monkeypatch):
    """Install the real 0075 over an existing commit and check the whole guard."""
    with postgres() as db:
        project = literature.create_project(literature.ProjectCreate(title='Мир'), db)['id']
        book = literature.create_book(project, literature.BookCreate(title='Книга'), db)['id']
        scene = literature.create_scene(project, book, literature.SceneCreate(title='Сцена', text='Текст.'), db)
        branch = branches.main_branch(db, project)
        validation = literature.Validation(id=str(uuid4()), project_id=project, scene_id=scene['id'],
            revision_id=scene['revision_id'], status='PASS', coverage={}, issues=[])
        db.add(validation); db.flush()
        prior = branches.CanonCommit(id=str(uuid4()), project_id=project, branch_id=branch.id,
            scene_id=scene['id'], revision_id=scene['revision_id'], validation_id=validation.id,
            snapshot={}, fact_ids=[])
        db.add(prior); db.commit()
        ids = (project, branch.id, scene['id'], scene['revision_id'], validation.id, prior.id)
    m = migration()
    with postgres.begin() as db:
        conn = db.connection()
        # create_all used by the fixture already has the mapped new column.
        conn.exec_driver_sql('ALTER TABLE literature_canon_commits DROP COLUMN literary_provenance_v')
        schema, definitions = install_earlier_immutability(conn)
        monkeypatch.setattr(m, 'op', Operations(MigrationContext.configure(conn)))
        m.upgrade()
        assert conn.exec_driver_sql('SELECT literary_provenance_v FROM literature_canon_commits WHERE id=%s', (ids[5],)).scalar_one() is None
    from test_semantic_source_guard_postgres import install as install_semantic_source_guard
    install_semantic_source_guard(postgres, monkeypatch)
    with postgres.begin() as db:
        assert literary_carry_proof.guards_installed(db)
        fresh = branches.CanonCommit(id=str(uuid4()), project_id=ids[0], branch_id=ids[1],
            parent_id=ids[5], scene_id=ids[2], revision_id=ids[3], validation_id=ids[4], snapshot={}, fact_ids=[])
        db.add(fresh); db.flush(); db.refresh(fresh); fresh_id = fresh.id
        assert fresh.literary_provenance_v == 1
        for sql, params in (
            ('UPDATE literature_canon_commits SET snapshot=\'{}\' WHERE id=:id', {'id':fresh_id}),
            ('DELETE FROM literature_canon_commits WHERE id=:id', {'id':fresh_id}),
            ('UPDATE literature_canon_commits SET literary_provenance_v=1 WHERE id=:id', {'id':ids[5]}),
        ):
            with pytest.raises(sa.exc.DBAPIError, match='immutable'):
                with db.begin_nested(): db.execute(sa.text(sql), params)
        # Historical rows remain untrusted; their existing mutation behavior is unchanged.
        db.execute(sa.text('UPDATE literature_canon_commits SET snapshot=\'{}\' WHERE id=:id'), {'id':ids[5]})
        db.execute(sa.text('UPDATE literature_projects SET restored_unverified=true WHERE id=:id'), {'id':ids[0]})
        imported = branches.CanonCommit(id=str(uuid4()), project_id=ids[0], branch_id=ids[1],
            parent_id=fresh_id, scene_id=ids[2], revision_id=ids[3], validation_id=ids[4], snapshot={}, fact_ids=[])
        db.add(imported); db.flush(); db.refresh(imported)
        assert imported.literary_provenance_v is None
    with postgres.begin() as db:
        q = db.get_bind().dialect.identifier_preparer.quote_schema(schema)
        conn = db.connection()
        assert literary_carry_proof.guards_installed(db)
        for filename, function, trigger, table in definitions:
            conn.exec_driver_sql(f'DROP TRIGGER {trigger} ON {q}.{table}')
            assert not literary_carry_proof.guards_installed(db)
            conn.exec_driver_sql(f'CREATE TRIGGER {trigger} BEFORE UPDATE OR DELETE ON {q}.{table} FOR EACH ROW EXECUTE FUNCTION {q}.{function}()')
            conn.exec_driver_sql(f'CREATE OR REPLACE FUNCTION {q}.{function}() RETURNS trigger AS $$ BEGIN RETURN NEW; END $$ LANGUAGE plpgsql')
            assert not literary_carry_proof.guards_installed(db)
            source = (Path(__file__).parents[1] / 'alembic' / 'versions' / filename).read_text(encoding='utf-8')
            body = re.search(re.escape(function) + r'\(\) RETURNS trigger AS \$\$(.*?)\$\$', source, re.DOTALL).group(1)
            conn.exec_driver_sql(f'CREATE OR REPLACE FUNCTION {q}.{function}() RETURNS trigger AS $body${body}$body$ LANGUAGE plpgsql')
            assert literary_carry_proof.guards_installed(db)
        for trigger, function, events in (
            ('literary_canon_commit_stamp','stamp_literary_canon_commit','INSERT'),
            ('literary_canon_commit_immutable','protect_literary_canon_commit','UPDATE OR DELETE'),
        ):
            conn.exec_driver_sql(f'DROP TRIGGER {trigger} ON {q}.literature_canon_commits')
            assert not literary_carry_proof.guards_installed(db)
            conn.exec_driver_sql(f'CREATE TRIGGER {trigger} BEFORE {events} ON {q}.literature_canon_commits FOR EACH ROW EXECUTE FUNCTION {q}.{function}()')
            conn.exec_driver_sql(f'CREATE OR REPLACE FUNCTION {q}.{function}() RETURNS trigger AS $$ BEGIN RETURN NEW; END $$ LANGUAGE plpgsql')
            assert not literary_carry_proof.guards_installed(db)
            ddl = next(value for value in m.function_ddls(q) if f'.{function}()' in value)
            conn.exec_driver_sql(ddl.replace('CREATE FUNCTION', 'CREATE OR REPLACE FUNCTION', 1))
            assert literary_carry_proof.guards_installed(db)
        for table, constraint, columns in (
            ('scene_pipeline_intents', 'uq_scene_pipeline_intent_run', 'run_id'),
            ('scene_stage_evidence', 'uq_scene_stage_evidence_attempt_kind', 'run_id,fence,kind'),
            ('chapter_audit_evidence', 'uq_chapter_audit_evidence_attempt_kind', 'audit_id,fence,kind'),
            ('canon_fact_revision_links', 'uq_canon_fact_revision_reports', 'project_id,before_report_id,after_report_id'),
        ):
            conn.exec_driver_sql(f'ALTER TABLE {q}.{table} DROP CONSTRAINT {constraint}')
            assert not literary_carry_proof.guards_installed(db)
            conn.exec_driver_sql(f'ALTER TABLE {q}.{table} ADD CONSTRAINT {constraint} UNIQUE ({columns})')
            assert literary_carry_proof.guards_installed(db)


def test_locked_literary_preview_fences_source_writes_and_never_grants_reuse(postgres, monkeypatch):
    """The fence prevents TOCTOU; substituted proof remains explicitly synthetic."""
    from bookfactory import campaigns, providers
    from bookfactory.chapter_audits import ChapterAudit
    from test_semantic_source_guard_postgres import install
    with postgres() as db:
        project = literature.create_project(literature.ProjectCreate(title='Мир'), db)['id']
        book = literature.create_book(project, literature.BookCreate(title='Книга'), db)['id']
        chapter = campaigns.create_chapter(project, book, campaigns.ChapterInput(title='Глава'), db)['id']
        branch = branches.main_branch(db, project)
        audit = ChapterAudit(id=str(uuid4()), project_id=project, chapter_id=chapter, branch_id=branch.id,
                             status='PASS', binding={}, manifest={}, manifest_sha256='0'*64)
        db.add(audit); db.commit(); audit_id=audit.id
    install(postgres, monkeypatch)
    calls=[]
    monkeypatch.setattr(literary_carry_proof, 'inspect_live', lambda _db, _audit:
                        calls.append(True) or {'can_reuse_checks':False, 'transport':'test'})
    with postgres.begin() as writer:
        # A real source-write trigger acquires the shared source lock.
        writer.execute(sa.text('UPDATE literature_projects SET title=title WHERE id=:id'), {'id':project})
        with postgres.begin() as verifier:
            with pytest.raises(ValueError, match='source is busy'):
                literary_carry_proof.inspect_locked(verifier, project, audit_id)
    assert not calls
    with postgres.begin() as writer:
        # A direct SQL-style profile insert does not take the app advisory lock.
        writer.execute(sa.text("SET LOCAL lock_timeout='2s'"))
        writer.add(providers.Profile(scope=project,preset='custom',bindings={}))
        writer.flush()
        with postgres.begin() as verifier:
            with pytest.raises(ValueError,match='configuration is busy'):
                literary_carry_proof.inspect_locked(verifier,project,audit_id)
    with postgres.begin() as verifier:
        verifier.execute(sa.text("SET LOCAL lock_timeout='2s'"))
        result=literary_carry_proof.inspect_locked(verifier, project, audit_id)
        assert result=={'can_reuse_checks':False, 'transport':'test'}
        with postgres() as writer:
            writer.execute(sa.text("SET LOCAL lock_timeout='2s'"))
            # PostgreSQL may have to acquire the target tuple lock before its
            # BEFORE ROW trigger executes. Either lock timeout or the trigger
            # must prevent the update while the verifier owns its source fence.
            with pytest.raises(sa.exc.DBAPIError) as failure:
                writer.execute(sa.text("UPDATE literature_projects SET title='изменено' WHERE id=:id"), {'id':project})
            assert any(word in str(failure.value).lower() for word in ('lock timeout','semantic source guard busy'))
            writer.rollback()
        assert verifier.scalar(sa.select(literature.Project.title).where(literature.Project.id==project))=='Мир'
        with postgres() as writer:
            writer.execute(sa.text("SET LOCAL lock_timeout='1s'"))
            with pytest.raises(sa.exc.DBAPIError):
                writer.execute(sa.text("INSERT INTO routing_revisions(scope,preset,bindings,created_at) VALUES (:p,'custom','{}',1)"), {'p':project})
            writer.rollback()
    assert calls==[True]
    with postgres.begin() as db:
        db.get(literature.Project,project).restored_unverified=True
    with postgres.begin() as db:
        with pytest.raises(ValueError, match='project is unavailable'):
            literary_carry_proof.inspect_locked(db, project, audit_id)


def test_literary_carry_migration_prevents_direct_mutation_and_downgrade(postgres, monkeypatch):
    """The actual 0077 SQL enforces immutability independently of the ORM."""
    from bookfactory import campaigns
    from bookfactory.chapter_audits import ChapterAudit
    from bookfactory import literary_carry_record
    from bookfactory.literary_carry_record import LiteraryCarryRecord
    with postgres() as db:
        project=literature.create_project(literature.ProjectCreate(title='Мир'),db)['id']
        book=literature.create_book(project,literature.BookCreate(title='Книга'),db)['id']
        scene=literature.create_scene(project,book,literature.SceneCreate(title='Сцена',text='Текст'),db)
        chapter=campaigns.create_chapter(project,book,campaigns.ChapterInput(title='Глава'),db)['id']
        branch=branches.main_branch(db,project)
        report=literature.Validation(id=str(uuid4()),project_id=project,scene_id=scene['id'],
            revision_id=scene['revision_id'],status='PASS',coverage={},issues=[])
        db.add(report); db.flush()
        commit=branches.CanonCommit(id=str(uuid4()),project_id=project,branch_id=branch.id,scene_id=scene['id'],
            revision_id=scene['revision_id'],validation_id=report.id,snapshot={},fact_ids=[])
        audit=ChapterAudit(id=str(uuid4()),project_id=project,chapter_id=chapter,branch_id=branch.id,
            status='PASS',binding={},manifest={},manifest_sha256='0'*64)
        db.add_all([commit,audit]); db.commit(); commit_id=commit.id; audit_id=audit.id
    path=Path(__file__).parents[1]/'alembic'/'versions'/'0077_semantic_carry.py'
    spec=importlib.util.spec_from_file_location('literary_carry_migration_test',path)
    migration=importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
    with postgres.begin() as db:
        conn=db.connection()
        from migration_test_helpers import drop_empty_semantic_carry_journal
        drop_empty_semantic_carry_journal(conn, conn.exec_driver_sql('SELECT current_schema()').scalar_one())
        LiteraryCarryRecord.__table__.drop(conn)
        monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(conn)))
        migration.upgrade()
        assert literary_carry_record.record_guard_installed(db)
        row_id=str(uuid4())
        db.add(LiteraryCarryRecord(id=row_id,project_id=project,audit_id=audit_id,
            new_canon_head_id=commit_id,proof={'can_reuse_checks':False},proof_hash='0'*64))
        db.flush()
    # Migration and row are committed before a second connection attempts DDL.
    with postgres.begin() as db:
        conn=db.connection()
        monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(conn)))
        assert literary_carry_record.record_guard_installed(db)
        assert literary_carry_record._lock_record_table(db)
        with postgres() as other:
            other.execute(sa.text("SET LOCAL lock_timeout='1s'"))
            with pytest.raises(sa.exc.DBAPIError):
                other.execute(sa.text('DROP TRIGGER literary_carry_record_immutable ON literary_carry_records'))
            other.rollback()
        with pytest.raises(sa.exc.DBAPIError,match='immutable'):
            with db.begin_nested():
                db.execute(sa.text('UPDATE literary_carry_records SET proof_hash=:v WHERE id=:id'),{'v':'1'*64,'id':row_id})
        with pytest.raises(sa.exc.DBAPIError,match='immutable'):
            with db.begin_nested(): db.execute(sa.text('DELETE FROM literary_carry_records WHERE id=:id'),{'id':row_id})
        schema=conn.exec_driver_sql('SELECT current_schema()').scalar_one()
        q=conn.dialect.identifier_preparer.quote_schema(schema)
        conn.exec_driver_sql(f'DROP TRIGGER literary_carry_record_immutable ON {q}.literary_carry_records')
        assert not literary_carry_record.record_guard_installed(db)
        conn.exec_driver_sql(f'CREATE TRIGGER literary_carry_record_immutable BEFORE UPDATE OR DELETE ON {q}.literary_carry_records FOR EACH ROW EXECUTE FUNCTION {q}.protect_literary_carry_record()')
        assert literary_carry_record.record_guard_installed(db)
        conn.exec_driver_sql(f'CREATE OR REPLACE FUNCTION {q}.protect_literary_carry_record() RETURNS trigger AS $$ BEGIN RETURN NEW; END $$ LANGUAGE plpgsql')
        assert not literary_carry_record.record_guard_installed(db)
        conn.exec_driver_sql(migration.function_ddl(q).replace('CREATE FUNCTION','CREATE OR REPLACE FUNCTION',1))
        assert literary_carry_record.record_guard_installed(db)
        with pytest.raises(RuntimeError,match='Cannot discard'):
            migration.downgrade()
