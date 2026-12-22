"""Allow nullable goal_id with new_goal_payload and patch_group_id on collab_patch.

Revision ID: e61a1b2c3d4f
Revises: e60a1b2c3d4f
Create Date: 2026-12-01 15:10:00.000000
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision, down_revision = "e61a1b2c3d4f", "e60a1b2c3d4f"
branch_labels = depends_on = None
_CK_OR = "goal_id IS NOT NULL OR new_goal_payload IS NOT NULL"
_CK_CM = "status <> 'committed' OR goal_id IS NOT NULL"


def upgrade() -> None:
    op.alter_column("collab_patch", "goal_id", existing_type=sa.Uuid(), nullable=True)
    op.add_column("collab_patch", sa.Column("new_goal_payload", postgresql.JSONB(none_as_null=True), nullable=True))
    op.add_column("collab_patch", sa.Column("patch_group_id", sa.Uuid(), nullable=True))
    op.create_index("ix_collab_patch_org_group", "collab_patch", ["org_id", "patch_group_id"])
    op.create_check_constraint("ck_collab_patch_goal_or_new_goal", "collab_patch", _CK_OR)
    op.create_check_constraint("ck_collab_patch_committed_goal", "collab_patch", _CK_CM)


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(sa.text("LOCK TABLE collab_patch IN ACCESS EXCLUSIVE MODE"))
    q = "SELECT EXISTS (SELECT 1 FROM collab_patch WHERE patch_group_id IS NOT NULL OR new_goal_payload IS NOT NULL OR goal_id IS NULL)"
    if conn.scalar(sa.text(q)):
        raise RuntimeError("存在使用新 Goal 草稿或跨 Goal 联动字段的协作补丁记录，无法降级")
    op.drop_constraint("ck_collab_patch_committed_goal", "collab_patch", type_="check")
    op.drop_constraint("ck_collab_patch_goal_or_new_goal", "collab_patch", type_="check")
    op.drop_index("ix_collab_patch_org_group", table_name="collab_patch")
    op.drop_column("collab_patch", "patch_group_id")
    op.drop_column("collab_patch", "new_goal_payload")
    op.alter_column("collab_patch", "goal_id", existing_type=sa.Uuid(), nullable=False)
