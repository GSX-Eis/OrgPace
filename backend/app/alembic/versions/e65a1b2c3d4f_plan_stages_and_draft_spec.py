"""Add stage fields, draft_spec, rejection_mode, and bot_session goal_id.

Revision ID: e65a1b2c3d4f
Revises: e64a1b2c3d4f
Create Date: 2026-12-11 16:50:00.000000
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision, down_revision, branch_labels, depends_on = "e65a1b2c3d4f", "e64a1b2c3d4f", None, None


def upgrade() -> None:
    for col in (
        sa.Column("is_stage", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("stage_goal", sa.String(), nullable=False, server_default=sa.text("''")),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("draft_spec", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
    ):
        op.add_column("collab_work", col)
    op.add_column("collab_goal", sa.Column("rejection_mode", sa.String(), nullable=False, server_default=sa.text("'vacate_one'")))
    op.create_check_constraint("ck_collab_goal_rejection_mode", "collab_goal", "rejection_mode IN ('vacate_one', 'all_or_nothing')")
    op.add_column("bot_session", sa.Column("goal_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("fk_bot_session_goal", "bot_session", "collab_goal", ["org_id", "goal_id"], ["org_id", "id"], ondelete="SET NULL (goal_id)")
    op.create_index("ix_bot_session_org_emp_goal", "bot_session", ["org_id", "employee_id", "goal_id"])


def downgrade() -> None:
    op.drop_index("ix_bot_session_org_emp_goal", table_name="bot_session")
    op.drop_constraint("fk_bot_session_goal", "bot_session", type_="foreignkey")
    op.drop_column("bot_session", "goal_id")
    op.drop_constraint("ck_collab_goal_rejection_mode", "collab_goal", type_="check")
    op.drop_column("collab_goal", "rejection_mode")
    for name in ("draft_spec", "sort_order", "stage_goal", "is_stage"):
        op.drop_column("collab_work", name)
