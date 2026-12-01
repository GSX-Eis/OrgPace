"""Add 6 collab microkernel tables and capacity_setting policy mode columns.

Revision ID: e60a1b2c3d4f
Revises: e59a1b2c3d4f
Create Date: 2026-11-29 15:45:00.000000
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "e60a1b2c3d4f"
down_revision = "e59a1b2c3d4f"
branch_labels = None
depends_on = None

_T = {
    "u": sa.Uuid(),
    "s": sa.String(),
    "i": sa.Integer(),
    "d": sa.Date(),
    "dt": sa.DateTime(timezone=True),
}
_JB = postgresql.JSONB(astext_type=sa.Text())
_ENUMS = {
    k: tuple(v.split())
    for k, v in (
        x.split(":", 1)
        for x in (
            "goalstatus:draft active completed cancelled|workkind:execution co_design review_mentoring verification|"
            "workstatus:open in_progress done cancelled|relationkind:work_dependency person_collaboration|"
            "dependencykind:finish_to_start start_to_start|collaborationkind:co_create mentor_review handoff parallel|"
            "patchkind:propose adjust feedback_response cancel|patchstatus:pending committed failed withdrawn|"
            "commitmentstatus:active done cancelled|commitmenttrackingstate:no_tasks on_track tasks_done overdue handed_over status_unknown|"
            "approvalrole:goal_owner self_consent manager_of_person|approvaldecision:approved rejected|"
            "visibilitymode:open department_scoped|approvalmode:direct_consent manager_routed"
        ).split("|")
    )
}
_REL_CK = (
    "(relation_kind = 'work_dependency' AND source_work_id IS NOT NULL AND target_work_id IS NOT NULL "
    "AND source_work_id <> target_work_id AND dependency_kind IS NOT NULL "
    "AND dependency_kind IN ('finish_to_start', 'start_to_start') "
    "AND work_id IS NULL AND source_employee_id IS NULL AND target_employee_id IS NULL AND collaboration_kind IS NULL) "
    "OR (relation_kind = 'person_collaboration' AND work_id IS NOT NULL AND source_employee_id IS NOT NULL "
    "AND target_employee_id IS NOT NULL AND source_employee_id <> target_employee_id "
    "AND collaboration_kind IS NOT NULL "
    "AND collaboration_kind IN ('co_create', 'mentor_review', 'handoff', 'parallel') "
    "AND source_work_id IS NULL AND target_work_id IS NULL AND dependency_kind IS NULL)"
)
_SPECS = (
    (
        "collab_goal",
        "title:s description:s target_start:d target_end:d priority:i status:e:goalstatus owner_user_id:u origin:s context_department_id:u? revision:i",
        "context_department_id:department owner_user_id:member",
        "ck_collab_goal_dates:target_end >= target_start|ck_collab_goal_revision:revision >= 1",
        "ix_collab_goal_org_status:org_id status",
    ),
    (
        "collab_work",
        "goal_id:u parent_work_id:u? title:s deliverable:s required_capabilities:jb window_start:d window_end:d work_kind:e:workkind headcount:i? allocation_percent:i? status:e:workstatus",
        "goal_id:collab_goal parent_work_id:collab_work",
        "ck_collab_work_parent_not_self:parent_work_id IS NULL OR parent_work_id <> id|ck_collab_work_window:window_end >= window_start|ck_collab_work_headcount:headcount IS NULL OR headcount >= 1|ck_collab_work_allocation:allocation_percent IS NULL OR allocation_percent BETWEEN 1 AND 100",
        "ix_collab_work_org_goal:org_id goal_id",
    ),
    (
        "collab_relation",
        "goal_id:u relation_kind:e:relationkind source_work_id:u? target_work_id:u? dependency_kind:e:dependencykind? work_id:u? source_employee_id:u? target_employee_id:u? collaboration_kind:e:collaborationkind?",
        "goal_id:collab_goal source_employee_id:employee source_work_id:collab_work target_employee_id:employee target_work_id:collab_work work_id:collab_work",
        f"ck_collab_relation_kind_payload:{_REL_CK}",
        "ix_collab_relation_org_goal:org_id goal_id",
    ),
    (
        "collab_patch",
        "goal_id:u kind:e:patchkind status:e:patchstatus fail_reason:s? ops:jb proposed_by_user_id:u hold_expires_at:dt? committed_at:dt? base_revision:i",
        "goal_id:collab_goal proposed_by_user_id:member",
        "ck_collab_patch_base_revision:base_revision >= 1",
        "ix_collab_patch_org_goal:org_id goal_id|ix_collab_patch_org_status_hold:org_id status hold_expires_at",
    ),
    (
        "collab_commitment",
        "goal_id:u work_id:u employee_id:u role_in_work:s allocation_percent:i start_date:d end_date:d status:e:commitmentstatus source_patch_id:u? linked_task_id:u? tracking_state:e:commitmenttrackingstate tracking_changed_at:dt? closed_at:dt?",
        "employee_id:employee goal_id:collab_goal linked_task_id:task source_patch_id:collab_patch work_id:collab_work",
        "ck_collab_commitment_allocation:allocation_percent BETWEEN 1 AND 100|ck_collab_commitment_dates:end_date >= start_date",
        "ix_collab_commitment_org_emp_status_dates:org_id employee_id status start_date end_date",
    ),
    (
        "collab_patch_approval",
        "patch_id:u approver_user_id:u subject_employee_id:u? approval_role:e:approvalrole decision:e:approvaldecision reason:s? via:s",
        "approver_user_id:member patch_id:collab_patch subject_employee_id:employee",
        "",
        "ix_collab_patch_approval_org_patch:org_id patch_id",
    ),
)


def _en(name: str) -> sa.Enum:
    return sa.Enum(*_ENUMS[name], name=name, native_enum=False, create_constraint=True)


def _col(name: str, spec: str) -> sa.Column[object]:
    nullable, kind = spec.endswith("?"), spec.removesuffix("?")
    if kind == "jb":
        return sa.Column(
            name, _JB, server_default=sa.text("'[]'::jsonb"), nullable=False
        )
    typ = _en(kind[2:]) if kind.startswith("e:") else _T[kind]
    return sa.Column(name, typ, nullable=nullable)  # type: ignore[arg-type]


def _fk(col: str, ref: str) -> sa.ForeignKeyConstraint:
    tgt = (
        ["org_membership.org_id", "org_membership.user_id"]
        if ref == "member"
        else [f"{ref}.org_id", f"{ref}.id"]
    )
    if col == "context_department_id":
        return sa.ForeignKeyConstraint(
            ["org_id", col],
            tgt,
            name="fk_collab_goal_context_department",
            ondelete="SET NULL (context_department_id)",
        )
    return sa.ForeignKeyConstraint(["org_id", col], tgt)


def upgrade() -> None:
    for name, col_spec, fk_spec, ck_spec, ix_spec in _SPECS:
        cols = [tuple(t.split(":", 1)) for t in col_spec.split()]
        fks = [tuple(t.split(":", 1)) for t in fk_spec.split()]
        cks = [tuple(t.split(":", 1)) for t in ck_spec.split("|") if t]
        ixs = [tuple(t.split(":", 1)) for t in ix_spec.split("|") if t]
        op.create_table(
            name,
            _col("id", "u"),
            _col("created_at", "dt"),
            _col("org_id", "u"),
            sa.ForeignKeyConstraint(["org_id"], ["organization.id"]),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("org_id", "id"),
            *(_col(k, v) for k, v in cols),
            *(_fk(c, r) for c, r in fks),
            *(sa.CheckConstraint(e, name=n) for n, e in cks),
        )
        op.create_index(op.f(f"ix_{name}_org_id"), name, ["org_id"])
        for ix_name, ix_cols in ixs:
            op.create_index(ix_name, name, ix_cols.split())
    op.create_unique_constraint(
        "uq_collab_patch_approval_decision",
        "collab_patch_approval",
        ["org_id", "patch_id", "approval_role", "subject_employee_id"],
        postgresql_nulls_not_distinct=True,
    )
    for col, en, default in (
        ("visibility_mode", "visibilitymode", "department_scoped"),
        ("approval_mode", "approvalmode", "manager_routed"),
    ):
        op.add_column(
            "capacity_setting",
            sa.Column(col, _en(en), nullable=False, server_default=default),
        )
        op.create_check_constraint(
            f"capacity_setting_{col}", "capacity_setting", f"{col} IN {_ENUMS[en]}"
        )


def downgrade() -> None:
    tables = tuple(spec[0] for spec in reversed(_SPECS))
    conn = op.get_bind()
    conn.execute(
        sa.text(
            f"LOCK TABLE {', '.join(tables)}, capacity_setting IN ACCESS EXCLUSIVE MODE"
        )
    )
    checks = " OR ".join(f"EXISTS (SELECT 1 FROM {t})" for t in tables)
    cond = "visibility_mode <> 'department_scoped' OR approval_mode <> 'manager_routed'"
    if conn.scalar(
        sa.text(
            f"SELECT {checks} OR EXISTS (SELECT 1 FROM capacity_setting WHERE {cond})"
        )
    ):
        raise RuntimeError("存在已写入的协作微内核数据或自定义策略配置，无法降级")
    for col in ("approval_mode", "visibility_mode"):
        op.drop_constraint(f"capacity_setting_{col}", "capacity_setting", type_="check")
        op.drop_column("capacity_setting", col)
    for table in tables:
        op.drop_table(table)
