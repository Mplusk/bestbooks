"""Protect inert semantic guard evidence from updates and deletion."""
from alembic import op
import sqlalchemy as sa

revision = '0060_semantic_guard_evidence'
down_revision = '0059_semantic_pair_tasks'
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    dialect = bind.dialect.name
    if dialect == 'postgresql':
        schema = bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema:
            raise RuntimeError('No current schema for semantic guard upgrade')
        quoted = bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f"""CREATE FUNCTION {quoted}.prevent_semantic_guard_mutation() RETURNS trigger AS $$
        BEGIN
          IF OLD.kind = 'semantic_guard' OR (TG_OP = 'UPDATE' AND NEW.kind = 'semantic_guard') THEN
            RAISE EXCEPTION 'semantic guard evidence is immutable';
          END IF;
          IF TG_OP = 'DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
        END; $$ LANGUAGE plpgsql""")
        op.execute(f"""CREATE TRIGGER semantic_guard_immutable BEFORE UPDATE OR DELETE ON {quoted}.archive_history
                      FOR EACH ROW EXECUTE FUNCTION {quoted}.prevent_semantic_guard_mutation()""")
    elif dialect == 'sqlite':
        op.execute("""CREATE TRIGGER semantic_guard_immutable_update BEFORE UPDATE ON archive_history
                      WHEN OLD.kind = 'semantic_guard' OR NEW.kind = 'semantic_guard'
                      BEGIN SELECT RAISE(ABORT, 'semantic guard evidence is immutable'); END""")
        op.execute("""CREATE TRIGGER semantic_guard_immutable_delete BEFORE DELETE ON archive_history
                      WHEN OLD.kind = 'semantic_guard'
                      BEGIN SELECT RAISE(ABORT, 'semantic guard evidence is immutable'); END""")


def downgrade():
    bind = op.get_bind()
    schema = None
    if bind.dialect.name == 'postgresql':
        schema = bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema:
            raise RuntimeError('No current schema for semantic guard downgrade')
        quoted = bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'LOCK TABLE {quoted}.archive_history IN ACCESS EXCLUSIVE MODE')
    table = sa.table('archive_history', sa.column('kind', sa.String), schema=schema)
    if bind.execute(sa.select(table.c.kind).where(table.c.kind == 'semantic_guard').limit(1)).first():
        raise RuntimeError('Cannot discard semantic guard evidence protection')
    if bind.dialect.name == 'postgresql':
        op.execute(f'DROP TRIGGER semantic_guard_immutable ON {quoted}.archive_history')
        op.execute(f'DROP FUNCTION {quoted}.prevent_semantic_guard_mutation()')
    elif bind.dialect.name == 'sqlite':
        op.execute('DROP TRIGGER semantic_guard_immutable_update')
        op.execute('DROP TRIGGER semantic_guard_immutable_delete')
