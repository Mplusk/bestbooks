"""Mark and protect only newly created, non-restored canon commits.

Existing and imported commits deliberately remain unmarked: a migration
cannot establish that historical records were immutable before installation.
"""
from alembic import op
import sqlalchemy as sa

revision = '0075_literary_commit_guard'
down_revision = '0074_inplace_resume_decisions'
branch_labels = None
depends_on = None


def function_ddls(q):
    return (
        f'''CREATE FUNCTION {q}.stamp_literary_canon_commit() RETURNS trigger AS $$
            DECLARE trusted boolean;
            BEGIN
              SELECT restored_unverified IS FALSE INTO trusted FROM {q}.literature_projects WHERE id=NEW.project_id;
              IF NOT FOUND THEN RAISE EXCEPTION 'Missing project for canon commit'; END IF;
              NEW.literary_provenance_v := CASE WHEN trusted THEN 1 ELSE NULL END;
              RETURN NEW;
            END;
            $$ LANGUAGE plpgsql''',
        f'''CREATE FUNCTION {q}.protect_literary_canon_commit() RETURNS trigger AS $$
            BEGIN
              IF TG_OP='UPDATE' THEN
                IF OLD.literary_provenance_v IS NOT NULL OR
                   OLD.literary_provenance_v IS DISTINCT FROM NEW.literary_provenance_v THEN
                  RAISE EXCEPTION 'Protected canon commit is immutable';
                END IF;
                RETURN NEW;
              END IF;
              IF OLD.literary_provenance_v IS NOT NULL THEN
                RAISE EXCEPTION 'Protected canon commit is immutable';
              END IF;
              RETURN OLD;
            END;
            $$ LANGUAGE plpgsql''',
    )


def upgrade():
    op.add_column('literature_canon_commits', sa.Column('literary_provenance_v', sa.Integer(), nullable=True))
    bind = op.get_bind()
    if bind.dialect.name == 'postgresql':
        schema = bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema:
            raise RuntimeError('No current schema for canon commit guard')
        q = bind.dialect.identifier_preparer.quote_schema(schema)
        for ddl in function_ddls(q):
            op.execute(ddl)
        op.execute(f'''CREATE TRIGGER literary_canon_commit_stamp BEFORE INSERT
            ON {q}.literature_canon_commits FOR EACH ROW EXECUTE FUNCTION {q}.stamp_literary_canon_commit()''')
        op.execute(f'''CREATE TRIGGER literary_canon_commit_immutable BEFORE UPDATE OR DELETE
            ON {q}.literature_canon_commits FOR EACH ROW EXECUTE FUNCTION {q}.protect_literary_canon_commit()''')


def downgrade():
    bind = op.get_bind()
    if bind.dialect.name == 'postgresql':
        schema = bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        q = bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'LOCK TABLE {q}.literature_canon_commits IN ACCESS EXCLUSIVE MODE')
        if bind.exec_driver_sql(f'SELECT 1 FROM {q}.literature_canon_commits WHERE literary_provenance_v IS NOT NULL LIMIT 1').first():
            raise RuntimeError('Cannot discard protected canon commit provenance')
        op.execute(f'DROP TRIGGER literary_canon_commit_immutable ON {q}.literature_canon_commits')
        op.execute(f'DROP TRIGGER literary_canon_commit_stamp ON {q}.literature_canon_commits')
        op.execute(f'DROP FUNCTION {q}.protect_literary_canon_commit()')
        op.execute(f'DROP FUNCTION {q}.stamp_literary_canon_commit()')
    elif bind.exec_driver_sql('SELECT 1 FROM literature_canon_commits WHERE literary_provenance_v IS NOT NULL LIMIT 1').first():
        raise RuntimeError('Cannot discard protected canon commit provenance')
    op.drop_column('literature_canon_commits', 'literary_provenance_v')
