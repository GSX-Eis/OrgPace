"""Add stage fields, draft_spec, rejection_mode, and bot_session goal_id.

Revision ID: e65a1b2c3d4f
Revises: e64a1b2c3d4f
Create Date: 2026-12-11 16:50:00.000000
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "e65a1b2c3d4f"
down_revision = "e64a1b2c3d4f"
branch_labels = depends_on = None


def upgrade() -> None:
    jb = postgresql.JSONB(none_as_null=True, astext_type=sa.Text())
    C = sa.Column
    for tbl, col in (
        (
            "collab_work",
            C(
                "is_stage",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("false"),
            ),
        ),
        (
            "collab_work",
            C("stage_goal", sa.String(), nullable=False, server_default=sa.text("''")),
        ),
        (
            "collab_work",
            C("sort_order", sa.Integer(), nullable=False, server_default=sa.text("0")),
        ),
        ("collab_work", C("draft_spec", jb, nullable=True)),
        (
            "collab_goal",
            C(
                "rejection_mode",
                sa.String(),
                nullable=False,
                server_default=sa.text("'vacate_one'"),
            ),
        ),
        ("collab_goal", C("draft_source_scope", jb, nullable=True)),
        ("bot_session", C("goal_id", sa.Uuid(), nullable=True)),
    ):
        op.add_column(tbl, col)
    op.create_check_constraint(
        "ck_collab_goal_rejection_mode",
        "collab_goal",
        "rejection_mode IN ('vacate_one', 'all_or_nothing')",
    )
    op.create_foreign_key(
        "fk_bot_session_goal",
        "bot_session",
        "collab_goal",
        ["org_id", "goal_id"],
        ["org_id", "id"],
        ondelete="SET NULL (goal_id)",
    )
    op.create_index(
        "ix_bot_session_org_emp_goal",
        "bot_session",
        ["org_id", "employee_id", "goal_id"],
    )
    op.execute(
        "UPDATE collab_goal g SET status = 'active' WHERE g.status = 'draft' AND ("
        "EXISTS (SELECT 1 FROM collab_commitment c WHERE c.org_id = g.org_id AND c.goal_id = g.id)"
        " OR EXISTS (SELECT 1 FROM collab_patch p WHERE p.org_id = g.org_id AND p.goal_id = g.id AND p.status = 'committed'))"
    )


def downgrade() -> None:
    op.drop_index("ix_bot_session_org_emp_goal", table_name="bot_session")
    op.drop_constraint("fk_bot_session_goal", "bot_session", type_="foreignkey")
    op.drop_column("bot_session", "goal_id")
    op.drop_constraint("ck_collab_goal_rejection_mode", "collab_goal", type_="check")
    op.drop_column("collab_goal", "draft_source_scope")
    op.drop_column("collab_goal", "rejection_mode")
    for name in ("draft_spec", "sort_order", "stage_goal", "is_stage"):
        op.drop_column("collab_work", name)
