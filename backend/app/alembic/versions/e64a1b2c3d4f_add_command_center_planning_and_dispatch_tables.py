"""Add command center planning goal, doc, dispatch suggestion tables and collab_goal bindings.

Revision ID: e64a1b2c3d4f
Revises: e63a1b2c3d4f
Create Date: 2026-12-09 18:30:00.000000
"""

from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "e64a1b2c3d4f"
down_revision = "e63a1b2c3d4f"
branch_labels = depends_on = None
_JB = postgresql.JSONB(astext_type=sa.Text())


def _en(name: str, *vals: str) -> sa.Enum:
    return sa.Enum(*vals, name=name, native_enum=False, create_constraint=True)


def _base_cols() -> tuple[sa.Column[Any], ...]:
    return (
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
    )


def upgrade() -> None:
    f, s_empty, jb_l, jb_d = (
        sa.text("false"),
        sa.text("''"),
        sa.text("'[]'::jsonb"),
        sa.text("'{}'::jsonb"),
    )
    op.create_table(
        "collab_plan_goal",
        *_base_cols(),
        sa.Column("kind", _en("plangoalkind", "north_star", "objective", "key_result"), nullable=False),
        sa.Column("parent_id", sa.Uuid(), nullable=True),
        sa.Column("quarter", sa.String(), nullable=True),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=False, server_default=s_empty),
        sa.Column("achieved", sa.Boolean(), nullable=False, server_default=f),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("owner_user_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["org_id"], ["organization.id"]),
        sa.ForeignKeyConstraint(["org_id", "parent_id"], ["collab_plan_goal.org_id", "collab_plan_goal.id"]),
        sa.ForeignKeyConstraint(["org_id", "owner_user_id"], ["org_membership.org_id", "org_membership.user_id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "id"),
        sa.CheckConstraint("parent_id IS NULL OR parent_id <> id", name="ck_collab_plan_goal_parent_not_self"),
    )
    op.create_index(op.f("ix_collab_plan_goal_org_id"), "collab_plan_goal", ["org_id"])
    op.create_index("ix_collab_plan_goal_org_quarter", "collab_plan_goal", ["org_id", "quarter"])
    op.create_index("ix_collab_plan_goal_org_parent", "collab_plan_goal", ["org_id", "parent_id"])

    op.create_table(
        "collab_plan_doc",
        *_base_cols(),
        sa.Column("plan_goal_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("doc_kind", _en("plandockind", "plan", "adr", "decision", "note"), nullable=False),
        sa.Column("content", sa.Text(), nullable=False, server_default=s_empty),
        sa.Column("author_user_id", sa.Uuid(), nullable=False),
        sa.Column("source_project_id", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(["org_id"], ["organization.id"]),
        sa.ForeignKeyConstraint(["org_id", "plan_goal_id"], ["collab_plan_goal.org_id", "collab_plan_goal.id"]),
        sa.ForeignKeyConstraint(["org_id", "author_user_id"], ["org_membership.org_id", "org_membership.user_id"]),
        sa.ForeignKeyConstraint(["org_id", "source_project_id"], ["collab_goal.org_id", "collab_goal.id"], name="fk_collab_plan_doc_source_project", ondelete="SET NULL (source_project_id)"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "id"),
    )
    op.create_index(op.f("ix_collab_plan_doc_org_id"), "collab_plan_doc", ["org_id"])
    op.create_index("ix_collab_plan_doc_org_plan_goal", "collab_plan_doc", ["org_id", "plan_goal_id"])
    op.create_index("ix_collab_plan_doc_org_source_project", "collab_plan_doc", ["org_id", "source_project_id"])

    op.create_table(
        "collab_dispatch_suggestion",
        *_base_cols(),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("work_id", sa.Uuid(), nullable=True),
        sa.Column("suggestion_kind", _en("dispatchsuggestionkind", "wake_downstream", "critical_path_blocker", "load_rebalance"), nullable=False),
        sa.Column("fingerprint", sa.String(), nullable=False),
        sa.Column("status", _en("dispatchsuggestionstatus", "pending", "adopted", "auto_executed", "ignored"), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("is_critical", sa.Boolean(), nullable=False, server_default=f),
        sa.Column("action_summary", sa.String(), nullable=False),
        sa.Column("reason", sa.String(), nullable=False, server_default=s_empty),
        sa.Column("expected_benefit", sa.String(), nullable=False, server_default=s_empty),
        sa.Column("affected_project_ids", _JB, nullable=False, server_default=jb_l),
        sa.Column("affected_employee_ids", _JB, nullable=False, server_default=jb_l),
        sa.Column("before_snapshot", _JB, nullable=False, server_default=jb_d),
        sa.Column("after_snapshot", _JB, nullable=False, server_default=jb_d),
        sa.Column("action_payload", _JB, nullable=False, server_default=jb_d),
        sa.Column("audit_event_id", sa.Uuid(), nullable=True),
        sa.Column("resolved_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["org_id"], ["organization.id"]),
        sa.ForeignKeyConstraint(["org_id", "project_id"], ["collab_goal.org_id", "collab_goal.id"]),
        sa.ForeignKeyConstraint(["org_id", "work_id"], ["collab_work.org_id", "collab_work.id"], name="fk_collab_dispatch_suggestion_work", ondelete="SET NULL (work_id)"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "id"),
        sa.UniqueConstraint("org_id", "project_id", "fingerprint", name="uq_collab_dispatch_suggestion_fingerprint"),
    )
    op.create_index(op.f("ix_collab_dispatch_suggestion_org_id"), "collab_dispatch_suggestion", ["org_id"])
    op.create_index("ix_collab_dispatch_suggestion_org_proj_status", "collab_dispatch_suggestion", ["org_id", "project_id", "status"])

    op.add_column("collab_goal", sa.Column("plan_goal_id", sa.Uuid(), nullable=True))
    op.add_column("collab_goal", sa.Column("auto_execute_enabled", sa.Boolean(), nullable=False, server_default=f))
    op.create_foreign_key("fk_collab_goal_plan_goal", "collab_goal", "collab_plan_goal", ["org_id", "plan_goal_id"], ["org_id", "id"], ondelete="SET NULL (plan_goal_id)")
    op.create_index("ix_collab_goal_org_plan_goal", "collab_goal", ["org_id", "plan_goal_id"])


def downgrade() -> None:
    op.drop_index("ix_collab_goal_org_plan_goal", table_name="collab_goal")
    op.drop_constraint("fk_collab_goal_plan_goal", "collab_goal", type_="foreignkey")
    op.drop_column("collab_goal", "auto_execute_enabled")
    op.drop_column("collab_goal", "plan_goal_id")
    op.drop_table("collab_dispatch_suggestion")
    op.drop_table("collab_plan_doc")
    op.drop_table("collab_plan_goal")
