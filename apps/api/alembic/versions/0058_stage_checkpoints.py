"""Conservative stage evidence ledger; not an executable cache."""
from alembic import op
import sqlalchemy as sa

revision = "0058_stage_checkpoints"
down_revision = "0057_scene_disclosure"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "stage_attempt_plans",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False),
        sa.Column("run_id", sa.String(36), sa.ForeignKey("editorial_runs.id"), nullable=False),
        sa.Column("fence", sa.Integer, nullable=False),
        sa.Column("stage_index", sa.Integer, nullable=False),
        sa.Column("plan", sa.JSON, nullable=False), sa.Column("plan_hash", sa.String(64), nullable=False),
        sa.UniqueConstraint("run_id", "fence", name="uq_stage_attempt_plan_run_fence"),
    )
    op.create_index("ix_stage_attempt_plans_project_id", "stage_attempt_plans", ["project_id"])
    op.create_index("ix_stage_attempt_plans_run_id", "stage_attempt_plans", ["run_id"])
    op.create_table(
        "stage_attempt_dispatches",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False),
        sa.Column("run_id", sa.String(36), sa.ForeignKey("editorial_runs.id"), nullable=False),
        sa.Column("fence", sa.Integer, nullable=False),
        sa.Column("plan_id", sa.String(36), sa.ForeignKey("stage_attempt_plans.id"), nullable=False),
        sa.Column("dispatch", sa.JSON, nullable=False), sa.Column("dispatch_hash", sa.String(64), nullable=False),
        sa.UniqueConstraint("run_id", "fence", name="uq_stage_attempt_dispatch_run_fence"),
    )
    op.create_index("ix_stage_attempt_dispatches_project_id", "stage_attempt_dispatches", ["project_id"])
    op.create_index("ix_stage_attempt_dispatches_run_id", "stage_attempt_dispatches", ["run_id"])
    op.create_table(
        "stage_checkpoints",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False),
        sa.Column("run_id", sa.String(36), sa.ForeignKey("editorial_runs.id"), nullable=False),
        sa.Column("stage_index", sa.Integer, nullable=False),
        sa.Column("commitment", sa.JSON, nullable=False),
        sa.Column("commitment_hash", sa.String(64), nullable=False),
        sa.UniqueConstraint("run_id", "stage_index", name="uq_stage_checkpoint_run_index"),
    )
    op.create_index("ix_stage_checkpoints_project_id", "stage_checkpoints", ["project_id"])
    op.create_index("ix_stage_checkpoints_run_id", "stage_checkpoints", ["run_id"])
    op.create_table(
        "stage_reuse_intents",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False),
        sa.Column("run_id", sa.String(36), sa.ForeignKey("editorial_runs.id"), nullable=False),
        sa.Column("origin_run_id", sa.String(36), sa.ForeignKey("editorial_runs.id"), nullable=False),
        sa.Column("plan_id", sa.String(36), sa.ForeignKey("stage_attempt_plans.id"), nullable=False),
        sa.Column("stage_index", sa.Integer, nullable=False), sa.Column("intent", sa.JSON, nullable=False),
        sa.Column("intent_hash", sa.String(64), nullable=False),
        sa.UniqueConstraint("run_id", name="uq_stage_reuse_intent_run"),
        sa.UniqueConstraint("project_id", "origin_run_id", "plan_id", "stage_index", name="uq_stage_reuse_intent_origin"),
    )
    op.create_index("ix_stage_reuse_intents_project_id", "stage_reuse_intents", ["project_id"])
    op.create_index("ix_stage_reuse_intents_run_id", "stage_reuse_intents", ["run_id"])
    op.create_table(
        "stage_reuse_decisions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False),
        sa.Column("run_id", sa.String(36), sa.ForeignKey("editorial_runs.id"), nullable=False),
        sa.Column("stage_index", sa.Integer, nullable=False), sa.Column("decision", sa.JSON, nullable=False),
        sa.Column("decision_hash", sa.String(64), nullable=False),
        sa.UniqueConstraint("run_id", "stage_index", name="uq_stage_reuse_run_index"),
    )
    op.create_index("ix_stage_reuse_decisions_project_id", "stage_reuse_decisions", ["project_id"])
    op.create_index("ix_stage_reuse_decisions_run_id", "stage_reuse_decisions", ["run_id"])
    if op.get_bind().dialect.name == "postgresql":
        op.execute("""CREATE FUNCTION prevent_stage_evidence_mutation() RETURNS trigger AS $$
        BEGIN RAISE EXCEPTION 'stage evidence is immutable'; END;
        $$ LANGUAGE plpgsql""")
        op.execute("""CREATE TRIGGER stage_checkpoint_immutable BEFORE UPDATE OR DELETE
        ON stage_checkpoints FOR EACH ROW EXECUTE FUNCTION prevent_stage_evidence_mutation()""")
        op.execute("""CREATE TRIGGER stage_plan_immutable BEFORE UPDATE OR DELETE
        ON stage_attempt_plans FOR EACH ROW EXECUTE FUNCTION prevent_stage_evidence_mutation()""")
        op.execute("""CREATE TRIGGER stage_dispatch_immutable BEFORE UPDATE OR DELETE
        ON stage_attempt_dispatches FOR EACH ROW EXECUTE FUNCTION prevent_stage_evidence_mutation()""")
        op.execute("""CREATE TRIGGER stage_reuse_immutable BEFORE UPDATE OR DELETE
        ON stage_reuse_decisions FOR EACH ROW EXECUTE FUNCTION prevent_stage_evidence_mutation()""")
        op.execute("""CREATE TRIGGER stage_reuse_intent_immutable BEFORE UPDATE OR DELETE
        ON stage_reuse_intents FOR EACH ROW EXECUTE FUNCTION prevent_stage_evidence_mutation()""")


def downgrade():
    if op.get_bind().dialect.name == "postgresql":
        op.execute("LOCK TABLE stage_reuse_intents, stage_reuse_decisions, stage_checkpoints, stage_attempt_dispatches, stage_attempt_plans IN ACCESS EXCLUSIVE MODE")
    intents = sa.table("stage_reuse_intents", sa.column("id", sa.String))
    if op.get_bind().execute(sa.select(intents.c.id).limit(1)).first():
        raise RuntimeError("Cannot discard stage reuse intent evidence")
    decisions = sa.table("stage_reuse_decisions", sa.column("id", sa.String))
    if op.get_bind().execute(sa.select(decisions.c.id).limit(1)).first():
        raise RuntimeError("Cannot discard stage reuse evidence")
    table = sa.table("stage_checkpoints", sa.column("id", sa.String))
    if op.get_bind().execute(sa.select(table.c.id).limit(1)).first():
        raise RuntimeError("Cannot discard stage checkpoint evidence")
    plans = sa.table("stage_attempt_plans", sa.column("id", sa.String))
    if op.get_bind().execute(sa.select(plans.c.id).limit(1)).first():
        raise RuntimeError("Cannot discard stage attempt evidence")
    dispatches = sa.table("stage_attempt_dispatches", sa.column("id", sa.String))
    if op.get_bind().execute(sa.select(dispatches.c.id).limit(1)).first():
        raise RuntimeError("Cannot discard stage dispatch evidence")
    op.drop_index("ix_stage_reuse_decisions_run_id", table_name="stage_reuse_decisions")
    op.drop_index("ix_stage_reuse_decisions_project_id", table_name="stage_reuse_decisions")
    op.drop_table("stage_reuse_decisions")
    op.drop_index("ix_stage_reuse_intents_run_id", table_name="stage_reuse_intents")
    op.drop_index("ix_stage_reuse_intents_project_id", table_name="stage_reuse_intents")
    op.drop_table("stage_reuse_intents")
    op.drop_index("ix_stage_checkpoints_run_id", table_name="stage_checkpoints")
    op.drop_index("ix_stage_checkpoints_project_id", table_name="stage_checkpoints")
    op.drop_table("stage_checkpoints")
    op.drop_index("ix_stage_attempt_dispatches_run_id", table_name="stage_attempt_dispatches")
    op.drop_index("ix_stage_attempt_dispatches_project_id", table_name="stage_attempt_dispatches")
    op.drop_table("stage_attempt_dispatches")
    op.drop_index("ix_stage_attempt_plans_run_id", table_name="stage_attempt_plans")
    op.drop_index("ix_stage_attempt_plans_project_id", table_name="stage_attempt_plans")
    op.drop_table("stage_attempt_plans")
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION prevent_stage_evidence_mutation()")
