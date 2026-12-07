"""Disposable PostgreSQL upgrade test; synthetic fixtures, no provider calls."""
import json
import os
import subprocess
from copy import deepcopy

import psycopg
from psycopg.types.json import Json

ADMIN='postgresql://bookfactory:local-test-only@localhost:5432/bookfactory'
MIGRATOR='postgresql://migration_ci:synthetic-only@localhost:5432/bookfactory'
RUNTIME='postgresql://runtime_ci:synthetic-only@localhost:5432/bookfactory'

with psycopg.connect(ADMIN, autocommit=True) as db:
    db.execute('CREATE EXTENSION IF NOT EXISTS pg_trgm')
    db.execute('CREATE EXTENSION IF NOT EXISTS vector')
    db.execute("CREATE ROLE migration_ci LOGIN PASSWORD 'synthetic-only' NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS")
    db.execute("CREATE ROLE runtime_ci LOGIN PASSWORD 'synthetic-only' NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS")
    db.execute('ALTER SCHEMA public OWNER TO migration_ci')
    db.execute('REVOKE ALL ON SCHEMA public FROM PUBLIC')
    db.execute('GRANT USAGE ON SCHEMA public TO runtime_ci')
    db.execute('ALTER DEFAULT PRIVILEGES FOR ROLE migration_ci IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO runtime_ci')
    db.execute('ALTER DEFAULT PRIVILEGES FOR ROLE migration_ci IN SCHEMA public GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO runtime_ci')

env=deepcopy(os.environ)
env['DATABASE_URL']=MIGRATOR.replace('postgresql://','postgresql+psycopg://')
subprocess.run(['.venv/bin/alembic','upgrade','0074_inplace_resume_decisions'],check=True,env=env)

with psycopg.connect(MIGRATOR) as db:
    db.execute("INSERT INTO literature_projects(id,title,description,wizard_config,status,restored_unverified,editorial_epoch,created_at) VALUES ('p','Синтетический проект','описание',%s,'active',false,0,now())",[Json({})])
    db.execute("INSERT INTO literature_branches(id,project_id,title,is_main,archived,parent_snapshot,created_at) VALUES ('b','p','Основная',true,false,%s,now())",[Json({})])
    db.execute("INSERT INTO literature_books(id,project_id,title,description,\"order\") VALUES ('book','p','Книга','',0)")
    db.execute("INSERT INTO literature_scenes(id,project_id,book_id,title,\"order\") VALUES ('scene','p','book','Сцена',0)")
    db.execute("INSERT INTO literature_revisions(id,scene_id,text,sha256,source,created_at) VALUES ('rev','scene','Тестовый текст',%s,'human',now())",['a'*64])
    db.execute("UPDATE literature_scenes SET revision_id='rev',accepted_revision_id='rev' WHERE id='scene'")
    db.execute("INSERT INTO literature_branch_heads(branch_id,scene_id,draft_revision_id,accepted_revision_id) VALUES ('b','scene','rev','rev')")
    db.execute("INSERT INTO literature_validations(id,project_id,scene_id,revision_id,status,coverage,issues,created_at) VALUES ('v','p','scene','rev','PASS',%s,%s,now())",[Json({}),Json([])])
    db.execute("INSERT INTO literature_facts(id,project_id,subject,predicate,value,source_type,status,modality) VALUES ('fact','p','Кот','цвет','рыжий','author_declaration','accepted','narrated_observation')")
    db.execute("INSERT INTO literature_canon_commits(id,project_id,branch_id,scene_id,revision_id,validation_id,snapshot,fact_ids,created_at) VALUES ('c','p','b','scene','rev','v',%s,%s,now())",[Json({'facts':['fact']}),Json(['fact'])])
    db.execute("UPDATE literature_branches SET canon_head_id='c' WHERE id='b'")
    db.commit()
    def snapshot(conn):
        return [conn.execute(sql).fetchall() for sql in (
            'SELECT id,title,description,wizard_config,status,restored_unverified,editorial_epoch FROM literature_projects ORDER BY id',
            'SELECT id,scene_id,text,sha256,source FROM literature_revisions ORDER BY id',
            'SELECT id,project_id,subject,predicate,value,status FROM literature_facts ORDER BY id',
            'SELECT id,project_id,branch_id,scene_id,revision_id,validation_id,snapshot,fact_ids FROM literature_canon_commits ORDER BY id',
            'SELECT branch_id,scene_id,draft_revision_id,accepted_revision_id FROM literature_branch_heads ORDER BY branch_id,scene_id',
        )]
    before=snapshot(db)

subprocess.run(['.venv/bin/alembic','upgrade','0078_scene_local_checkpoints'],check=True,env=env)
subprocess.run(['.venv/bin/alembic','check'],check=True,env=env)

with psycopg.connect(RUNTIME) as db:
    assert db.execute('SELECT current_user').fetchone()[0]=='runtime_ci'
    assert snapshot(db)==before, 'Existing project, revisions, accepted facts or canon changed during upgrade'
    assert db.execute("SELECT literary_provenance_v FROM literature_canon_commits WHERE id='c'").fetchone()[0] is None
    assert db.execute("SELECT version_num FROM alembic_version").fetchone()[0]=='0078_scene_local_checkpoints'
    assert not db.execute("SELECT has_schema_privilege(current_user,'public','CREATE')").fetchone()[0]
    for table in ('batch_writer_fences','batch_writer_fence_releases','literary_carry_records','scene_local_checkpoints'):
        assert db.execute("SELECT has_table_privilege(current_user,%s,'INSERT')",[table]).fetchone()[0],table
    db.execute("UPDATE literature_projects SET description='новое описание' WHERE id='p'")
    assert db.execute("SELECT description FROM literature_projects WHERE id='p'").fetchone()[0]=='новое описание'
    db.execute("INSERT INTO literature_canon_commits(id,project_id,branch_id,scene_id,revision_id,validation_id,snapshot,fact_ids,created_at) VALUES ('new','p','b','scene','rev','v',%s,%s,now())",[Json({}),Json([])])
    assert db.execute("SELECT literary_provenance_v FROM literature_canon_commits WHERE id='new'").fetchone()[0]==1
    db.commit()
    try:
        db.execute("UPDATE literature_canon_commits SET snapshot='{}' WHERE id='new'")
        raise AssertionError('Runtime modified protected commit')
    except psycopg.Error as error:
        assert 'immutable' in str(error)
        db.rollback()
    try:
        db.execute('ALTER TABLE literature_canon_commits DISABLE TRIGGER literary_canon_commit_immutable')
        raise AssertionError('Runtime disabled protection')
    except psycopg.errors.InsufficientPrivilege:
        db.rollback()
    checks=db.execute("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal AND tgenabled IN ('O','A') AND tgname IN ('literary_canon_commit_stamp','literary_canon_commit_immutable','batch_writer_fences_immutable','literary_carry_record_immutable','scene_local_checkpoint_immutable')").fetchall()
    assert len(checks)==5, checks
print('PASS: populated 0074 to 0078 upgrade, runtime role, legacy data and trigger checks; synthetic only')
