from datetime import date, datetime
from enum import StrEnum
from uuid import UUID

import sqlalchemy as sa
from pydantic import JsonValue
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field

from app.domains.base import TenantRecord, enum_type, tenant_fk


def member_fk(column: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["org_id", column], ["org_membership.org_id", "org_membership.user_id"]
    )


def _jlist() -> sa.Column[list[dict[str, JsonValue]]]:
    return sa.Column(JSONB, nullable=False, server_default=sa.text("'[]'::jsonb"))


def _jstrlist() -> sa.Column[list[str]]:
    return sa.Column(JSONB, nullable=False, server_default=sa.text("'[]'::jsonb"))


def _jdict() -> sa.Column[dict[str, JsonValue]]:
    return sa.Column(JSONB, nullable=False, server_default=sa.text("'{}'::jsonb"))


class GoalStatus(StrEnum):
    DRAFT, ACTIVE, COMPLETED, CANCELLED = "draft", "active", "completed", "cancelled"


class WorkKind(StrEnum):
    EXECUTION, CO_DESIGN = "execution", "co_design"
    REVIEW_MENTORING, VERIFICATION = "review_mentoring", "verification"


class WorkStatus(StrEnum):
    OPEN, IN_PROGRESS, DONE, CANCELLED = "open", "in_progress", "done", "cancelled"


class RelationKind(StrEnum):
    WORK_DEPENDENCY, PERSON_COLLABORATION = "work_dependency", "person_collaboration"


class DependencyKind(StrEnum):
    FINISH_TO_START, START_TO_START = "finish_to_start", "start_to_start"


class CollaborationKind(StrEnum):
    CO_CREATE, MENTOR_REVIEW = "co_create", "mentor_review"
    HANDOFF, PARALLEL = "handoff", "parallel"


class CommitmentStatus(StrEnum):
    ACTIVE, DONE, CANCELLED = "active", "done", "cancelled"


class CommitmentTrackingState(StrEnum):
    NO_TASKS, ON_TRACK, TASKS_DONE = "no_tasks", "on_track", "tasks_done"
    OVERDUE, HANDED_OVER, STATUS_UNKNOWN = "overdue", "handed_over", "status_unknown"


class PatchKind(StrEnum):
    PROPOSE, ADJUST = "propose", "adjust"
    FEEDBACK_RESPONSE, CANCEL = "feedback_response", "cancel"


class PatchStatus(StrEnum):
    PENDING, COMMITTED, FAILED, WITHDRAWN = (
        "pending",
        "committed",
        "failed",
        "withdrawn",
    )


class ApprovalRole(StrEnum):
    GOAL_OWNER, SELF_CONSENT = "goal_owner", "self_consent"
    MANAGER_OF_PERSON = "manager_of_person"


class ApprovalDecision(StrEnum):
    APPROVED, REJECTED = "approved", "rejected"


class PlanGoalKind(StrEnum):
    NORTH_STAR, OBJECTIVE, KEY_RESULT = "north_star", "objective", "key_result"


class PlanDocKind(StrEnum):
    PLAN, ADR, DECISION, NOTE = "plan", "adr", "decision", "note"


class DispatchSuggestionKind(StrEnum):
    WAKE_DOWNSTREAM = "wake_downstream"
    CRITICAL_PATH_BLOCKER = "critical_path_blocker"
    LOAD_REBALANCE = "load_rebalance"


class DispatchSuggestionStatus(StrEnum):
    PENDING, ADOPTED, AUTO_EXECUTED, IGNORED = (
        "pending",
        "adopted",
        "auto_executed",
        "ignored",
    )


_tfk, _mfk, _ix, _uq = tenant_fk, member_fk, sa.Index, sa.UniqueConstraint


def _ck(expr: str, name: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(expr, name=name)


_REL_CK = (
    "(relation_kind = 'work_dependency' AND source_work_id IS NOT NULL "
    "AND target_work_id IS NOT NULL AND source_work_id <> target_work_id "
    "AND dependency_kind IS NOT NULL "
    "AND dependency_kind IN ('finish_to_start', 'start_to_start') "
    "AND work_id IS NULL AND source_employee_id IS NULL "
    "AND target_employee_id IS NULL AND collaboration_kind IS NULL) OR "
    "(relation_kind = 'person_collaboration' AND work_id IS NOT NULL "
    "AND source_employee_id IS NOT NULL AND target_employee_id IS NOT NULL "
    "AND source_employee_id <> target_employee_id "
    "AND collaboration_kind IS NOT NULL "
    "AND collaboration_kind IN ('co_create', 'mentor_review', 'handoff', 'parallel') "
    "AND source_work_id IS NULL AND target_work_id IS NULL AND dependency_kind IS NULL)"
)
_CMT_IX = ("org_id", "employee_id", "status", "start_date", "end_date")
_UNSET = object()


def _ef[E: StrEnum](enum_cls: type[E], default: object = _UNSET) -> E:
    if default is _UNSET:
        return Field(sa_type=enum_type(enum_cls))  # type: ignore[no-any-return]
    return Field(default=default, sa_type=enum_type(enum_cls))  # type: ignore[no-any-return]


def _dtf() -> datetime | None:
    return Field(default=None, sa_type=sa.DateTime(timezone=True))  # type: ignore[no-any-return]


class CollabGoal(TenantRecord, table=True):
    __tablename__ = "collab_goal"
    __table_args__ = (
        _uq("org_id", "id"),
        _mfk("owner_user_id"),
        sa.ForeignKeyConstraint(
            ["org_id", "context_department_id"],
            ["department.org_id", "department.id"],
            name="fk_collab_goal_context_department",
            ondelete="SET NULL (context_department_id)",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "plan_goal_id"],
            ["collab_plan_goal.org_id", "collab_plan_goal.id"],
            name="fk_collab_goal_plan_goal",
            ondelete="SET NULL (plan_goal_id)",
        ),
        _ck("target_end >= target_start", "ck_collab_goal_dates"),
        _ck("revision >= 1", "ck_collab_goal_revision"),
        _ck(
            "rejection_mode IN ('vacate_one', 'all_or_nothing')",
            "ck_collab_goal_rejection_mode",
        ),
        _ix("ix_collab_goal_org_status", "org_id", "status"),
        _ix("ix_collab_goal_org_plan_goal", "org_id", "plan_goal_id"),
    )
    title: str
    description: str = ""
    target_start: date
    target_end: date
    priority: int = 0
    status: GoalStatus = _ef(GoalStatus, GoalStatus.DRAFT)
    owner_user_id: UUID
    origin: str = "web"
    context_department_id: UUID | None = None
    revision: int = 1
    plan_goal_id: UUID | None = None
    auto_execute_enabled: bool = False
    rejection_mode: str = "vacate_one"
    draft_source_scope: dict[str, JsonValue] | None = Field(
        default=None, sa_column=sa.Column(JSONB(none_as_null=True), nullable=True)
    )


class CollabPlanGoal(TenantRecord, table=True):
    __tablename__ = "collab_plan_goal"
    __table_args__ = (
        _uq("org_id", "id"),
        _tfk("parent_id", "collab_plan_goal"),
        _mfk("owner_user_id"),
        _ck(
            "parent_id IS NULL OR parent_id <> id",
            "ck_collab_plan_goal_parent_not_self",
        ),
        _ix("ix_collab_plan_goal_org_quarter", "org_id", "quarter"),
        _ix("ix_collab_plan_goal_org_parent", "org_id", "parent_id"),
    )
    kind: PlanGoalKind = _ef(PlanGoalKind)
    parent_id: UUID | None = None
    quarter: str | None = None
    title: str
    description: str = ""
    achieved: bool = False
    sort_order: int = 0
    owner_user_id: UUID


class CollabPlanDoc(TenantRecord, table=True):
    __tablename__ = "collab_plan_doc"
    __table_args__ = (
        _uq("org_id", "id"),
        _tfk("plan_goal_id", "collab_plan_goal"),
        _mfk("author_user_id"),
        sa.ForeignKeyConstraint(
            ["org_id", "source_project_id"],
            ["collab_goal.org_id", "collab_goal.id"],
            name="fk_collab_plan_doc_source_project",
            ondelete="SET NULL (source_project_id)",
        ),
        _ix("ix_collab_plan_doc_org_plan_goal", "org_id", "plan_goal_id"),
        _ix("ix_collab_plan_doc_org_source_project", "org_id", "source_project_id"),
    )
    plan_goal_id: UUID
    title: str
    doc_kind: PlanDocKind = _ef(PlanDocKind, PlanDocKind.NOTE)
    content: str = Field(default="", sa_type=sa.Text())
    author_user_id: UUID
    source_project_id: UUID | None = None


class CollabWork(TenantRecord, table=True):
    __tablename__ = "collab_work"
    __table_args__ = (
        _uq("org_id", "id"),
        _tfk("goal_id", "collab_goal"),
        _tfk("parent_work_id", "collab_work"),
        _ck(
            "parent_work_id IS NULL OR parent_work_id <> id",
            "ck_collab_work_parent_not_self",
        ),
        _ck("window_end >= window_start", "ck_collab_work_window"),
        _ck("headcount IS NULL OR headcount >= 1", "ck_collab_work_headcount"),
        _ck(
            "allocation_percent IS NULL OR allocation_percent BETWEEN 1 AND 100",
            "ck_collab_work_allocation",
        ),
        _ix("ix_collab_work_org_goal", "org_id", "goal_id"),
    )
    goal_id: UUID
    parent_work_id: UUID | None = None
    title: str
    deliverable: str = ""
    required_capabilities: list[dict[str, JsonValue]] = Field(
        default_factory=list, sa_column=_jlist()
    )
    window_start: date
    window_end: date
    work_kind: WorkKind = _ef(WorkKind, WorkKind.EXECUTION)
    headcount: int | None = None
    allocation_percent: int | None = None
    status: WorkStatus = _ef(WorkStatus, WorkStatus.OPEN)
    is_stage: bool = False
    stage_goal: str = ""
    sort_order: int = 0
    draft_spec: dict[str, JsonValue] | None = Field(
        default=None, sa_column=sa.Column(JSONB(none_as_null=True), nullable=True)
    )


class CollabRelation(TenantRecord, table=True):
    __tablename__ = "collab_relation"
    __table_args__ = (
        _uq("org_id", "id"),
        _tfk("goal_id", "collab_goal"),
        _tfk("source_work_id", "collab_work"),
        _tfk("target_work_id", "collab_work"),
        _tfk("work_id", "collab_work"),
        _tfk("source_employee_id", "employee"),
        _tfk("target_employee_id", "employee"),
        _ck(_REL_CK, "ck_collab_relation_kind_payload"),
        _ix("ix_collab_relation_org_goal", "org_id", "goal_id"),
    )
    goal_id: UUID
    relation_kind: RelationKind = _ef(RelationKind)
    source_work_id: UUID | None = None
    target_work_id: UUID | None = None
    dependency_kind: DependencyKind | None = _ef(DependencyKind, None)
    work_id: UUID | None = None
    source_employee_id: UUID | None = None
    target_employee_id: UUID | None = None
    collaboration_kind: CollaborationKind | None = _ef(CollaborationKind, None)


class CollabPatch(TenantRecord, table=True):
    __tablename__ = "collab_patch"
    __table_args__ = (
        _uq("org_id", "id"),
        _tfk("goal_id", "collab_goal"),
        _mfk("proposed_by_user_id"),
        _ck("base_revision >= 1", "ck_collab_patch_base_revision"),
        _ck(
            "goal_id IS NOT NULL OR new_goal_payload IS NOT NULL",
            "ck_collab_patch_goal_or_new_goal",
        ),
        _ck(
            "status <> 'committed' OR goal_id IS NOT NULL",
            "ck_collab_patch_committed_goal",
        ),
        _ix("ix_collab_patch_org_status_hold", "org_id", "status", "hold_expires_at"),
        _ix("ix_collab_patch_org_goal", "org_id", "goal_id"),
        _ix("ix_collab_patch_org_group", "org_id", "patch_group_id"),
    )
    goal_id: UUID | None = None
    new_goal_payload: dict[str, JsonValue] | None = Field(
        default=None, sa_column=sa.Column(JSONB(none_as_null=True), nullable=True)
    )
    patch_group_id: UUID | None = None
    kind: PatchKind = _ef(PatchKind)
    status: PatchStatus = _ef(PatchStatus, PatchStatus.PENDING)
    fail_reason: str | None = None
    ops: list[dict[str, JsonValue]] = Field(default_factory=list, sa_column=_jlist())
    proposed_by_user_id: UUID
    hold_expires_at: datetime | None = _dtf()
    committed_at: datetime | None = _dtf()
    base_revision: int = 1


class CollabCommitment(TenantRecord, table=True):
    __tablename__ = "collab_commitment"
    __table_args__ = (
        _uq("org_id", "id"),
        _tfk("goal_id", "collab_goal"),
        _tfk("work_id", "collab_work"),
        _tfk("employee_id", "employee"),
        _tfk("source_patch_id", "collab_patch"),
        _tfk("linked_task_id", "task"),
        _ck("allocation_percent BETWEEN 1 AND 100", "ck_collab_commitment_allocation"),
        _ck("end_date >= start_date", "ck_collab_commitment_dates"),
        _ix("ix_collab_commitment_org_emp_status_dates", *_CMT_IX),
    )
    goal_id: UUID
    work_id: UUID
    employee_id: UUID
    role_in_work: str = "execution"
    allocation_percent: int
    start_date: date
    end_date: date
    status: CommitmentStatus = _ef(CommitmentStatus, CommitmentStatus.ACTIVE)
    source_patch_id: UUID | None = None
    linked_task_id: UUID | None = None
    tracking_state: CommitmentTrackingState = _ef(
        CommitmentTrackingState, CommitmentTrackingState.NO_TASKS
    )
    tracking_changed_at: datetime | None = _dtf()
    closed_at: datetime | None = _dtf()


class CollabPatchApproval(TenantRecord, table=True):
    __tablename__ = "collab_patch_approval"
    __table_args__ = (
        _uq("org_id", "id"),
        _tfk("patch_id", "collab_patch"),
        _mfk("approver_user_id"),
        _tfk("subject_employee_id", "employee"),
        _uq(
            "org_id",
            "patch_id",
            "approval_role",
            "subject_employee_id",
            name="uq_collab_patch_approval_decision",
            postgresql_nulls_not_distinct=True,
        ),
        _ix("ix_collab_patch_approval_org_patch", "org_id", "patch_id"),
    )
    patch_id: UUID
    approver_user_id: UUID
    subject_employee_id: UUID | None = None
    approval_role: ApprovalRole = _ef(ApprovalRole)
    decision: ApprovalDecision = _ef(ApprovalDecision)
    reason: str | None = None
    via: str = "web"


class CollabDispatchSuggestion(TenantRecord, table=True):
    """Persist dispatch suggestions; clearing work_id via SET NULL expires removed work targets."""

    __tablename__ = "collab_dispatch_suggestion"
    __table_args__ = (
        _uq("org_id", "id"),
        _tfk("project_id", "collab_goal"),
        sa.ForeignKeyConstraint(
            ["org_id", "work_id"],
            ["collab_work.org_id", "collab_work.id"],
            name="fk_collab_dispatch_suggestion_work",
            ondelete="SET NULL (work_id)",
        ),
        _uq(
            "org_id",
            "project_id",
            "fingerprint",
            name="uq_collab_dispatch_suggestion_fingerprint",
        ),
        _ix(
            "ix_collab_dispatch_suggestion_org_proj_status",
            "org_id",
            "project_id",
            "status",
        ),
    )
    project_id: UUID
    work_id: UUID | None = None
    suggestion_kind: DispatchSuggestionKind = _ef(DispatchSuggestionKind)
    fingerprint: str
    status: DispatchSuggestionStatus = _ef(
        DispatchSuggestionStatus, DispatchSuggestionStatus.PENDING
    )
    is_critical: bool = False
    action_summary: str
    reason: str = ""
    expected_benefit: str = ""
    affected_project_ids: list[str] = Field(default_factory=list, sa_column=_jstrlist())
    affected_employee_ids: list[str] = Field(
        default_factory=list, sa_column=_jstrlist()
    )
    before_snapshot: dict[str, JsonValue] = Field(
        default_factory=dict, sa_column=_jdict()
    )
    after_snapshot: dict[str, JsonValue] = Field(
        default_factory=dict, sa_column=_jdict()
    )
    action_payload: dict[str, JsonValue] = Field(
        default_factory=dict, sa_column=_jdict()
    )
    audit_event_id: UUID | None = None
    resolved_by_user_id: UUID | None = None
    resolved_at: datetime | None = _dtf()
