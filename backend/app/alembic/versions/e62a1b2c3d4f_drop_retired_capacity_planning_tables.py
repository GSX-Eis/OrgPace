"""Drop 13 retired capacity/planning tables with E41/D-024 full-state lock.

Revision ID: e62a1b2c3d4f
Revises: e61a1b2c3d4f
Create Date: 2026-12-02 18:00:00.000000
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "e62a1b2c3d4f"
down_revision = "e61a1b2c3d4f"
branch_labels = None
depends_on = None

_RETIRED_TABLES_DROP_ORDER: tuple[str, ...] = (
    "planning_option",
    "planning_snapshot",
    "planning_case",
    "capacity_extension_request",
    "capacity_assignment_task",
    "capacity_approval",
    "capacity_assignment",
    "capacity_proposal_line",
    "capacity_proposal",
    "capacity_demand_event",
    "capacity_demand_dependency",
    "capacity_demand",
    "capacity_project",
)
_LOCK_UPGRADE_SQL = (
    "LOCK TABLE "
    + ", ".join([*_RETIRED_TABLES_DROP_ORDER, "capacity_inbox_link"])
    + " IN ACCESS EXCLUSIVE MODE"
)
_REASON_CODE_CHECK = (
    "reason_code IN ('capacity', 'skill', 'timing', 'priority', 'scope', 'other')"
)
_TRACKING_STATE_CHECK = (
    "tracking_state IN ('no_tasks', 'on_track', 'tasks_done', 'overdue', "
    "'handed_over', 'status_unknown')"
)


def upgrade() -> None:
    connection = op.get_bind()
    connection.execute(sa.text(_LOCK_UPGRADE_SQL))

    # E41/D-024 fail-closed full-state guard: block on any row regardless of status.
    non_empty: list[str] = []
    for table in _RETIRED_TABLES_DROP_ORDER:
        count = connection.scalar(sa.text(f"SELECT count(*) FROM {table}")) or 0
        if count:
            non_empty.append(f"{table}={count}")
    ext_links = (
        connection.scalar(
            sa.text(
                "SELECT count(*) FROM capacity_inbox_link "
                "WHERE extension_request_id IS NOT NULL"
            )
        )
        or 0
    )
    if ext_links:
        non_empty.append(f"capacity_inbox_link.extension_request_id={ext_links}")
    if non_empty:
        raise RuntimeError(
            "存在未归档的 Phase 5b 退役旧表记录或延期链接关联（"
            + "、".join(non_empty)
            + "），已拒绝删表并完整回滚迁移；请先核验只读备份与归档确认后再执行迁移"
        )

    op.drop_constraint(
        "fk_capacity_inbox_link_extension_request",
        "capacity_inbox_link",
        type_="foreignkey",
    )
    op.drop_column("capacity_inbox_link", "extension_request_id")

    for table in _RETIRED_TABLES_DROP_ORDER:
        op.drop_table(table)


def downgrade() -> None:
    connection = op.get_bind()
    connection.execute(
        sa.text("LOCK TABLE capacity_inbox_link IN ACCESS EXCLUSIVE MODE")
    )

    op.create_table(
        "capacity_project",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("requesting_department_id", sa.Uuid(), nullable=False),
        sa.Column("requester_user_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=100), nullable=False),
        sa.Column("description", sa.String(length=2000), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "id"),
        sa.ForeignKeyConstraint(["org_id"], ["organization.id"]),
        sa.ForeignKeyConstraint(
            ["org_id", "requesting_department_id"],
            ["department.org_id", "department.id"],
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "requester_user_id"],
            ["org_membership.org_id", "org_membership.user_id"],
        ),
        sa.CheckConstraint("length(title) BETWEEN 1 AND 100", name="project_title"),
        sa.CheckConstraint("length(description) <= 2000", name="project_description"),
    )
    op.create_index("ix_capacity_project_org_id", "capacity_project", ["org_id"])

    op.create_table(
        "capacity_demand",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("requesting_department_id", sa.Uuid(), nullable=False),
        sa.Column("requester_user_id", sa.Uuid(), nullable=False),
        sa.Column("target_department_id", sa.Uuid(), nullable=False),
        sa.Column("capability_key", sa.String(), nullable=False),
        sa.Column("capability_name", sa.String(), nullable=False),
        sa.Column("minimum_level", sa.String(), nullable=True),
        sa.Column("headcount", sa.Integer(), nullable=True),
        sa.Column("allocation_percent", sa.Integer(), nullable=True),
        sa.Column("window_start", sa.Date(), nullable=False),
        sa.Column("window_end", sa.Date(), nullable=False),
        sa.Column("description", sa.String(length=2000), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "submitted",
                "replied",
                "accepted",
                "withdrawn",
                name="demandstatus",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("committed_start_date", sa.Date(), nullable=True),
        sa.Column("committed_end_date", sa.Date(), nullable=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=True),
        sa.Column("role_name", sa.String(length=50), nullable=True),
        sa.Column(
            "extra_capabilities",
            JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "id"),
        sa.ForeignKeyConstraint(["org_id"], ["organization.id"]),
        sa.ForeignKeyConstraint(
            ["org_id", "requesting_department_id"],
            ["department.org_id", "department.id"],
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "target_department_id"],
            ["department.org_id", "department.id"],
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "requester_user_id"],
            ["org_membership.org_id", "org_membership.user_id"],
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "project_id"],
            ["capacity_project.org_id", "capacity_project.id"],
            name="fk_demand_project",
        ),
        sa.CheckConstraint(
            "headcount IS NULL OR headcount BETWEEN 1 AND 50",
            name="demand_headcount",
        ),
        sa.CheckConstraint(
            "allocation_percent IS NULL OR allocation_percent BETWEEN 10 AND 100",
            name="demand_allocation",
        ),
        sa.CheckConstraint(
            "committed_end_date >= committed_start_date", name="demand_commitment"
        ),
        sa.CheckConstraint(
            "length(description) BETWEEN 1 AND 2000", name="demand_description"
        ),
        sa.CheckConstraint("window_end >= window_start", name="demand_window"),
        sa.CheckConstraint(
            "project_id IS NULL OR (role_name IS NOT NULL AND length(role_name) BETWEEN 1 AND 50)",
            name="demand_project_role",
        ),
    )
    op.create_index("ix_capacity_demand_org_id", "capacity_demand", ["org_id"])
    op.create_index(
        "ix_capacity_demand_project", "capacity_demand", ["org_id", "project_id"]
    )
    op.create_index(
        "ix_capacity_demand_org_target_status",
        "capacity_demand",
        ["org_id", "target_department_id", "status"],
    )
    op.create_index(
        "ix_capacity_demand_org_requester",
        "capacity_demand",
        ["org_id", "requester_user_id"],
    )

    op.create_table(
        "capacity_demand_dependency",
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("demand_id", sa.Uuid(), nullable=False),
        sa.Column("depends_on_demand_id", sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint("org_id", "demand_id", "depends_on_demand_id"),
        sa.ForeignKeyConstraint(
            ["org_id", "project_id"],
            ["capacity_project.org_id", "capacity_project.id"],
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "demand_id"], ["capacity_demand.org_id", "capacity_demand.id"]
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "depends_on_demand_id"],
            ["capacity_demand.org_id", "capacity_demand.id"],
        ),
        sa.CheckConstraint(
            "demand_id <> depends_on_demand_id", name="dependency_not_self"
        ),
    )
    op.create_index(
        "ix_capacity_demand_dependency_project",
        "capacity_demand_dependency",
        ["org_id", "project_id"],
    )

    op.create_table(
        "capacity_demand_event",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("demand_id", sa.Uuid(), nullable=False),
        sa.Column(
            "kind",
            sa.Enum(
                "submitted",
                "replied",
                "follow_up",
                "accepted",
                "withdrawn",
                "commitment_changed",
                "committed",
                "proposal_failed",
                name="demandeventkind",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("actor_user_id", sa.Uuid(), nullable=False),
        sa.Column("reason_code", sa.String(), nullable=True),
        sa.Column("text", sa.String(length=2000), nullable=False),
        sa.Column(
            "outcome",
            sa.Enum(
                "can_do",
                "partial",
                "not_now",
                name="demandoutcome",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=True,
        ),
        sa.Column("start_date", sa.Date(), nullable=True),
        sa.Column("end_date", sa.Date(), nullable=True),
        sa.Column("basis", JSONB(), nullable=False),
        sa.Column("via", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "id"),
        sa.ForeignKeyConstraint(["org_id"], ["organization.id"]),
        sa.ForeignKeyConstraint(
            ["org_id", "demand_id"], ["capacity_demand.org_id", "capacity_demand.id"]
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "actor_user_id"],
            ["org_membership.org_id", "org_membership.user_id"],
        ),
        sa.CheckConstraint(
            "via IN ('web', 'bot', 'feishu', 'mcp')", name="demand_event_via"
        ),
        sa.CheckConstraint("length(text) <= 2000", name="demand_event_text"),
        sa.CheckConstraint(_REASON_CODE_CHECK, name="demand_event_reason_code"),
    )
    op.create_index(
        "ix_capacity_demand_event_org_id", "capacity_demand_event", ["org_id"]
    )
    op.create_index(
        "ix_capacity_demand_event_org_demand_created",
        "capacity_demand_event",
        ["org_id", "demand_id", "created_at"],
    )

    op.create_table(
        "capacity_proposal",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("demand_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "pending",
                "committed",
                "failed",
                "withdrawn",
                name="proposalstatus",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("fail_reason", sa.String(), nullable=True),
        sa.Column("source_option_id", sa.Uuid(), nullable=False),
        sa.Column("replaces_proposal_id", sa.Uuid(), nullable=True),
        sa.Column("demand_revision", sa.Integer(), nullable=False),
        sa.Column("proposed_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("hold_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("committed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "id"),
        sa.ForeignKeyConstraint(["org_id"], ["organization.id"]),
        sa.ForeignKeyConstraint(
            ["org_id", "demand_id"], ["capacity_demand.org_id", "capacity_demand.id"]
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "replaces_proposal_id"],
            ["capacity_proposal.org_id", "capacity_proposal.id"],
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "proposed_by_user_id"],
            ["org_membership.org_id", "org_membership.user_id"],
        ),
        sa.CheckConstraint("kind IN ('initial', 'change')", name="proposal_kind"),
        sa.CheckConstraint(
            "(status = 'failed' AND fail_reason IS NOT NULL AND fail_reason IN "
            "('rejected', 'expired', 'recheck_failed', 'borrow_declined')) OR "
            "(status <> 'failed' AND fail_reason IS NULL)",
            name="proposal_failure",
        ),
    )
    op.create_index("ix_capacity_proposal_org_id", "capacity_proposal", ["org_id"])
    op.create_index(
        "uq_capacity_proposal_pending",
        "capacity_proposal",
        ["org_id", "demand_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )

    op.create_table(
        "capacity_proposal_line",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("proposal_id", sa.Uuid(), nullable=False),
        sa.Column("employee_id", sa.Uuid(), nullable=True),
        sa.Column("lender_department_id", sa.Uuid(), nullable=True),
        sa.Column("allocation_percent", sa.Integer(), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("outside_basis", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "id"),
        sa.UniqueConstraint("org_id", "proposal_id", "id"),
        sa.ForeignKeyConstraint(["org_id"], ["organization.id"]),
        sa.ForeignKeyConstraint(
            ["org_id", "proposal_id"],
            ["capacity_proposal.org_id", "capacity_proposal.id"],
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "employee_id"], ["employee.org_id", "employee.id"]
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "lender_department_id"],
            ["department.org_id", "department.id"],
        ),
        sa.CheckConstraint(
            "employee_id IS NOT NULL OR lender_department_id IS NOT NULL",
            name="proposal_line_subject",
        ),
        sa.CheckConstraint(
            "allocation_percent BETWEEN 10 AND 100", name="proposal_line_allocation"
        ),
        sa.CheckConstraint("start_date <= end_date", name="proposal_line_dates"),
    )
    op.create_index(
        "ix_capacity_proposal_line_org_id", "capacity_proposal_line", ["org_id"]
    )
    op.create_index(
        "ix_capacity_proposal_line_org_proposal",
        "capacity_proposal_line",
        ["org_id", "proposal_id"],
    )
    op.create_index(
        "ix_capacity_proposal_line_org_employee",
        "capacity_proposal_line",
        ["org_id", "employee_id"],
    )

    op.create_table(
        "capacity_assignment",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("demand_id", sa.Uuid(), nullable=False),
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("allocation_percent", sa.Integer(), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=True),
        sa.Column("due_date", sa.Date(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "active",
                "done",
                "cancelled",
                name="assignmentstatus",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("assigned_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("proposal_line_id", sa.Uuid(), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("tracking_state", sa.String(), nullable=True),
        sa.Column("tracking_changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "id"),
        sa.ForeignKeyConstraint(["org_id"], ["organization.id"]),
        sa.ForeignKeyConstraint(
            ["org_id", "demand_id"], ["capacity_demand.org_id", "capacity_demand.id"]
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "employee_id"], ["employee.org_id", "employee.id"]
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "assigned_by_user_id"],
            ["org_membership.org_id", "org_membership.user_id"],
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "proposal_line_id"],
            ["capacity_proposal_line.org_id", "capacity_proposal_line.id"],
            name="fk_assignment_proposal_line",
        ),
        sa.CheckConstraint(
            "allocation_percent BETWEEN 10 AND 100", name="assignment_allocation"
        ),
        sa.CheckConstraint(
            "start_date IS NULL OR start_date <= due_date", name="assignment_dates"
        ),
        sa.CheckConstraint(_TRACKING_STATE_CHECK, name="assignment_tracking_state"),
    )
    op.create_index("ix_capacity_assignment_org_id", "capacity_assignment", ["org_id"])
    op.create_index(
        "uq_capacity_assignment_active",
        "capacity_assignment",
        ["org_id", "demand_id", "employee_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active' AND proposal_line_id IS NULL"),
    )
    op.create_index(
        "uq_capacity_assignment_proposal_line",
        "capacity_assignment",
        ["org_id", "proposal_line_id"],
        unique=True,
        postgresql_where=sa.text("proposal_line_id IS NOT NULL"),
    )
    op.create_index(
        "ix_capacity_assignment_org_emp_status",
        "capacity_assignment",
        ["org_id", "employee_id", "status"],
    )
    op.create_index(
        "ix_capacity_assignment_org_demand",
        "capacity_assignment",
        ["org_id", "demand_id"],
    )

    op.create_table(
        "capacity_approval",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("proposal_id", sa.Uuid(), nullable=False),
        sa.Column("line_id", sa.Uuid(), nullable=True),
        sa.Column("party", sa.String(), nullable=False),
        sa.Column("decision", sa.String(), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column("reason_code", sa.String(), nullable=True),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("via", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "id"),
        sa.UniqueConstraint(
            "proposal_id",
            "party",
            "line_id",
            name="uq_capacity_approval_party",
            postgresql_nulls_not_distinct=True,
        ),
        sa.ForeignKeyConstraint(["org_id"], ["organization.id"]),
        sa.ForeignKeyConstraint(
            ["org_id", "proposal_id"],
            ["capacity_proposal.org_id", "capacity_proposal.id"],
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "proposal_id", "line_id"],
            [
                "capacity_proposal_line.org_id",
                "capacity_proposal_line.proposal_id",
                "capacity_proposal_line.id",
            ],
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "user_id"],
            ["org_membership.org_id", "org_membership.user_id"],
        ),
        sa.CheckConstraint(
            "party IN ('resource_manager', 'requester', 'lender_manager', 'employee')",
            name="approval_party",
        ),
        sa.CheckConstraint(
            "decision IN ('approved', 'rejected')", name="approval_decision"
        ),
        sa.CheckConstraint(
            "length(reason) <= 500 AND (decision <> 'rejected' OR "
            "(reason IS NOT NULL AND length(trim(reason)) > 0))",
            name="approval_reason",
        ),
        sa.CheckConstraint(
            "via IN ('web', 'bot', 'feishu', 'mcp')", name="approval_via"
        ),
        sa.CheckConstraint(_REASON_CODE_CHECK, name="approval_reason_code"),
    )
    op.create_index("ix_capacity_approval_org_id", "capacity_approval", ["org_id"])
    op.create_index(
        "ix_capacity_approval_org_proposal",
        "capacity_approval",
        ["org_id", "proposal_id"],
    )

    op.create_table(
        "capacity_assignment_task",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("assignment_id", sa.Uuid(), nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=False),
        sa.Column("linked_by_user_id", sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "assignment_id", "task_id"),
        sa.ForeignKeyConstraint(["org_id"], ["organization.id"]),
        sa.ForeignKeyConstraint(
            ["org_id", "assignment_id"],
            ["capacity_assignment.org_id", "capacity_assignment.id"],
        ),
        sa.ForeignKeyConstraint(["org_id", "task_id"], ["task.org_id", "task.id"]),
        sa.ForeignKeyConstraint(
            ["org_id", "linked_by_user_id"],
            ["org_membership.org_id", "org_membership.user_id"],
        ),
    )
    op.create_index(
        "ix_capacity_assignment_task_org_id", "capacity_assignment_task", ["org_id"]
    )

    op.create_table(
        "capacity_extension_request",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "pending",
                "approved",
                "returned",
                name="capacityrequeststatus",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column("decided_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("decided_for_user_id", sa.Uuid(), nullable=True),
        sa.Column("decision_note", sa.String(length=500), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("assignment_id", sa.Uuid(), nullable=False),
        sa.Column("requested_due_date", sa.Date(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "id"),
        sa.ForeignKeyConstraint(["org_id"], ["organization.id"]),
        sa.ForeignKeyConstraint(
            ["org_id", "assignment_id"],
            ["capacity_assignment.org_id", "capacity_assignment.id"],
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "decided_by_user_id"],
            ["org_membership.org_id", "org_membership.user_id"],
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "decided_for_user_id"],
            ["org_membership.org_id", "org_membership.user_id"],
        ),
        sa.CheckConstraint("length(reason) BETWEEN 1 AND 500", name="extension_reason"),
    )
    op.create_index(
        "ix_capacity_extension_request_org_id",
        "capacity_extension_request",
        ["org_id"],
    )
    op.create_index(
        "uq_capacity_extension_pending",
        "capacity_extension_request",
        ["org_id", "assignment_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )

    op.create_table(
        "planning_case",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("demand_id", sa.Uuid(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "id"),
        sa.UniqueConstraint("org_id", "demand_id"),
        sa.ForeignKeyConstraint(["org_id"], ["organization.id"]),
        sa.ForeignKeyConstraint(
            ["org_id", "demand_id"], ["capacity_demand.org_id", "capacity_demand.id"]
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "created_by_user_id"],
            ["org_membership.org_id", "org_membership.user_id"],
        ),
    )
    op.create_index("ix_planning_case_org_id", "planning_case", ["org_id"])

    op.create_table(
        "planning_snapshot",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("case_id", sa.Uuid(), nullable=False),
        sa.Column("data", JSONB(), nullable=False),
        sa.Column("fingerprint", sa.Text(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "id"),
        sa.ForeignKeyConstraint(["org_id"], ["organization.id"]),
        sa.ForeignKeyConstraint(
            ["org_id", "case_id"], ["planning_case.org_id", "planning_case.id"]
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "created_by_user_id"],
            ["org_membership.org_id", "org_membership.user_id"],
        ),
    )
    op.create_index("ix_planning_snapshot_org_id", "planning_snapshot", ["org_id"])
    op.create_index(
        "ix_planning_snapshot_org_case", "planning_snapshot", ["org_id", "case_id"]
    )

    op.create_table(
        "planning_option",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("snapshot_id", sa.Uuid(), nullable=False),
        sa.Column(
            "kind",
            sa.Enum(
                "direct",
                "newcomer",
                "borrow",
                "delay",
                "reduce_scope",
                "phased",
                "custom",
                "optimized",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("params", JSONB(), nullable=False),
        sa.Column(
            "verdict",
            sa.Enum(
                "feasible",
                "conditional",
                "infeasible",
                "insufficient_data",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("findings", JSONB(), nullable=False),
        sa.Column("summary", JSONB(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "id"),
        sa.ForeignKeyConstraint(["org_id"], ["organization.id"]),
        sa.ForeignKeyConstraint(
            ["org_id", "snapshot_id"],
            ["planning_snapshot.org_id", "planning_snapshot.id"],
        ),
    )
    op.create_index("ix_planning_option_org_id", "planning_option", ["org_id"])
    op.create_index(
        "ix_planning_option_org_snapshot",
        "planning_option",
        ["org_id", "snapshot_id"],
    )

    op.add_column(
        "capacity_inbox_link",
        sa.Column("extension_request_id", sa.Uuid(), nullable=True),
    )
    op.execute(
        """
        ALTER TABLE capacity_inbox_link
            ADD CONSTRAINT fk_capacity_inbox_link_extension_request
                FOREIGN KEY (org_id, extension_request_id)
                REFERENCES capacity_extension_request (org_id, id)
                ON DELETE SET NULL (extension_request_id);
        """
    )
