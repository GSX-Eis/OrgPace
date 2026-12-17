"""Read-only Goal/Work queries and manual Goal creation with VisibilityPolicy redaction."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import asdict, fields, is_dataclass, replace
from datetime import date, datetime, timedelta
from hashlib import sha256
from typing import Any, Literal, cast
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import pydantic
import sqlalchemy as sa
from fastapi import HTTPException
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
    model_validator,
)
from sqlmodel import Session, col, select

from app.authz.policies import can_view_employee, manages_department
from app.authz.principal import Principal
from app.domains import scheduling_core as sc
from app.domains.audit.models import ActorKind
from app.domains.audit.service import record_audit
from app.domains.base import utc_now
from app.domains.capability.models import (
    CapabilityDefinition,
    CapabilitySchemaVersion,
    SchemaStatus,
)
from app.domains.capacity.calendar import LoadState, compute_load_state
from app.domains.capacity.models import CapacitySetting
from app.domains.capacity.settings import require_enabled
from app.domains.collab import commit_gate, feedback, graph_store, outputs, patch_codec
from app.domains.collab import models as cm
from app.domains.collab import policy as cp
from app.domains.inbox.models import InboxItem, InboxKind, InboxTargetType
from app.domains.inbox.schemas import (
    InboxCollabInvitationDetail,
    InboxCollabInvitationItem,
)
from app.domains.inbox.service import (
    add_item,
    register_collab_invitation_provider,
    register_collab_roles_provider,
)
from app.domains.org import models as om
from app.domains.review import routing
from app.i18n import bilingual, tr
from app.models import User

_RED = outputs.REDACTED_PERSON_ID
_TERM_REPLACEMENTS = {
    "worldgraph": "协作排期",
    "graphpatch": "协作方案",
    "relationedge": "协作关联",
    "commitmentedge": "协作安排",
}
_INTERNAL_TERM_RE = re.compile(
    r"(?<![A-Za-z0-9_])(WorldGraph|GraphPatch|RelationEdge|CommitmentEdge)(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
_PUB_TXT_K = frozenset(
    {
        "title",
        "deliverable",
        "description",
        "work_title",
        "source_work_title",
        "target_work_title",
        "source_work_titles",
        "note",
    }
)


def sanitize_collab_display(text: str) -> str:
    """Strip internal graph-theory terms from user-facing display copy."""
    return _INTERNAL_TERM_RE.sub(
        lambda m: tr(_TERM_REPLACEMENTS[m.group(1).lower()]),
        text,
    ).strip()


def sanitize_public_value(v: JsonValue, *, key: str | None = None) -> JsonValue:
    """Sanitize display text fields recursively without altering IDs or ops."""
    if isinstance(v, str):
        return sanitize_collab_display(v) if key in _PUB_TXT_K else v
    if isinstance(v, list):
        return [sanitize_public_value(x, key=key) for x in v]
    if isinstance(v, Mapping):
        return {str(k): sanitize_public_value(val, key=str(k)) for k, val in v.items()}
    return v


def sanitize_public_ops(
    ops: Sequence[Mapping[str, JsonValue]],
) -> tuple[dict[str, JsonValue], ...]:
    """Return copies of public ops with user-visible display strings sanitized."""
    return tuple(
        {str(k): sanitize_public_value(val, key=str(k)) for k, val in op.items()}
        for op in ops
    )


def sanitize_new_goal(
    ng: commit_gate.NewGoalDraftInput,
) -> commit_gate.NewGoalDraftInput:
    """Return a copy of NewGoalDraftInput with user-visible text sanitized."""
    return ng.model_copy(
        update={
            "title": sanitize_collab_display(ng.title),
            "description": sanitize_collab_display(ng.description),
        }
    )


class _Out(BaseModel):
    model_config = ConfigDict(frozen=True, from_attributes=True)


class GoalCreateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    target_start: date
    target_end: date
    priority: int = Field(default=0, strict=True, ge=-1000, le=1000)
    context_department_id: UUID | None = None
    origin: str = Field(default="web", min_length=1, max_length=50)
    rejection_mode: Literal["vacate_one", "all_or_nothing"] = "vacate_one"


class _NodeUpsertBase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID | None = None
    title: str = Field(min_length=1, max_length=200)
    window_start: date
    window_end: date
    sort_order: int = Field(default=0, strict=True, ge=0)


class StageUpsertInput(_NodeUpsertBase):
    stage_goal: str = ""


class WorkUpsertInput(_NodeUpsertBase):
    parent_work_id: UUID | None = None
    deliverable: str = ""
    work_kind: cm.WorkKind = cm.WorkKind.EXECUTION
    headcount: int | None = Field(default=None, strict=True, ge=1)
    allocation_percent: int | None = Field(default=None, strict=True, ge=1, le=100)
    required_capabilities: list[dict[str, JsonValue]] | None = None
    draft_spec: dict[str, JsonValue] | None = None
    draft_spec_patch: dict[str, JsonValue] | None = None

    @pydantic.field_validator("draft_spec", "draft_spec_patch")
    @classmethod
    def _validate_draft_spec(
        cls, v: dict[str, JsonValue] | None
    ) -> dict[str, JsonValue] | None:
        if v is None:
            return None

        def _req_uuid(raw: Any, label: str) -> None:
            if not isinstance(raw, str):
                raise ValueError(f"{label} must be a UUID string")
            UUID(raw)

        for key in ("candidate_id", "mentor_employee_id"):
            if (raw := v.get(key)) is not None:
                _req_uuid(raw, key)
        for arr_key, fk_keys in (
            ("assignments", ("employee_id",)),
            ("relations", ("source_id", "target_id")),
        ):
            if (arr := v.get(arr_key)) is not None:
                if not isinstance(arr, list):
                    raise ValueError(f"{arr_key} must be a list")
                for row in arr:
                    if not isinstance(row, dict):
                        raise ValueError(f"{arr_key} items must be objects")
                    for fk in fk_keys:
                        if (raw := row.get(fk)) is not None:
                            _req_uuid(raw, f"{arr_key}.{fk}")
        return v


class RelationUpsertInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    relation_kind: cm.RelationKind
    source_work_id: UUID | None = None
    target_work_id: UUID | None = None
    dependency_kind: cm.DependencyKind | None = None
    work_id: UUID | None = None
    source_employee_id: UUID | None = None
    target_employee_id: UUID | None = None
    collaboration_kind: cm.CollaborationKind | None = None


class GoalPatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    target_start: date | None = None
    target_end: date | None = None
    rejection_mode: Literal["vacate_one", "all_or_nothing"] | None = None
    expected_revision: int | None = Field(default=None, strict=True, ge=1)
    extend_project_dates: bool = False
    upsert_stages: list[StageUpsertInput] = []
    delete_stage_ids: list[UUID] = []
    upsert_works: list[WorkUpsertInput] = []
    delete_work_ids: list[UUID] = []
    upsert_relations: list[RelationUpsertInput] = []


class PatchPreviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal_id: UUID | None = None
    new_goal: commit_gate.NewGoalDraftInput | None = None
    ops: list[JsonValue]
    note: str = Field(default="", max_length=1000)
    allow_elastic: StrictBool = False
    exclude_patch_id: UUID | None = None

    @pydantic.model_validator(mode="after")
    def _check_goal_target(self) -> PatchPreviewInput:
        if (self.goal_id is None) == (self.new_goal is None):
            raise ValueError(tr("必须且只能提供已有计划或新建计划草稿"))
        return self


class PatchGroupMemberInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal_id: UUID | None = None
    new_goal: commit_gate.NewGoalDraftInput | None = None
    ops: list[JsonValue]
    note: str = Field(default="", max_length=1000)
    kind: cm.PatchKind = cm.PatchKind.PROPOSE

    @pydantic.model_validator(mode="after")
    def _check_goal_target(self) -> PatchGroupMemberInput:
        if (self.goal_id is None) == (self.new_goal is None):
            raise ValueError(tr("必须且只能提供已有计划或新建计划草稿"))
        return self


class PatchGroupInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    members: list[PatchGroupMemberInput] = Field(min_length=2, max_length=10)
    allow_elastic: StrictBool = False
    # Preview-only: re-simulate an already persisted PENDING group (may share a goal).
    source_patch_group_id: UUID | None = None


class PatchGroupPreviewInput(PatchGroupInput):
    """Preview request: a verified persisted group may exceed the ordinary member cap."""

    members: list[PatchGroupMemberInput] = Field(min_length=2)

    @model_validator(mode="after")
    def _cap_without_source(self) -> PatchGroupPreviewInput:
        if self.source_patch_group_id is None and len(self.members) > 10:
            raise ValueError(tr("一起调整最多包含 10 个项目计划"))
        return self


class PlanStuckAlertOut(_Out):
    work_id: UUID
    work_title: str
    stage_id: UUID | None = None
    stage_title: str | None = None
    delay_days: int = 0
    next_stage_id: UUID | None = None
    next_stage_title: str | None = None
    projected_next_stage_start: date | None = None
    message: str


class GoalWorkOut(_Out):
    id: UUID
    parent_work_id: UUID | None = None
    title: str
    deliverable: str = ""
    required_capabilities: list[dict[str, JsonValue]] = Field(default_factory=list)
    window_start: date
    window_end: date
    work_kind: cm.WorkKind
    headcount: int | None = None
    allocation_percent: int | None = None
    status: cm.WorkStatus
    is_stage: bool = False
    stage_goal: str = ""
    sort_order: int = 0
    draft_spec: dict[str, JsonValue] | None = None
    has_execution_commitment: bool = False
    display_status: (
        Literal[
            "completed",
            "in_progress",
            "stuck",
            "accepted",
            "waiting_confirm",
            "missing_person",
        ]
        | None
    ) = None
    delay_days: int = 0
    stuck_reason: str | None = None
    pending_assignees: tuple[str, ...] = ()


class GoalStageOut(_Out):
    id: UUID | None = None
    title: str
    stage_goal: str = ""
    window_start: date
    window_end: date
    sort_order: int = 0
    is_implicit: bool = False
    work_ids: tuple[UUID, ...] = ()
    status: Literal["completed", "in_progress", "not_started"] = "not_started"
    progress_percent: int = 0


class GoalRelationOut(_Out):
    id: UUID | None = None
    relation_kind: cm.RelationKind
    source_work_id: UUID | None = None
    target_work_id: UUID | None = None
    dependency_kind: cm.DependencyKind | None = None
    work_id: UUID | None = None
    source_employee_id: UUID | None = None
    source_employee_name: str | None = None
    target_employee_id: UUID | None = None
    target_employee_name: str | None = None
    collaboration_kind: cm.CollaborationKind | None = None
    person_redacted: bool = False


class GoalCommitmentOut(_Out):
    id: UUID | None = None
    work_id: UUID
    employee_id: UUID | None = None
    employee_name: str | None = None
    role_in_work: str | None = None
    allocation_percent: int | None = None
    start_date: date | None = None
    end_date: date | None = None
    status: cm.CommitmentStatus | None = None
    tracking_state: cm.CommitmentTrackingState | None = None
    linked_task_id: UUID | None = None
    person_redacted: bool = False
    can_complete: bool = False
    can_submit_feedback: bool = False
    has_feedback: bool = False


class GoalSummary(_Out):
    id: UUID
    title: str
    description: str
    target_start: date
    target_end: date
    priority: int
    status: cm.GoalStatus
    owner_user_id: UUID | None = None
    owner_name: str | None = None
    is_owner: bool = False
    origin: str
    context_department_id: UUID | None = None
    revision: int
    created_at: datetime
    plan_goal_id: UUID | None = None
    plan_goal_title: str | None = None
    auto_execute_enabled: bool = False
    can_manage: bool = False
    rejection_mode: str = "vacate_one"
    stage_count: int = 0
    current_stage_index: int | None = None
    current_stage_title: str | None = None
    progress_percent: int = 0
    blocked_count: int = 0
    expected_end_date: date | None = None
    delay_days: int = 0
    pending_approval_count: int = 0
    pending_approver_count: int = 0
    is_bot_draft: bool = False
    draft_card_id: UUID | None = None
    draft_is_group: bool = False
    bot_session_id: UUID | None = None


class CollaboratorCandidateOut(_Out):
    id: UUID
    display_name: str
    department_id: UUID | None = None
    department_name: str | None = None
    user_id: UUID | None = None


class GoalDetail(GoalSummary):
    visibility_mode: cp.VisibilityMode
    has_redacted_cross_department: bool = False
    stages: tuple[GoalStageOut, ...] = ()
    works: tuple[GoalWorkOut, ...] = ()
    relations: tuple[GoalRelationOut, ...] = ()
    commitments: tuple[GoalCommitmentOut, ...] = ()
    stuck_alerts: tuple[PlanStuckAlertOut, ...] = ()


class PatchApprovalOut(_Out):
    id: UUID | None = None
    approval_role: cm.ApprovalRole
    subject_employee_id: UUID | None = None
    subject_employee_name: str | None = None
    approver_user_id: UUID | None = None
    decision: str
    reason: str | None = None
    is_redacted: bool = False
    via: str | None = None
    created_at: datetime | None = None


class PatchGroupMemberSummary(_Out):
    patch_id: UUID
    goal_id: UUID | None = None
    goal_title: str = ""
    status: cm.PatchStatus
    fail_reason: str | None = None


class PatchRequiredApprovalOut(_Out):
    approval_role: cm.ApprovalRole
    subject_employee_id: UUID | None = None
    subject_employee_name: str | None = None
    decision: Literal["pending", "approved", "rejected", "not_reached"]
    reason: str | None = None
    is_redacted: bool = False


class PatchLoadImpactOut(_Out):
    employee_id: UUID | None = None
    employee_name: str | None = None
    week_start: date
    before_percent: int | None = None
    after_percent: int | None = None
    regular_cap: int = 70
    elastic_cap: int = 100
    load_state: LoadState = "unconfirmed"
    exceeds_effective_cap: bool = False
    exceeds_hard_cap: bool = False
    is_redacted: bool = False
    # Known load of a week without a confirmed total (what the write gate adds to
    # the self-reported load); `None` when the week's total load is known.
    self_report_base_percent: int | None = None


class DisplacedProjectOut(_Out):
    goal_id: UUID
    project_name: str
    is_critical_path: bool = False
    delay_workdays: int = 0
    goal_owner_name: str | None = None
    goal_owner_approval_missing: bool = False
    affected_employee_names: tuple[str, ...] = ()


class SafeAlternativeOut(_Out):
    kind: Literal["visible_employee", "redacted_department_borrow"]
    employee_id: UUID | None = None
    employee_name: str | None = None
    department_id: UUID | None = None
    department_name: str | None = None
    available_percent: int | None = None
    available_borrow_count: int | None = None
    delay_workdays: int = 0
    manager_approval_required: bool = False
    summary: str = ""


class PatchOut(_Out):
    id: UUID
    goal_id: UUID | None = None
    goal_title: str = ""
    new_goal: commit_gate.NewGoalDraftInput | None = None
    patch_group_id: UUID | None = None
    group_members: tuple[PatchGroupMemberSummary, ...] = ()
    kind: cm.PatchKind
    status: cm.PatchStatus
    fail_reason: str | None = None
    ops: tuple[dict[str, JsonValue], ...] = ()
    stage_titles: dict[str, str] = Field(default_factory=dict)
    allow_elastic: bool = False
    proposed_by_user_id: UUID | None = None
    proposed_by_name: str | None = None
    hold_expires_at: datetime | None = None
    committed_at: datetime | None = None
    base_revision: int
    created_at: datetime
    approvals: tuple[PatchApprovalOut, ...] = ()
    my_pending_roles: tuple[cm.ApprovalRole, ...] = ()
    acting_for_name: str | None = None
    visibility_mode: cp.VisibilityMode = cp.VisibilityMode.DEPARTMENT_SCOPED
    has_redacted_cross_department: bool = False
    displaced_projects: tuple[DisplacedProjectOut, ...] = ()
    safe_alternatives: tuple[SafeAlternativeOut, ...] = ()
    required_approvals: tuple[PatchRequiredApprovalOut, ...] = ()
    load_impact: tuple[PatchLoadImpactOut, ...] = ()
    # False when the projection of a pending patch failed, so empty impact lists
    # mean "unknown", not "no impact".
    impact_available: bool = True


class PatchPreviewOut(_Out):
    goal_id: UUID
    new_goal: commit_gate.NewGoalDraftInput | None = None
    verdict: str
    is_feasible: bool
    hard_findings: tuple[commit_gate.PreviewFinding, ...] = ()
    soft_risks: tuple[commit_gate.PreviewFinding, ...] = ()
    feasibility: outputs.FeasibilityOutput
    expected_approvals: tuple[commit_gate.PreviewApproval, ...] = ()
    can_direct_commit: bool
    graph_fingerprint: str
    committable: bool = True
    non_committable_codes: tuple[str, ...] = ()
    diff_impact: outputs.ImpactDiffOut | None = None
    has_redacted_cross_department: bool = False
    displaced_projects: tuple[DisplacedProjectOut, ...] = ()
    safe_alternatives: tuple[SafeAlternativeOut, ...] = ()
    load_impact: tuple[PatchLoadImpactOut, ...] = ()


class PatchGroupMemberPreviewOut(_Out):
    goal_id: UUID
    new_goal: commit_gate.NewGoalDraftInput | None = None
    expected_approvals: tuple[commit_gate.PreviewApproval, ...] = ()
    can_direct_commit: bool


class PatchGroupPreviewOut(_Out):
    verdict: str
    is_feasible: bool
    hard_findings: tuple[commit_gate.PreviewFinding, ...] = ()
    soft_risks: tuple[commit_gate.PreviewFinding, ...] = ()
    feasibility: outputs.FeasibilityOutput
    can_direct_commit: bool
    graph_fingerprint: str
    committable: bool = True
    non_committable_codes: tuple[str, ...] = ()
    diff_impact: outputs.ImpactDiffOut | None = None
    has_redacted_cross_department: bool = False
    members: tuple[PatchGroupMemberPreviewOut, ...] = ()
    displaced_projects: tuple[DisplacedProjectOut, ...] = ()
    safe_alternatives: tuple[SafeAlternativeOut, ...] = ()
    load_impact: tuple[PatchLoadImpactOut, ...] = ()


class PatchGroupOut(_Out):
    patch_group_id: UUID
    status: cm.PatchStatus
    patches: tuple[PatchOut, ...]


class DraftCardMemberOut(_Out):
    goal_id: UUID | None = None
    goal_title: str
    new_goal: commit_gate.NewGoalDraftInput | None = None
    ops: tuple[dict[str, JsonValue], ...] = ()
    note: str = ""


class DraftCardOut(_Out):
    card_id: UUID
    goal_id: UUID | None = None
    goal_title: str
    new_goal: commit_gate.NewGoalDraftInput | None = None
    title: str
    ops: tuple[dict[str, JsonValue], ...] = ()
    note: str = ""
    allow_elastic: bool = False
    summary_lines: tuple[str, ...] = ()
    submittable: bool = True
    is_group: bool = False
    members: tuple[DraftCardMemberOut, ...] = ()


class MentorRecommendationOut(_Out):
    mentor_employee_id: UUID
    mentor_name: str
    mentor_days_per_week: float = 0.5
    mentor_checked: bool = True
    cross_department: bool = False


class WorkCandidateOut(_Out):
    employee_id: UUID
    display_name: str
    department_id: UUID | None = None
    department_name: str | None = None
    cross_department: bool = False
    requires_manager_approval: bool = False
    approver_manager_name: str | None = None
    capability_status: Literal["confirmed", "tentative", "unverified", "none"]
    capability_level: str | None = None
    evidence_count: int = 0
    no_recent_record: bool = False
    needs_mentoring: bool = False
    default_mentor: MentorRecommendationOut | None = None
    availability_unknown: bool = False
    baseline_load_percent: int | None = None
    projected_load_percent: int | None = None
    regular_cap_percent: int | None = None
    elastic_cap_percent: int | None = None
    free_days_per_week: float | None = None
    needs_sprint_quota: bool = False
    blocked_over_100: bool = False
    overload_reason: str | None = None
    reason_summary: str = ""
    recommended: bool = False


class WorkCandidatesOut(_Out):
    work_id: UUID
    work_title: str
    stage_title: str | None = None
    window_start: date
    window_end: date
    allocation_percent: int
    required_capability_names: tuple[str, ...] = ()
    recommended: tuple[WorkCandidateOut, ...] = ()
    candidates: tuple[WorkCandidateOut, ...] = ()


class AvailablePersonOut(_Out):
    employee_id: UUID
    display_name: str
    department_id: UUID | None = None
    department_name: str | None = None
    cross_department: bool = False
    requires_manager_approval: bool = False
    approver_manager_name: str | None = None
    free_percent: int
    free_days_per_week: float
    baseline_load_percent: int | None = None
    regular_cap_percent: int | None = None


class WorkDraftAssessmentOut(_Out):
    work_id: UUID
    candidate_id: UUID | None = None
    candidate_name: str | None = None
    availability_unknown: bool = False
    participant_availability_unknown: bool = False
    baseline_load_percent: int | None = None
    projected_load_percent: int | None = None
    participant_peak_load_percent: int | None = None
    needs_sprint_quota: bool = False
    blocked_over_100: bool = False
    overload_reason: str | None = None
    cross_department: bool = False
    approver_manager_name: str | None = None
    needs_mentoring: bool = False
    default_mentor: MentorRecommendationOut | None = None


class AvailablePeopleOut(_Out):
    goal_id: UUID
    window_start: date
    window_end: date
    people: tuple[AvailablePersonOut, ...] = ()
    work_assessments: dict[UUID, WorkDraftAssessmentOut] = Field(default_factory=dict)


def _setup(p: Principal, db: Session, oid: UUID | None) -> cp.VisibilityMode:
    if oid is not None and oid != p.org_id:
        raise cp.CollabForbidden("跨租户访问被拒绝")
    require_enabled(p, db)
    q = select(CapacitySetting).where(CapacitySetting.org_id == p.org_id)
    row = db.exec(q).one_or_none()
    if row is None:
        return cp.VisibilityMode.DEPARTMENT_SCOPED
    return cp.VisibilityMode(row.visibility_mode)


def _people(
    db: Session,
    oid: UUID,
    *,
    employee_ids: Collection[UUID] | None = None,
    user_ids: Collection[UUID] | None = None,
) -> tuple[dict[UUID, om.Employee], dict[UUID, om.Employee | None]]:
    E, OM = om.Employee, om.OrgMembership
    if employee_ids is None and user_ids is None:
        emps = {e.id: e for e in db.exec(select(E).where(E.org_id == oid)).all()}
        rows = db.exec(select(OM.user_id, OM.employee_id).where(OM.org_id == oid)).all()
        return emps, {u: emps.get(e) if e else None for u, e in rows}
    u_set, e_set = set(user_ids or ()), set(employee_ids or ())
    om_rows = (
        list(
            db.exec(
                select(OM.user_id, OM.employee_id).where(
                    OM.org_id == oid, col(OM.user_id).in_(sorted(u_set))
                )
            ).all()
        )
        if u_set
        else []
    )
    e_set.update(e for _, e in om_rows if e is not None)
    emps = (
        {
            e.id: e
            for e in db.exec(
                select(E).where(E.org_id == oid, col(E.id).in_(sorted(e_set)))
            ).all()
        }
        if e_set
        else {}
    )
    return emps, {u: emps.get(e) if e else None for u, e in om_rows}


def _can(p: Principal, m: cp.VisibilityMode, emp: om.Employee | None, gp: bool) -> bool:
    return emp is not None and cp.VisibilityPolicy.can_view_person_detail(
        p,
        mode=m,
        employee_org_id=emp.org_id,
        employee_id=emp.id,
        employee_department_id=emp.department_id,
        is_authorized_global_planner=gp,
    )


def _vis_u(
    p: Principal,
    m: cp.VisibilityMode,
    uid: UUID,
    u_map: Mapping[UUID, om.Employee | None],
    gp: bool,
) -> tuple[UUID | None, str | None, bool]:
    emp = u_map.get(uid)
    priv = m == cp.VisibilityMode.OPEN or p.is_org_admin or gp
    if p.user_id == uid or (uid in u_map and (priv or _can(p, m, emp, gp))):
        return uid, emp.display_name if emp else None, False
    return None, None, True


def _plan_meta(
    db: Session, oid: UUID, goals: Sequence[cm.CollabGoal]
) -> dict[UUID, str]:
    pids = {g.plan_goal_id for g in goals if g.plan_goal_id is not None}
    if not pids:
        return {}
    PG = cm.CollabPlanGoal
    q = select(PG.id, PG.title).where(PG.org_id == oid, col(PG.id).in_(list(pids)))
    return dict(db.exec(q).all())


def can_manage_goal(
    p: Principal, proj: cm.CollabGoal, u_map: Mapping[UUID, om.Employee | None]
) -> bool:
    """Return whether principal may manage proj under E8 department hierarchy rules."""
    if p.actor_type != ActorKind.USER or p.user_id is None or p.org_id != proj.org_id:
        return False
    if p.is_org_admin or p.user_id == proj.owner_user_id:
        return True
    if manages_department(p, proj.context_department_id):
        return True
    emp = u_map.get(proj.owner_user_id)
    return emp is not None and manages_department(p, emp.department_id)


def _can_access_draft_goal(
    p: Principal,
    goal: cm.CollabGoal,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    u_map: Mapping[UUID, om.Employee | None],
) -> bool:
    """Enforce live manager/admin permission and persisted source-scope checks for DRAFT goals."""
    if p.actor_type != ActorKind.USER or p.user_id is None or p.org_id != goal.org_id:
        return False
    if p.is_org_admin:
        return True
    if not p.managed_department_ids:
        return False
    if goal.context_department_id is not None:
        if not manages_department(p, goal.context_department_id):
            return False
    else:
        emp = u_map.get(goal.owner_user_id)
        if p.user_id != goal.owner_user_id and (
            emp is None or not manages_department(p, emp.department_id)
        ):
            return False
    if isinstance(ss := goal.draft_source_scope, Mapping):
        if ss.get("is_org_admin") or (
            ss.get("collab_visibility_mode") == cp.VisibilityMode.OPEN
            and vis != cp.VisibilityMode.OPEN
        ):
            return False

        def _uids(raw: Any) -> list[UUID | None] | None:
            return (
                [commit_gate._opt_uuid(str(x)) for x in raw]
                if isinstance(raw, list)
                else None
            )

        ds = _uids(ss.get("managed_department_ids"))
        if ds is not None and any(
            d is None or not manages_department(p, d) for d in ds
        ):
            return False
        cs = _uids(ss.get("collab_read_employee_ids"))
        if cs is not None and any(
            (ce := emps.get(e) if e is not None else None) is None
            or ce.employment_status != om.EmploymentStatus.ACTIVE
            or not _can(p, vis, ce, False)
            for e in cs
        ):
            return False
        rs = _uids(ss.get("read_employee_ids", ss.get("visible_employee_ids")))
        if rs is not None:
            if any(
                (re := emps.get(e) if e is not None else None) is None
                or not can_view_employee(p, re)
                for e in rs
            ):
                return False
        elif ss.get("legacy_sensitive"):
            return False
    return True


def _can_edit_goal_target(
    p: Principal,
    goal: cm.CollabGoal,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    u_map: Mapping[UUID, om.Employee | None],
    *,
    published: bool = False,
) -> bool:
    if goal.status == cm.GoalStatus.DRAFT and not published:
        return _can_access_draft_goal(p, goal, vis, emps, u_map)
    return can_manage_goal(p, goal, u_map)


def bot_draft_goal_id(org_id: UUID, card_id: UUID) -> UUID:
    return uuid5(NAMESPACE_URL, f"orgpace-bot-draft-goal:{org_id}:{card_id}")


def _project_stages(
    g: cm.CollabGoal, works: Sequence[cm.CollabWork]
) -> tuple[GoalStageOut, ...]:
    sk = lambda w: (w.sort_order, w.window_start, w.id)  # noqa: E731
    ex = sorted((w for w in works if w.is_stage), key=sk)
    ns = sorted((w for w in works if not w.is_stage), key=sk)
    if not ex:
        if not ns:
            return ()
        st = GoalStageOut(
            title=g.title,
            stage_goal=g.description,
            window_start=g.target_start,
            window_end=g.target_end,
            is_implicit=True,
            work_ids=tuple(w.id for w in ns),
        )
        return (st,)
    by_id = {w.id: w for w in works}
    grp: dict[UUID, list[UUID]] = {s.id: [] for s in ex}
    for w in ns:
        cur, seen = w.parent_work_id, set[UUID]()
        while cur is not None and cur not in seen and cur not in grp:
            seen.add(cur)
            cur = by_id[cur].parent_work_id if cur in by_id else None
        grp[cur if cur in grp else ex[0].id].append(w.id)
    return tuple(
        GoalStageOut(
            id=s.id,
            title=s.title,
            stage_goal=s.stage_goal,
            window_start=s.window_start,
            window_end=s.window_end,
            sort_order=s.sort_order,
            work_ids=tuple(grp[s.id]),
        )
        for s in ex
    )


def _safe_add_days(base: date, days: int) -> date:
    if days <= 0:
        return base
    return date.max if days >= (date.max - base).days else base + timedelta(days=days)


def _active_progress(
    goal: cm.CollabGoal,
    works: Sequence[cm.CollabWork],
    rels: Sequence[cm.CollabRelation],
    cmts: Sequence[cm.CollabCommitment],
    pending_patches: Sequence[cm.CollabPatch],
    today: date,
    *,
    principal: Principal,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    gp: bool,
) -> tuple[
    tuple[GoalStageOut, ...],
    dict[UUID, dict[str, Any]],
    date | None,
    int,
    tuple[PlanStuckAlertOut, ...],
    int,
]:
    raw_stages = _project_stages(goal, works)
    act_by_id = {w.id: w for w in works if w.status != cm.WorkStatus.CANCELLED}
    cmts_by_w: dict[UUID, list[cm.CollabCommitment]] = defaultdict(list)
    for c in cmts:
        if c.status != cm.CommitmentStatus.CANCELLED:
            cmts_by_w[c.work_id].append(c)

    def _done(w: cm.CollabWork) -> bool:
        if goal.status == cm.GoalStatus.COMPLETED or w.status == cm.WorkStatus.DONE:
            return True
        ex = [
            c
            for c in cmts_by_w.get(w.id, ())
            if (c.role_in_work or "execution") != "mentor"
        ]
        return bool(ex) and all(c.status == cm.CommitmentStatus.DONE for c in ex)

    pend_by_w: dict[UUID, list[str]] = defaultdict(list)
    for pr in pending_patches:
        for op in pr.ops:
            if op.get("op") != "upsert_commitment" or not isinstance(
                cd := op.get("commitment"), Mapping
            ):
                continue
            wid = _opt_str_uuid(cd.get("work_id"))
            if wid is None or cd.get("role_in_work", "execution") == "mentor":
                continue
            emp = emps.get(pid) if (pid := _opt_str_uuid(cd.get("person_id"))) else None
            nm = (
                emp.display_name
                if emp and _can(principal, vis, emp, gp)
                else tr("其他部门成员（细节已隐藏）")
            )
            if nm not in pend_by_w[wid]:
                pend_by_w[wid].append(nm)

    preds_by_w: dict[UUID, list[UUID]] = defaultdict(list)
    for r in rels:
        if (
            r.relation_kind == cm.RelationKind.WORK_DEPENDENCY
            and r.source_work_id in act_by_id
            and r.target_work_id in act_by_id
        ):
            preds_by_w[r.target_work_id].append(r.source_work_id)
    st_of_w = {wid: i for i, st in enumerate(raw_stages) for wid in st.work_ids}
    first_open = next(
        (
            i
            for i, st in enumerate(raw_stages)
            if any(
                not _done(act_by_id[k])
                for k in st.work_ids
                if k in act_by_id and not act_by_id[k].is_stage
            )
        ),
        None,
    )
    stages_out, st_done = [], []
    for i, st in enumerate(raw_stages):
        sw = [
            act_by_id[k]
            for k in st.work_ids
            if k in act_by_id and not act_by_id[k].is_stage
        ]
        dn = sum(1 for w in sw if _done(w))
        has_open = dn < len(sw)
        all_d = goal.status == cm.GoalStatus.COMPLETED or (bool(sw) and dn == len(sw))
        st_done.append(goal.status == cm.GoalStatus.COMPLETED or not has_open)
        min_ws = min((w.window_start for w in sw), default=st.window_start)
        s_st: Literal["completed", "in_progress", "not_started"] = (
            "completed"
            if all_d
            else (
                "in_progress"
                if goal.status == cm.GoalStatus.ACTIVE
                and bool(sw)
                and (
                    any(w.status != cm.WorkStatus.OPEN or _done(w) for w in sw)
                    or (i == first_open and today >= min_ws)
                )
                else "not_started"
            )
        )
        prog = 100 if all_d else (round(100 * dn / len(sw)) if sw else 0)
        stages_out.append(
            st.model_copy(update={"status": s_st, "progress_percent": prog})
        )

    w_meta: dict[UUID, dict[str, Any]] = {}
    max_d, max_end, alerts, stuck_cnt = 0, goal.target_end, [], 0
    is_life = goal.status in (cm.GoalStatus.ACTIVE, cm.GoalStatus.COMPLETED)
    for w in (x for x in works if not x.is_stage):
        if w.status == cm.WorkStatus.CANCELLED:
            w_meta[w.id] = {
                "display_status": None,
                "delay_days": 0,
                "stuck_reason": None,
                "pending_assignees": (),
            }
            continue
        dw, wcs = _done(w), cmts_by_w.get(w.id, ())
        ex_cs = [c for c in wcs if (c.role_in_work or "execution") != "mentor"]
        p_nms, si = tuple(pend_by_w.get(w.id, ())), st_of_w.get(w.id)
        cst = stages_out[si] if si is not None and si < len(stages_out) else None
        ov_d = 0
        if is_life and not dw:
            ov_d = max(0, (today - w.window_end).days)
            for c in ex_cs:
                if c.status == cm.CommitmentStatus.ACTIVE:
                    ov = (
                        1
                        if c.tracking_state == cm.CommitmentTrackingState.OVERDUE
                        else 0
                    )
                    ov_d = max(ov_d, (today - c.end_date).days, ov)
            max_d = max(max_d, ov_d)
            max_end = max(max_end, w.window_end, today if ov_d > 0 else w.window_end)
        dep_b = any(
            (pw := act_by_id.get(p))
            and not _done(pw)
            and (today >= w.window_start or pw.window_end < today)
            for p in preds_by_w.get(w.id, ())
        )
        prev_b = bool(si and not st_done[si - 1] and cst and today >= cst.window_start)
        rsn: str | None = None
        if is_life and not dw:
            if ov_d > 0:
                rsn = tr("已晚 {days} 天", days=ov_d)
            elif dep_b:
                rsn = tr("前置工作尚未完成")
            elif prev_b:
                rsn = tr("上一阶段尚未完成")
        if not is_life:
            ds = None
        elif dw:
            ds = "completed"
        elif rsn:
            ds = "stuck"
        elif p_nms and not ex_cs:
            ds = "waiting_confirm"
        elif not ex_cs:
            ds = "missing_person"
        elif w.status == cm.WorkStatus.OPEN and (
            today < w.window_start or (cst and cst.status == "not_started")
        ):
            ds = "accepted"
        else:
            ds = "in_progress"
        stuck_cnt += ds == "stuck"
        w_meta[w.id] = {
            "display_status": ds,
            "delay_days": ov_d,
            "stuck_reason": rsn,
            "pending_assignees": p_nms,
        }
        if goal.status == cm.GoalStatus.ACTIVE and ds == "stuck":
            nxt = (
                stages_out[si + 1]
                if si is not None and si + 1 < len(stages_out)
                else None
            )
            pns = _safe_add_days(nxt.window_start, max(ov_d, 1)) if nxt else None
            if nxt and ov_d > 0 and pns:
                msg = tr(
                    "{work} 晚 {days} 天，{next_stage} 会推迟到 {start} 开始。怎么处理？",
                    work=w.title,
                    days=ov_d,
                    next_stage=nxt.title,
                    start=pns.strftime("%m-%d"),
                )
            elif ov_d > 0:
                msg = tr(
                    "{work} 已晚 {days} 天，预计影响项目按期完成。怎么处理？",
                    work=w.title,
                    days=ov_d,
                )
            else:
                msg = tr("{work} 因前置环节未完成已卡住。怎么处理？", work=w.title)
            alerts.append(
                PlanStuckAlertOut(
                    work_id=w.id,
                    work_title=w.title,
                    stage_id=cst.id if cst else None,
                    stage_title=cst.title if cst else None,
                    delay_days=ov_d,
                    next_stage_id=nxt.id if nxt else None,
                    next_stage_title=nxt.title if nxt else None,
                    projected_next_stage_start=pns,
                    message=msg,
                )
            )
    exp_end = (
        max(_safe_add_days(goal.target_end, max_d), max_end)
        if goal.status == cm.GoalStatus.ACTIVE
        else goal.target_end
    )
    g_delay = (
        max(0, (exp_end - goal.target_end).days)
        if goal.status == cm.GoalStatus.ACTIVE
        else 0
    )
    return tuple(stages_out), w_meta, exp_end, g_delay, tuple(alerts), stuck_cnt


def _goal_metrics(
    g: cm.CollabGoal,
    works: Sequence[cm.CollabWork],
    p_cnt: int,
    ov: set[UUID],
    today: date,
    pa_cnt: int = 0,
    cmt_done: Collection[UUID] = (),
    *,
    stuck_cnt: int | None = None,
) -> dict[str, Any]:
    stages, by_id = _project_stages(g, works), {w.id: w for w in works}
    leaf = [w for w in works if not w.is_stage and w.status != cm.WorkStatus.CANCELLED]

    def _done(w: cm.CollabWork) -> bool:
        return (
            g.status == cm.GoalStatus.COMPLETED
            or w.status == cm.WorkStatus.DONE
            or w.id in cmt_done
        )

    done = sum(_done(w) for w in leaf)
    act = (cm.WorkStatus.OPEN, cm.WorkStatus.IN_PROGRESS)
    blk = (
        stuck_cnt
        if stuck_cnt is not None
        else sum(
            not _done(w) and w.status in act and (w.window_end < today or w.id in ov)
            for w in leaf
        )
    )
    c_idx, c_ttl = None, None
    if stages and g.status == cm.GoalStatus.ACTIVE and p_cnt == 0:
        pick = len(stages) - 1
        for i, st in enumerate(stages):
            sw = [
                by_id[k]
                for k in st.work_ids
                if k in by_id and by_id[k].status != cm.WorkStatus.CANCELLED
            ]
            if sw and any(not _done(w) for w in sw):
                pick = i
                break
        c_idx = pick + 1
        c_ttl = None if stages[pick].is_implicit else stages[pick].title
    return {
        "stage_count": len(stages),
        "current_stage_index": c_idx,
        "current_stage_title": c_ttl,
        "progress_percent": round(100 * done / len(leaf)) if leaf else 0,
        "blocked_count": blk,
        "pending_approval_count": p_cnt,
        "pending_approver_count": pa_cnt,
    }


def _gsum(
    g: cm.CollabGoal,
    p: Principal,
    m: cp.VisibilityMode,
    u_map: Mapping[UUID, om.Employee | None],
    gp: bool,
    plan_titles: Mapping[UUID, str] | None = None,
    metrics: Mapping[str, Any] | None = None,
    *,
    emps: Mapping[UUID, om.Employee] | None = None,
    published: bool = False,
) -> tuple[GoalSummary, bool]:
    uid, uname, red = _vis_u(p, m, g.owner_user_id, u_map, gp)
    u: dict[str, Any] = {
        "owner_user_id": uid,
        "owner_name": uname,
        "is_owner": p.user_id == g.owner_user_id,
        "can_manage": _can_edit_goal_target(
            p, g, m, emps or {}, u_map, published=published
        ),
        "plan_goal_title": (
            plan_titles.get(g.plan_goal_id)
            if g.plan_goal_id is not None and plan_titles is not None
            else None
        ),
    }
    if metrics:
        u |= metrics
    return GoalSummary.model_validate(g).model_copy(update=u), red


def _is_feedback_mgr(p: Principal, emp: om.Employee) -> bool:
    return (
        p.actor_type == ActorKind.USER
        and p.user_id is not None
        and p.employee_id != emp.id
        and (p.is_org_admin or manages_department(p, emp.department_id))
    )


def commitment_out(
    p: Principal, db: Session, c: cm.CollabCommitment, emp: om.Employee
) -> GoalCommitmentOut:
    """Serialize a CollabCommitment with manager action flags for the caller."""
    im, st, act = _is_feedback_mgr(p, emp), c.status, om.EmploymentStatus.ACTIVE
    done = st == cm.CommitmentStatus.DONE
    hfb = im and done and bool(feedback.has_commitment_feedback(db, p.org_id, [c.id]))
    cfb = im and done and emp.employment_status == act and not hfb
    upd: dict[str, Any] = {"employee_name": emp.display_name, "has_feedback": hfb}
    upd |= {"can_complete": im and st == cm.CommitmentStatus.ACTIVE}
    return GoalCommitmentOut.model_validate(c).model_copy(
        update=upd | {"can_submit_feedback": cfb}
    )


def _grows(db: Session, m: type[Any], oid: UUID, gid: UUID, *ord_: Any) -> list[Any]:
    q = select(m).where(m.org_id == oid, m.goal_id == gid).order_by(*ord_)
    return list(db.exec(q).all())


def _bulk_user_principals(
    db: Session, oid: UUID, uids: Collection[UUID], depts: Mapping[UUID, om.Department]
) -> dict[UUID, Principal]:
    if not uids:
        return {}
    OM, RG = om.OrgMembership, om.RoleGrant
    m_rows = list(
        db.exec(
            select(OM)
            .join(User, col(User.id) == OM.user_id)
            .where(OM.org_id == oid, col(OM.user_id).in_(list(uids)), User.is_active)
        ).all()
    )
    if not m_rows:
        return {}
    g_by_mid: dict[UUID, list[tuple[str, UUID | None]]] = defaultdict(list)
    for mid, role, did in db.exec(
        select(RG.membership_id, RG.role, RG.department_id).where(
            RG.org_id == oid, col(RG.membership_id).in_([m.id for m in m_rows])
        )
    ).all():
        g_by_mid[mid].append((role, did))
    children: dict[UUID | None, list[UUID]] = defaultdict(list)
    for did, d in depts.items():
        children[d.parent_department_id].append(did)
    out: dict[UUID, Principal] = {}
    for m in m_rows:
        gs = g_by_mid.get(m.id, ())
        seeds = {did for r, did in gs if r == om.Role.DEPT_MANAGER and did is not None}
        scope, stack = set(seeds), list(seeds)
        while stack:
            for ch in children.get(stack.pop(), ()):
                if ch not in scope:
                    scope.add(ch)
                    stack.append(ch)
        out[m.user_id] = Principal(
            ActorKind.USER,
            oid,
            m.user_id,
            m.employee_id,
            any(r == om.Role.ORG_ADMIN for r, _ in gs),
            frozenset(scope),
        )
    return out


_PatchBundle = tuple[
    list[cm.CollabPatch],
    dict[UUID, tuple[cp.ApprovalPlan, set[tuple[str, UUID | None]], bool]],
]


def _load_patch_bundle(
    db: Session,
    oid: UUID,
    gmap: Mapping[UUID, cm.CollabGoal],
    now: datetime,
    *,
    viewer: Principal | None = None,
) -> _PatchBundle:
    if not gmap:
        return [], {}
    CP, CA = cm.CollabPatch, cm.CollabPatchApproval
    h_ok = col(CP.hold_expires_at).is_(None) | (col(CP.hold_expires_at) > now)
    p_rows = list(
        db.exec(
            select(CP).where(
                CP.org_id == oid,
                col(CP.goal_id).in_(list(gmap)),
                CP.status == cm.PatchStatus.PENDING,
                h_ok,
            )
        ).all()
    )
    if not p_rows:
        return [], {}
    amap: dict[UUID, list[cm.CollabPatchApproval]] = defaultdict(list)
    for a in db.exec(
        select(CA).where(CA.org_id == oid, col(CA.patch_id).in_([p.id for p in p_rows]))
    ).all():
        amap[a.patch_id].append(a)
    cand: list[
        tuple[
            cm.CollabPatch, cm.CollabGoal, sc.GraphPatch, list[cm.CollabPatchApproval]
        ]
    ] = []
    for pr in p_rows:
        if (pgid := pr.goal_id) is None or (goal := gmap.get(pgid)) is None:
            continue
        apps = amap.get(pr.id, [])
        if any(a.decision == cm.ApprovalDecision.REJECTED for a in apps):
            continue
        try:
            dec = patch_codec.decode_patch(pr.ops)
            patch_codec.validate_patch_scope(goal.id, dec)
            cand.append((pr, goal, dec, apps))
        except patch_codec.PatchInvalid, sc.PatchError, ValueError, cp.CollabForbidden:
            continue
    if not cand:
        return p_rows, {}
    states = _evaluate_patches(
        db,
        oid,
        [
            (pr, g.owner_user_id, (g.target_start, g.target_end), dec, apps)
            for pr, g, dec, apps in cand
        ],
        {g.id for _, g, _, _ in cand},
        (),
        now,
        viewer,
    )
    return p_rows, {
        pid: (plan, done, bool(roles)) for pid, (plan, done, roles) in states.items()
    }


# (patch, goal owner user, goal window, patch bound to a goal, its approvals)
type _PatchCand = tuple[
    cm.CollabPatch,
    UUID,
    tuple[date, date],
    sc.GraphPatch,
    list[cm.CollabPatchApproval],
]


def _has_hold_ref(node: object) -> bool:
    """True when any ``*_id`` / ``*_ids`` field names a reserved ``::hold::`` id."""
    if isinstance(node, tuple):
        return any(_has_hold_ref(x) for x in node)
    if not is_dataclass(node):
        return False
    for f in fields(node):
        v = getattr(node, f.name)
        if f.name.endswith(("_id", "_ids")):
            ids = (v,) if isinstance(v, str) else v if isinstance(v, tuple) else ()
            if any(isinstance(x, str) and "::hold::" in x for x in ids):
                return True
        elif _has_hold_ref(v):
            return True
    return False


def _evaluate_patches(
    db: Session,
    oid: UUID,
    cand: Sequence[_PatchCand],
    goal_ids: Collection[UUID],
    ngs: Sequence[tuple[UUID, commit_gate.NewGoalDraftInput]],
    now: datetime,
    viewer: Principal | None,
) -> dict[
    UUID,
    tuple[cp.ApprovalPlan, set[tuple[str, UUID | None]], tuple[cm.ApprovalRole, ...]],
]:
    """Resolve plans for many patches with one batch of lookups.

    Returns (plan, done approvals, viewer's open roles) per patch id.
    """
    from app.domains.collab import patch_apply

    scoped: list[_PatchCand] = []
    eids, wids, cids, rids = set[UUID](), set[UUID](), set[UUID](), set[UUID]()
    for one in cand:
        try:
            if _has_hold_ref(one[3]):  # the write path rejects these ids too
                continue
            refs = patch_apply.extract_patch_refs(one[3])
        except ValueError, patch_codec.PatchInvalid, sc.PatchError, cp.CollabForbidden:
            continue  # a malformed id only drops this patch
        scoped.append(one)
        for acc, found in zip((eids, wids, cids, rids), refs, strict=True):
            acc.update(found)
    if not scoped:
        return {}
    _, mode = commit_gate._load_modes(db, oid)
    try:
        # Scope the graph to the touched people, as the per-patch path does.
        graph = commit_gate._load_graph_multi(
            db,
            oid,
            tuple(goal_ids),
            now,
            holds=False,
            ngs=tuple(ngs),
            employee_ids=patch_apply.resolve_touched_employee_ids(
                db, oid, eids, wids, cids, rids
            ),
        )
    except (
        ValueError,
        patch_codec.PatchInvalid,
        sc.PatchError,
        cp.CollabForbidden,
        commit_gate.PatchConflict,
    ):
        return {}  # e.g. clashing capability level orders: degrade, do not fail
    r_ctx = routing._load_org_review_context(db, oid)
    ok_cand, touched_all, uids = [], set[UUID](), set[UUID]()
    for pr, owner, window, dec, apps in scoped:
        try:
            ts, _ = cp._analyze_patch(graph, dec, window)
        except ValueError, cp.CollabForbidden:
            continue
        ok_cand.append((pr, owner, window, dec, apps))
        touched_all.update(ts)
        uids.add(pr.proposed_by_user_id)
        uids.update(
            a.approver_user_id
            for a in apps
            if a.decision == cm.ApprovalDecision.APPROVED
        )
    if not ok_cand:
        return {}
    t_list = sorted(touched_all)
    p_by_uid = _bulk_user_principals(db, oid, uids, r_ctx.departments)
    e_depts = cp._load_emp_depts(db, oid, t_list)
    assigns = routing._review_assignments(db, oid, t_list, ctx=r_ctx) if t_list else {}
    rev_map = {
        eid: (pri, routing._auto_delegates_for_assignment(r_ctx, eid, pri, md)[0])
        for eid, (pri, _, md) in assigns.items()
    }
    rev_cache: dict[UUID, set[UUID]] = {}

    def _rev_eids(actor: Principal) -> set[UUID]:
        if actor.user_id is None:
            return set()
        if (hit := rev_cache.get(actor.user_id)) is None:
            hit = {
                eid
                for eid, uh in routing._reviewable_assignments(
                    actor, r_ctx, assigns
                ).items()
                if uh is not None
            }
            rev_cache[actor.user_id] = hit
        return hit

    def _can_app(actor: Principal, req: cp.RequiredApproval, p_uid: UUID) -> bool:
        try:
            cp.ApprovalPolicy.verify_approver(
                db,
                actor,
                req,
                org_id=oid,
                proposed_by_user_id=p_uid,
                can_review_emp_ids=_rev_eids(actor),
            )
            return True
        except commit_gate.PatchConflict, cp.CollabForbidden:
            return False

    states: dict[
        UUID,
        tuple[
            cp.ApprovalPlan,
            set[tuple[str, UUID | None]],
            tuple[cm.ApprovalRole, ...],
        ],
    ] = {}
    for pr, owner, window, dec, apps in ok_cand:
        if (prop := p_by_uid.get(pr.proposed_by_user_id)) is None:
            continue
        try:
            plan = cp.ApprovalPolicy.resolve_required_approvals(
                db,
                org_id=oid,
                mode=mode,
                proposer=prop,
                goal_owner_user_id=owner,
                goal_window=window,
                graph=graph,
                patch=dec,
                employee_user_map=r_ctx.active_user_by_emp_id,
                employee_dept_map=e_depts,
                review_participants_map=rev_map,
            )
        except ValueError, cp.CollabForbidden, commit_gate.PatchConflict:
            continue
        req_map = {commit_gate._rk(r): r for r in plan.required_approvals}
        done: set[tuple[str, UUID | None]] = set()
        for a in apps:
            if a.decision == cm.ApprovalDecision.APPROVED:
                key = (a.approval_role.value, a.subject_employee_id)
                if (
                    (req := req_map.get(key)) is not None
                    and (ap := p_by_uid.get(a.approver_user_id)) is not None
                    and _can_app(ap, req, pr.proposed_by_user_id)
                ):
                    done.add(key)
        roles: set[cm.ApprovalRole] = set()
        if (
            viewer is not None
            and viewer.actor_type == ActorKind.USER
            and viewer.user_id is not None
            and pr.proposed_by_user_id != viewer.user_id
        ):
            roles = {
                cm.ApprovalRole(req.approval_role.value)
                for req in plan.required_approvals
                if commit_gate._rk(req) not in done
                and _can_app(viewer, req, pr.proposed_by_user_id)
            }
        sc_role = cm.ApprovalRole.SELF_CONSENT
        states[pr.id] = (
            plan,
            done,
            tuple(sorted(roles, key=lambda r: (r != sc_role, r.value))),
        )
    return states


def _load_goal_aux(
    db: Session,
    oid: UUID,
    gmap: Mapping[UUID, cm.CollabGoal],
    patch_bundle: _PatchBundle | None = None,
) -> tuple[
    dict[UUID, list[cm.CollabWork]],
    dict[UUID, int],
    dict[UUID, int],
    dict[UUID, set[UUID]],
    dict[UUID, set[UUID]],
    dict[UUID, list[cm.CollabCommitment]],
    dict[UUID, list[cm.CollabRelation]],
]:
    if not gmap:
        return {}, {}, {}, {}, {}, {}, {}
    CW, CP, CC, CR, gl = (
        cm.CollabWork,
        cm.CollabPatch,
        cm.CollabCommitment,
        cm.CollabRelation,
        list(gmap),
    )
    wm: dict[UUID, list[cm.CollabWork]] = defaultdict(list)
    for w in db.exec(
        select(CW)
        .where(CW.org_id == oid, col(CW.goal_id).in_(gl))
        .order_by(col(CW.sort_order), col(CW.window_start), col(CW.id))
    ).all():
        wm[w.goal_id].append(w)
    pc: dict[UUID, int] = defaultdict(int)
    akeys: dict[UUID, set[tuple[Any, ...]]] = defaultdict(set)
    if patch_bundle is not None:
        p_rows, states = patch_bundle
        for pr in p_rows:
            if (pgid := pr.goal_id) is None or pgid not in gmap:
                continue
            pc[pgid] += 1
            if (st := states.get(pr.id)) is not None:
                akeys[pgid].update(
                    ("user", next(iter(e)))
                    if len(e := r.eligible_user_ids) == 1
                    else (("approver_group", e) if e else ("req", commit_gate._rk(r)))
                    for r in st[0].required_approvals
                    if commit_gate._rk(r) not in st[1]
                )
    else:
        h_ok = col(CP.hold_expires_at).is_(None) | (col(CP.hold_expires_at) > utc_now())
        for g in db.exec(
            select(CP.goal_id).where(
                CP.org_id == oid,
                col(CP.goal_id).in_(gl),
                CP.status == cm.PatchStatus.PENDING,
                h_ok,
            )
        ).all():
            if g is not None:
                pc[g] += 1
    ov: dict[UUID, set[UUID]] = defaultdict(set)
    ex_total: dict[tuple[UUID, UUID], int] = defaultdict(int)
    ex_done: dict[tuple[UUID, UUID], int] = defaultdict(int)
    cmts_by_g: dict[UUID, list[cm.CollabCommitment]] = defaultdict(list)
    for c_row in db.exec(
        select(CC).where(
            CC.org_id == oid,
            col(CC.goal_id).in_(gl),
            CC.status != cm.CommitmentStatus.CANCELLED,
        )
    ).all():
        g, wid = c_row.goal_id, c_row.work_id
        cmts_by_g[g].append(c_row)
        if (
            c_row.status == cm.CommitmentStatus.ACTIVE
            and c_row.tracking_state == cm.CommitmentTrackingState.OVERDUE
        ):
            ov[g].add(wid)
        if (c_row.role_in_work or "execution") != "mentor":
            ex_total[(g, wid)] += 1
            if c_row.status == cm.CommitmentStatus.DONE:
                ex_done[(g, wid)] += 1
    rels_by_g: dict[UUID, list[cm.CollabRelation]] = defaultdict(list)
    for r_row in db.exec(
        select(CR).where(
            CR.org_id == oid,
            col(CR.goal_id).in_(gl),
            CR.relation_kind == cm.RelationKind.WORK_DEPENDENCY,
        )
    ).all():
        rels_by_g[r_row.goal_id].append(r_row)
    cmt_done: dict[UUID, set[UUID]] = defaultdict(set)
    for (g, wid), cnt in ex_total.items():
        if cnt > 0 and ex_done[(g, wid)] == cnt:
            cmt_done[g].add(wid)
    return (
        wm,
        pc,
        {g: len(k) for g, k in akeys.items()},
        ov,
        cmt_done,
        cmts_by_g,
        rels_by_g,
    )


def _filter_plan_scope_goals(
    p: Principal,
    db: Session,
    goals: Sequence[cm.CollabGoal],
    pub_drafts: Collection[UUID],
    emps: Mapping[UUID, om.Employee],
    u_map: Mapping[UUID, om.Employee | None],
    gp: bool,
    patch_bundle: _PatchBundle | None = None,
) -> list[cm.CollabGoal]:
    if not goals or p.actor_type != ActorKind.USER or p.user_id is None:
        return []
    if p.is_org_admin or gp:
        return list(goals)
    oid, vis_ids, mgr = p.org_id, set[UUID](), p.managed_department_ids

    def hit(eid: UUID | None) -> bool:
        return eid is not None and (
            eid == p.employee_id
            or bool(
                mgr and (e := emps.get(eid)) and manages_department(p, e.department_id)
            )
        )

    for g in goals:
        oe = u_map.get(g.owner_user_id)
        if (
            (g.status == cm.GoalStatus.DRAFT and g.id not in pub_drafts)
            or g.owner_user_id == p.user_id
            or (
                mgr
                and (
                    manages_department(p, g.context_department_id)
                    or (oe is not None and manages_department(p, oe.department_id))
                )
            )
        ):
            vis_ids.add(g.id)
    if rids := [g.id for g in goals if g.id not in vis_ids]:
        CC, CR = cm.CollabCommitment, cm.CollabRelation
        for gid, eid in db.exec(
            select(CC.goal_id, CC.employee_id).where(
                CC.org_id == oid,
                col(CC.goal_id).in_(rids),
                CC.status != cm.CommitmentStatus.CANCELLED,
            )
        ).all():
            if hit(eid):
                vis_ids.add(gid)
        for gid, se, te in db.exec(
            select(CR.goal_id, CR.source_employee_id, CR.target_employee_id).where(
                CR.org_id == oid,
                col(CR.goal_id).in_(rids),
                CR.relation_kind != cm.RelationKind.WORK_DEPENDENCY,
            )
        ).all():
            if hit(se) or hit(te):
                vis_ids.add(gid)
        if still := {k for k in rids if k not in vis_ids}:
            p_rows, states = (
                patch_bundle
                if patch_bundle is not None
                else _load_patch_bundle(
                    db,
                    oid,
                    {g.id: g for g in goals if g.id in still},
                    utc_now(),
                    viewer=p,
                )
            )
            for pr in p_rows:
                if (pgid := pr.goal_id) is None or pgid not in still or pgid in vis_ids:
                    continue
                if (st := states.get(pr.id)) is not None and (
                    st[2]
                    or (mgr and any(hit(eid) for eid in st[0].touched_employee_ids))
                ):
                    vis_ids.add(pgid)
    return [g for g in goals if g.id in vis_ids]


def _extract_draft_new_goal(
    dpl: Mapping[str, Any],
) -> tuple[Any, list[Any]]:
    if dpl.get("new_goal") is not None:
        r = dpl.get("ops")
        return dpl.get("new_goal"), r if isinstance(r, list) else []
    ms = dpl.get("members")
    if isinstance(ms, list):
        for m in ms:
            if isinstance(m, Mapping) and m.get("new_goal") is not None:
                r = m.get("ops")
                return m.get("new_goal"), r if isinstance(r, list) else []
    return None, []


def _bot_draft_summary(
    p: Principal,
    u_map: Mapping[UUID, om.Employee | None],
    sid: UUID,
    cid: UUID,
    ts: datetime,
    dpl: Mapping[str, Any],
) -> GoalSummary | None:
    raw_ng, ops = _extract_draft_new_goal(dpl)
    try:
        ng = commit_gate.NewGoalDraftInput.model_validate(raw_ng)
    except pydantic.ValidationError:
        return None
    emp = u_map.get(p.user_id) if p.user_id else None
    st_n = int(any(isinstance(o, Mapping) and o.get("op") == "add_work" for o in ops))
    d = ng.model_dump() | {"id": bot_draft_goal_id(p.org_id, cid), "revision": 1}
    d |= {"title": sanitize_collab_display(ng.title), "status": cm.GoalStatus.DRAFT}
    d |= {"description": sanitize_collab_display(ng.description), "origin": "bot"}
    d |= {"owner_user_id": p.user_id, "owner_name": emp.display_name if emp else None}
    d |= {"is_owner": True, "created_at": ts, "can_manage": True, "stage_count": st_n}
    ms = dpl.get("members")
    d |= {
        "is_bot_draft": True,
        "draft_card_id": cid,
        "draft_is_group": isinstance(ms, list) and len(ms) > 1,
        "bot_session_id": sid,
    }
    return GoalSummary(**d)


def list_goals(
    principal: Principal,
    session: Session,
    *,
    status: cm.GoalStatus | None = None,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
    bot_drafts: Sequence[
        tuple[UUID, UUID, datetime, Mapping[str, Any], Mapping[str, Any]]
    ] = (),
    plan_scope: bool = False,
) -> list[GoalSummary]:
    """List collaboration goals for the caller's org with VisibilityPolicy redaction."""
    vis, oid = _setup(principal, session, org_id), principal.org_id
    gp, (emps, u_map) = is_authorized_global_planner, _people(session, oid)
    CG, CP = cm.CollabGoal, cm.CollabPatch
    q = select(CG).where(CG.org_id == oid)
    if status is not None:
        q = q.where(CG.status == status)
    all_rows = list(
        session.exec(q.order_by(col(CG.created_at).desc(), col(CG.id))).all()
    )
    pub_drafts = graph_store.published_draft_goal_ids(
        session, oid, [g.id for g in all_rows if g.status == cm.GoalStatus.DRAFT]
    )
    rows = [
        g
        for g in all_rows
        if g.status != cm.GoalStatus.DRAFT
        or g.id in pub_drafts
        or gp
        or _can_access_draft_goal(principal, g, vis, emps, u_map)
    ]
    pb: _PatchBundle | None = None
    if plan_scope:
        pb = _load_patch_bundle(
            session, oid, {g.id: g for g in rows}, utc_now(), viewer=principal
        )
        rows = _filter_plan_scope_goals(
            principal, session, rows, pub_drafts, emps, u_map, gp, pb
        )
        scope_ids = {g.id for g in rows}
    elif principal.actor_type != ActorKind.USER:
        scope_ids = {g.id for g in rows}
    else:
        scope_ids = {
            g.id
            for g in _filter_plan_scope_goals(
                principal, session, rows, pub_drafts, emps, u_map, gp, None
            )
        }
    pt = _plan_meta(session, oid, rows)
    wm, pc, pa_cnt, ov, cmt_done, cmts_by_g, rels_by_g = _load_goal_aux(
        session, oid, {g.id: g for g in rows if g.id in scope_ids}, pb
    )
    td = utc_now().date()

    def _sum_metrics(g: cm.CollabGoal) -> dict[str, Any] | None:
        if g.id not in scope_ids:
            return None
        ws = wm.get(g.id, ())
        scnt = _active_progress(
            g,
            ws,
            rels_by_g.get(g.id, ()),
            cmts_by_g.get(g.id, ()),
            (),
            td,
            principal=principal,
            vis=vis,
            emps=emps,
            gp=gp,
        )[5]
        return _goal_metrics(
            g,
            ws,
            pc.get(g.id, 0),
            ov.get(g.id, set()),
            td,
            pa_cnt.get(g.id, 0),
            cmt_done.get(g.id, ()),
            stuck_cnt=scnt,
        )

    out = [
        _gsum(
            g,
            principal,
            vis,
            u_map,
            gp,
            pt,
            _sum_metrics(g),
            emps=emps,
            published=g.id in pub_drafts,
        )[0]
        for g in rows
    ]
    if bot_drafts and status in (None, cm.GoalStatus.DRAFT):
        seen = {g.id for g in out}
        dps = {
            commit_gate._draft_card_patch_uuid(oid, c): c for _, c, *_ in bot_drafts
        } | {
            uuid5(NAMESPACE_URL, f"orgpace-draft-card-group:{oid}:{c}"): c
            for _, c, *_ in bot_drafts
        }
        st_in = col(CP.status).in_([cm.PatchStatus.PENDING, cm.PatchStatus.COMMITTED])
        sub_q = select(CP.id, CP.patch_group_id).where(
            CP.org_id == oid,
            st_in,
            col(CP.id).in_(dps) | col(CP.patch_group_id).in_(dps),
        )
        sub = {
            dps.get(a) or (dps.get(b) if b else None)
            for a, b in session.exec(sub_q).all()
        }
        for sid, cid, ts, _, dpl in bot_drafts:
            if cid not in sub and bot_draft_goal_id(oid, cid) not in seen:
                if item := _bot_draft_summary(principal, u_map, sid, cid, ts, dpl):
                    seen.add(item.id)
                    out.append(item)
    return out


def list_collaborator_candidates(
    principal: Principal,
    session: Session,
    *,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
) -> list[CollaboratorCandidateOut]:
    """List active collaborator invite candidates obeying VisibilityPolicy."""
    vis = _setup(principal, session, org_id)
    E, D, OM, gp = (
        om.Employee,
        om.Department,
        om.OrgMembership,
        is_authorized_global_planner,
    )
    active_users_q = (
        select(OM.employee_id, OM.user_id)
        .join(User, col(User.id) == OM.user_id)
        .where(
            OM.org_id == principal.org_id,
            col(OM.employee_id).is_not(None),
            User.is_active,
        )
    )
    emp_users = {
        eid: uid for eid, uid in session.exec(active_users_q).all() if eid is not None
    }
    q = (
        select(E.id, E.display_name, E.department_id, D.name)
        .outerjoin(
            D, (col(D.org_id) == col(E.org_id)) & (col(D.id) == col(E.department_id))
        )
        .where(
            E.org_id == principal.org_id,
            E.employment_status == om.EmploymentStatus.ACTIVE,
        )
        .order_by(col(E.display_name), col(E.id))
    )
    return [
        CollaboratorCandidateOut(
            id=eid,
            display_name=name,
            department_id=did,
            department_name=dname,
            user_id=emp_users.get(eid),
        )
        for eid, name, did, dname in session.exec(q).all()
        if cp.VisibilityPolicy.can_view_person_detail(
            principal,
            mode=vis,
            employee_org_id=principal.org_id,
            employee_id=eid,
            employee_department_id=did,
            is_authorized_global_planner=gp,
        )
    ]


def get_goal_detail(
    principal: Principal,
    session: Session,
    goal_id: UUID,
    *,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
    plan_scope: bool = False,
) -> GoalDetail:
    """Fetch a collaboration goal with redacted works, relations, and commitments."""
    vis = _setup(principal, session, org_id)
    gp, oid = is_authorized_global_planner, principal.org_id
    CG, CW, CR, CC = (
        cm.CollabGoal,
        cm.CollabWork,
        cm.CollabRelation,
        cm.CollabCommitment,
    )
    gq = select(CG).where(CG.org_id == oid, CG.id == goal_id)
    if (goal := session.exec(gq).one_or_none()) is None:
        raise commit_gate.CollabNotFound()
    emps, u_map = _people(session, oid)
    is_pub = goal.status == cm.GoalStatus.DRAFT and graph_store.has_published_records(
        session, oid, goal_id
    )
    if (
        goal.status == cm.GoalStatus.DRAFT
        and not is_pub
        and not gp
        and not _can_access_draft_goal(principal, goal, vis, emps, u_map)
    ):
        raise cp.CollabForbidden("无权查看该草稿计划")
    pb: _PatchBundle | None = None
    if plan_scope:
        pb = _load_patch_bundle(
            session, oid, {goal_id: goal}, utc_now(), viewer=principal
        )
        if not _filter_plan_scope_goals(
            principal,
            session,
            (goal,),
            {goal_id} if is_pub else set(),
            emps,
            u_map,
            gp,
            pb,
        ):
            raise cp.CollabForbidden("无权查看该项目计划")
        in_scope = True
    elif principal.actor_type != ActorKind.USER:
        in_scope = True
    else:
        in_scope = bool(
            _filter_plan_scope_goals(
                principal,
                session,
                (goal,),
                {goal_id} if is_pub else set(),
                emps,
                u_map,
                gp,
                None,
            )
        )
    works = _grows(
        session,
        CW,
        oid,
        goal_id,
        col(CW.sort_order),
        col(CW.window_start),
        col(CW.id),
    )
    rels = _grows(session, CR, oid, goal_id, col(CR.id))
    cmts = _grows(session, CC, oid, goal_id, col(CC.start_date), col(CC.id))
    pt = _plan_meta(session, oid, [goal])
    if in_scope:
        _, p_cnt, pa_cnt, ov_map, cmt_done, _, _ = _load_goal_aux(
            session, oid, {goal_id: goal}, pb
        )
        metrics = _goal_metrics(
            goal,
            works,
            p_cnt.get(goal_id, 0),
            ov_map.get(goal_id, set()),
            utc_now().date(),
            pa_cnt.get(goal_id, 0),
            cmt_done.get(goal_id, ()),
        )
    else:
        metrics = None
    summary, red = _gsum(
        goal, principal, vis, u_map, gp, pt, metrics, emps=emps, published=is_pub
    )
    if not in_scope and principal.actor_type == ActorKind.USER:
        return GoalDetail(
            **summary.model_dump(),
            visibility_mode=vis,
            has_redacted_cross_department=red or bool(works or rels or cmts),
        )

    rels_out, seen_r = [], set()
    for r in rels:
        if r.relation_kind == cm.RelationKind.WORK_DEPENDENCY:
            rels_out.append(GoalRelationOut.model_validate(r))
            continue
        se = emps.get(r.source_employee_id) if r.source_employee_id else None
        te = emps.get(r.target_employee_id) if r.target_employee_id else None
        sok, tok = _can(principal, vis, se, gp), _can(principal, vis, te, gp)
        if sok and tok and se and te:
            nm = {"source_employee_name": se.display_name}
            nm["target_employee_name"] = te.display_name
            rels_out.append(GoalRelationOut.model_validate(r).model_copy(update=nm))
            continue
        red = True
        sv, tv = se.id if sok and se else None, te.id if tok and te else None
        if (rk := (r.work_id, sv, tv, r.collaboration_kind)) not in seen_r:
            seen_r.add(rk)
            d: dict[str, Any] = {"relation_kind": r.relation_kind, "work_id": r.work_id}
            d |= {"source_employee_id": sv, "target_employee_id": tv}
            d["source_employee_name"] = se.display_name if sv and se else None
            d["target_employee_name"] = te.display_name if tv and te else None
            d |= {"collaboration_kind": r.collaboration_kind, "person_redacted": True}
            rels_out.append(GoalRelationOut(**d))

    vis_map: dict[UUID, tuple[om.Employee, bool]] = {}
    for c in cmts:
        emp = emps.get(c.employee_id)
        if _can(principal, vis, emp, gp) and emp is not None:
            vis_map[c.id] = (emp, _is_feedback_mgr(principal, emp))
    elig = [
        c.id
        for c in cmts
        if (entry := vis_map.get(c.id)) is not None
        and entry[1]
        and c.status == cm.CommitmentStatus.DONE
    ]
    recorded_fb = (
        feedback.has_commitment_feedback(session, oid, elig) if elig else set()
    )

    cmts_out, seen_c = [], set()
    for c in cmts:
        if (entry := vis_map.get(c.id)) is not None:
            emp, is_mgr = entry
            is_done = c.status == cm.CommitmentStatus.DONE
            has_fb = (c.id in recorded_fb) if (is_mgr and is_done) else False
            can_fb = (
                is_mgr
                and is_done
                and emp.employment_status == om.EmploymentStatus.ACTIVE
                and not has_fb
            )
            upd: dict[str, Any] = {
                "employee_name": emp.display_name,
                "can_complete": is_mgr and c.status == cm.CommitmentStatus.ACTIVE,
                "can_submit_feedback": can_fb,
                "has_feedback": has_fb,
            }
            cmts_out.append(GoalCommitmentOut.model_validate(c).model_copy(update=upd))
            continue
        red = True
        if c.work_id not in seen_c:
            seen_c.add(c.work_id)
            cmts_out.append(GoalCommitmentOut(work_id=c.work_id, person_redacted=True))

    def _hide(val: Any) -> bool:
        if not isinstance(val, str):
            return False
        uid = commit_gate._opt_uuid(val)
        return uid is not None and not _can(principal, vis, emps.get(uid), gp)

    def _redact_spec(spec: Mapping[str, Any] | None) -> dict[str, JsonValue] | None:
        nonlocal red
        if not spec:
            return None
        out: dict[str, Any] = dict(spec)
        for key, pfx in (
            ("candidate_id", "candidate"),
            ("mentor_employee_id", "mentor"),
        ):
            if _hide(out.get(key)):
                red = True
                for dk in [
                    k
                    for k in list(out)
                    if k != key and (k == pfx or k.startswith(f"{pfx}_"))
                ]:
                    out.pop(dk, None)
                out[key] = None
                out["person_redacted"] = True
        if isinstance(arr := out.get("assignments"), list):
            rows: list[Any] = []
            for it in arr:
                if isinstance(it, Mapping) and _hide(it.get("employee_id")):
                    red = True
                    rows.append({"person_redacted": True})
                elif isinstance(it, Mapping) and not it.get("employee_name"):
                    eid_it = _opt_str_uuid(it.get("employee_id"))
                    emp_r = emps.get(eid_it) if eid_it is not None else None
                    rows.append(
                        {**it, "employee_name": emp_r.display_name}
                        if emp_r is not None
                        else it
                    )
                else:
                    rows.append(it)
            out["assignments"] = rows
        if isinstance(arr := out.get("relations"), list):
            r_rows: list[Any] = []
            for it in arr:
                if isinstance(it, Mapping) and (
                    _hide(it.get("source_id")) or _hide(it.get("target_id"))
                ):
                    red = True
                    r_rows.append(
                        {
                            "relation_type": it.get("relation_type"),
                            "person_redacted": True,
                        }
                    )
                else:
                    r_rows.append(it)
            out["relations"] = r_rows
        return cast(dict[str, JsonValue], out)

    exec_wids = {
        c.work_id
        for c in cmts
        if c.status != cm.CommitmentStatus.CANCELLED
        and (c.role_in_work or "execution") != "mentor"
    }
    today_d = utc_now().date()
    pend_patches = (
        [pr for pr in pb[0] if pr.goal_id == goal_id]
        if pb is not None
        else list(
            session.exec(
                select(cm.CollabPatch).where(
                    cm.CollabPatch.org_id == oid,
                    cm.CollabPatch.goal_id == goal_id,
                    cm.CollabPatch.status == cm.PatchStatus.PENDING,
                    col(cm.CollabPatch.hold_expires_at).is_(None)
                    | (col(cm.CollabPatch.hold_expires_at) > utc_now()),
                )
            ).all()
        )
    )
    stages_out, w_meta, exp_end, g_delay, stuck_alerts, stuck_cnt = _active_progress(
        goal,
        works,
        rels,
        cmts,
        pend_patches,
        today_d,
        principal=principal,
        vis=vis,
        emps=emps,
        gp=gp,
    )
    w_out = tuple(
        GoalWorkOut.model_validate(w).model_copy(
            update={
                "draft_spec": _redact_spec(w.draft_spec),
                "has_execution_commitment": w.id in exec_wids,
                **w_meta.get(w.id, {}),
            }
        )
        for w in works
    )
    gd: dict[str, Any] = {**summary.model_dump(), "visibility_mode": vis}
    gd |= {
        "has_redacted_cross_department": red,
        "expected_end_date": exp_end,
        "delay_days": g_delay,
        "blocked_count": stuck_cnt,
    }
    gd["stages"] = stages_out
    gd["works"] = w_out
    gd["relations"], gd["commitments"] = tuple(rels_out), tuple(cmts_out)
    gd["stuck_alerts"] = stuck_alerts
    return GoalDetail(**gd)


def _require_goal_creator(p: Principal) -> None:
    if p.actor_type != ActorKind.USER or p.user_id is None:
        raise cp.CollabForbidden("系统账号不可创建或编辑计划")
    if not (p.is_org_admin or p.managed_department_ids):
        raise cp.CollabForbidden("仅企业管理员或部门经理可创建或编辑计划")


def require_goal_plan_access(
    principal: Principal, session: Session, goal_id: UUID
) -> GoalDetail:
    """Verify principal can view and manage the target plan."""
    _require_goal_creator(principal)
    detail = get_goal_detail(principal, session, goal_id, plan_scope=True)
    if not detail.can_manage:
        raise cp.CollabForbidden("无权操作该计划")
    return detail


def build_staged_draft_source_scope(
    principal: Principal,
    session: Session,
    emp_ids: Collection[str | UUID],
    *,
    turn_scope: Mapping[str, Any] | None = None,
) -> dict[str, JsonValue]:
    """Build persisted source-scope metadata for AI-created draft plans."""
    vis = _setup(principal, session, None)
    ts = turn_scope if isinstance(turn_scope, Mapping) else {}
    depts = {str(d) for d in principal.managed_department_ids}
    if isinstance(ts_depts := ts.get("managed_department_ids"), list):
        depts.update(str(d) for d in ts_depts)
    c_ids = {str(e) for e in emp_ids}
    if isinstance(ts_cids := ts.get("collab_read_employee_ids"), list):
        c_ids.update(str(e) for e in ts_cids)
    open_mode = str(vis) == "open" or ts.get("collab_visibility_mode") == "open"
    out: dict[str, JsonValue] = {
        "is_org_admin": bool(principal.is_org_admin or ts.get("is_org_admin")),
        "managed_department_ids": cast(list[JsonValue], sorted(depts)),
        "collab_visibility_mode": "open" if open_mode else str(vis),
        "collab_read_employee_ids": cast(list[JsonValue], sorted(c_ids)),
        "read_scope_format": "v2",
    }
    raw_r = ts.get("read_employee_ids", ts.get("visible_employee_ids"))
    if isinstance(raw_r, list):
        out["read_employee_ids"] = cast(
            list[JsonValue], sorted({str(e) for e in raw_r})
        )
    return out


def _hidden_spec_employee_ids(
    p: Principal,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    spec: Mapping[str, Any] | None,
) -> bool:
    if not spec:
        return False
    uids: list[UUID] = []
    for k in ("candidate_id", "mentor_employee_id"):
        if isinstance(raw := spec.get(k), str) and (uid := commit_gate._opt_uuid(raw)):
            uids.append(uid)
    if isinstance(arr := spec.get("assignments"), list):
        for it in arr:
            if isinstance(it, Mapping) and isinstance(
                raw := it.get("employee_id"), str
            ):
                if uid := commit_gate._opt_uuid(raw):
                    uids.append(uid)
    if isinstance(arr := spec.get("relations"), list):
        for it in arr:
            if isinstance(it, Mapping):
                for rk in ("source_id", "target_id"):
                    if isinstance(raw := it.get(rk), str) and (
                        uid := commit_gate._opt_uuid(raw)
                    ):
                        uids.append(uid)
    return any(
        (emp := emps.get(u)) is None
        or emp.employment_status != om.EmploymentStatus.ACTIVE
        or not _can(p, vis, emp, False)
        for u in uids
    )


def has_redacted_work_relations(
    principal: Principal, session: Session, goal_id: UUID, work_ids: set[UUID]
) -> bool:
    """Return True if recursive subtree deletion would drop hidden employees or relations."""
    if not work_ids:
        return False
    vis, oid = _setup(principal, session, None), principal.org_id
    CW, CR = cm.CollabWork, cm.CollabRelation
    w_map = {
        w.id: w
        for w in session.exec(
            select(CW).where(CW.org_id == oid, CW.goal_id == goal_id)
        ).all()
    }
    gone = set(work_ids) & set(w_map)
    while extra := {
        k for k, v in w_map.items() if k not in gone and v.parent_work_id in gone
    }:
        gone |= extra
    if not gone:
        return False
    emps = _people(session, oid)[0]
    if any(
        _hidden_spec_employee_ids(principal, vis, emps, w_map[wid].draft_spec)
        for wid in gone
    ):
        return True
    rc = (
        col(CR.source_work_id).in_(gone)
        | col(CR.target_work_id).in_(gone)
        | col(CR.work_id).in_(gone)
    )
    for rel in session.exec(
        select(CR).where(CR.org_id == oid, CR.goal_id == goal_id, rc)
    ).all():
        if rel.relation_kind == cm.RelationKind.WORK_DEPENDENCY:
            continue
        se = emps.get(rel.source_employee_id) if rel.source_employee_id else None
        te = emps.get(rel.target_employee_id) if rel.target_employee_id else None
        if not (_can(principal, vis, se, False) and _can(principal, vis, te, False)):
            return True
    return False


def create_goal(
    principal: Principal,
    session: Session,
    body: GoalCreateInput,
    *,
    org_id: UUID | None = None,
    _goal_id: UUID | None = None,
    _draft_source_scope: dict[str, JsonValue] | None = None,
) -> GoalSummary:
    """Create a manual CollabGoal (context_department_id may be None) and audit it."""
    vis = _setup(principal, session, org_id)
    _require_goal_creator(principal)
    if not (title := body.title.strip()):
        raise HTTPException(status_code=422, detail="协作目标标题不能为空")
    if body.target_end < body.target_start:
        raise HTTPException(status_code=422, detail="结束日期不能早于开始日期")
    oid, D, did = principal.org_id, om.Department, body.context_department_id
    if did is not None:
        if not session.exec(
            select(D).where(D.org_id == oid, D.id == did)
        ).one_or_none():
            raise HTTPException(status_code=404, detail="未找到该部门")
        if not principal.is_org_admin and not manages_department(principal, did):
            raise cp.CollabForbidden("无权在该部门创建计划")
    gk: dict[str, Any] = {"org_id": oid, "title": title, "priority": body.priority}
    gk |= {"description": body.description, "target_start": body.target_start}
    gk |= {"target_end": body.target_end, "status": cm.GoalStatus.DRAFT}
    gk |= {"owner_user_id": principal.user_id, "context_department_id": did}
    gk |= {"origin": body.origin.strip() or "web", "revision": 1}
    gk |= {"rejection_mode": body.rejection_mode}
    if _goal_id is not None:
        gk["id"] = _goal_id
    if _draft_source_scope is not None:
        gk["draft_source_scope"] = _draft_source_scope
    goal = cm.CollabGoal(**gk)
    session.add(goal)
    session.flush()
    det: dict[str, JsonValue] = {"title": goal.title, "origin": goal.origin}
    det["target_start"] = goal.target_start.isoformat()
    det["target_end"] = goal.target_end.isoformat()
    det["context_department_id"] = str(did) if did else None
    record_audit(
        session,
        org_id=oid,
        actor_type=principal.actor_type,
        actor_id=str(principal.user_id),
        action="collab.goal_created",
        target_type="collab_goal",
        target_id=str(goal.id),
        details=det,
    )
    emps, u_map = _people(session, oid)
    return _gsum(goal, principal, vis, u_map, False, emps=emps)[0]


def _merge_preserved_draft_spec(
    ex_spec: Mapping[str, Any] | None,
    incoming: Mapping[str, Any] | None,
    *,
    is_patch: bool = False,
    principal: Principal | None = None,
    vis: cp.VisibilityMode | None = None,
    emps: Mapping[UUID, om.Employee] | None = None,
) -> dict[str, Any] | None:
    def _vis_uid(raw: object) -> bool:
        uid = raw if isinstance(raw, UUID) else _opt_str_uuid(raw)
        if uid is None:
            return False
        if principal is None or vis is None or emps is None:
            return True
        return _can(principal, vis, emps.get(uid), False)

    ex_d = ex_spec or {}
    ex_asgs_list = ex_a if isinstance(ex_a := ex_d.get("assignments"), list) else ()
    cid_ex = _opt_str_uuid(ex_d.get("candidate_id"))
    mid_ex = _opt_str_uuid(ex_d.get("mentor_employee_id"))
    orig_exec_ids = {
        eid
        for eid in (
            cid_ex,
            *(
                _opt_str_uuid(r.get("employee_id"))
                for r in ex_asgs_list
                if isinstance(r, Mapping)
                and str(r.get("role_in_work") or "execution") != "mentor"
            ),
        )
        if eid is not None
    }
    orig_mentor_ids = {
        eid
        for eid in (
            mid_ex,
            *(
                _opt_str_uuid(r.get("employee_id"))
                for r in ex_asgs_list
                if isinstance(r, Mapping)
                and str(r.get("role_in_work") or "execution") == "mentor"
            ),
        )
        if eid is not None
    }
    hidden_exec_ids = {eid for eid in orig_exec_ids if not _vis_uid(eid)}
    hidden_mentor_ids = {eid for eid in orig_mentor_ids if not _vis_uid(eid)}
    hide_cand = bool(hidden_exec_ids)
    hide_mentor = bool(hidden_mentor_ids)
    kept_hid = [
        dict(r)
        for r in ex_asgs_list
        if isinstance(r, Mapping)
        and (
            (
                str(r.get("role_in_work") or "execution") != "mentor"
                and (eid := _opt_str_uuid(r.get("employee_id"))) is not None
                and eid in hidden_exec_ids
            )
            or (
                str(r.get("role_in_work") or "execution") == "mentor"
                and (eid := _opt_str_uuid(r.get("employee_id"))) is not None
                and eid in hidden_mentor_ids
            )
        )
    ]

    if isinstance(incoming, Mapping) and not incoming.get("person_redacted"):
        if (
            hide_cand
            and (inc_cid := _opt_str_uuid(incoming.get("candidate_id"))) is not None
            and inc_cid not in orig_exec_ids
        ):
            raise HTTPException(403, tr("无权查看或排定该计划候选人"))
        if (
            hide_mentor
            and (inc_mid := _opt_str_uuid(incoming.get("mentor_employee_id")))
            is not None
            and inc_mid not in orig_mentor_ids
        ):
            raise HTTPException(403, tr("无权查看或排定该计划候选人"))
        if isinstance(inc_asgs := incoming.get("assignments"), list):
            for r in inc_asgs:
                if not isinstance(r, Mapping) or r.get("person_redacted"):
                    continue
                r_eid = _opt_str_uuid(r.get("employee_id"))
                if r_eid is None:
                    continue
                is_m = str(r.get("role_in_work") or "execution") == "mentor"
                if (not is_m and hide_cand and r_eid not in orig_exec_ids) or (
                    is_m and hide_mentor and r_eid not in orig_mentor_ids
                ):
                    raise HTTPException(403, tr("无权查看或排定该计划候选人"))

    def _hidden_effective_roles(sp: Mapping[str, Any] | None) -> set[tuple[UUID, str]]:
        if not isinstance(sp, Mapping):
            return set()
        rows: list[tuple[UUID, str]] = []
        if isinstance(asgs := sp.get("assignments"), list):
            for r in asgs:
                if (
                    isinstance(r, Mapping)
                    and (eid := _opt_str_uuid(r.get("employee_id"))) is not None
                ):
                    rows.append((eid, str(r.get("role_in_work") or "execution")))
        if (cid := _opt_str_uuid(sp.get("candidate_id"))) is not None:
            rows = [r for r in rows if r[1] != "execution" or r[0] == cid]
            if (cid, "execution") not in rows:
                rows.append((cid, "execution"))
        if (
            sp.get("mentor_checked") is True
            and (mid := _opt_str_uuid(sp.get("mentor_employee_id"))) is not None
            and _norm_mentor_pct(sp.get("mentor_days_per_week")) > 0
        ):
            rows = [r for r in rows if not (r[0] == mid and r[1] == "mentor")]
            rows.append((mid, "mentor"))
        return {r for r in rows if not _vis_uid(r[0])}

    before_hid = _hidden_effective_roles(ex_spec)

    def _finish(res: dict[str, Any] | None) -> dict[str, Any] | None:
        if res is not None:
            res.pop("person_redacted", None)
        if before_hid and not before_hid.issubset(_hidden_effective_roles(res)):
            raise HTTPException(403, tr("无权查看或排定该计划候选人"))
        return res

    def _drop_hidden_role(r: object, drop_red: bool = False) -> bool:
        if not isinstance(r, Mapping):
            return False
        if drop_red and r.get("person_redacted"):
            return True
        is_m = str(r.get("role_in_work") or "execution") == "mentor"
        return (hide_cand and not is_m) or (hide_mentor and is_m)

    if is_patch:
        base: dict[str, Any] = dict(ex_d)
        inc = incoming or {}
        if (
            "candidate_id" in inc
            and "assignments" not in inc
            and not hide_cand
            and isinstance(ex_asgs := base.get("assignments"), list)
        ):
            kept_non_exec = [
                r
                for r in ex_asgs
                if isinstance(r, Mapping)
                and (
                    not _vis_uid(r.get("employee_id"))
                    or str(r.get("role_in_work") or "execution") != "execution"
                )
            ]
            if kept_non_exec:
                base["assignments"] = kept_non_exec
            else:
                base.pop("assignments", None)
        for k, v in inc.items():
            if hide_cand and (k == "candidate" or k.startswith("candidate_")):
                continue
            if hide_mentor and (k == "mentor" or k.startswith("mentor_")):
                continue
            if k == "assignments":
                merged_asgs = list(kept_hid) + (
                    [r for r in v if not _drop_hidden_role(r)]
                    if isinstance(v, list)
                    else []
                )
                if merged_asgs:
                    base["assignments"] = merged_asgs
                else:
                    base.pop("assignments", None)
                continue
            if v is None:
                base.pop(k, None)
            else:
                base[k] = v
        return _finish(base or None)
    if incoming is None and not (hide_cand or hide_mentor):
        return _finish(None)
    out: dict[str, Any] = dict(incoming) if incoming is not None else {}
    if ex_spec:
        if out.get("person_redacted"):
            for id_k, pfx in (
                ("candidate_id", "candidate"),
                ("mentor_employee_id", "mentor"),
            ):
                skip = (
                    id_k == "mentor_employee_id" and out.get("mentor_checked") is False
                )
                if not skip and out.get(id_k) is None and ex_spec.get(id_k) is not None:
                    for k, v in ex_spec.items():
                        if k == pfx or k.startswith(f"{pfx}_"):
                            out[k] = v
        for arr_k in ("assignments", "relations"):
            if (
                isinstance(arr := out.get(arr_k), list)
                and any(
                    isinstance(x, Mapping) and x.get("person_redacted") for x in arr
                )
                and isinstance(ex_arr := ex_spec.get(arr_k), list)
            ):
                out[arr_k] = list(ex_arr)
        if hide_cand and cid_ex is not None and cid_ex in hidden_exec_ids:
            for k, v in ex_d.items():
                if k == "candidate" or k.startswith("candidate_"):
                    out[k] = v
        if hide_mentor and mid_ex is not None and mid_ex in hidden_mentor_ids:
            for k, v in ex_d.items():
                if k == "mentor" or k.startswith("mentor_"):
                    out[k] = v
        if kept_hid:
            cur_a = out.get("assignments")
            vis_tail = (
                [r for r in cur_a if not _drop_hidden_role(r, drop_red=True)]
                if isinstance(cur_a, list)
                else []
            )
            out["assignments"] = list(kept_hid) + vis_tail
    return _finish(out)


def _upsert_node(
    db: Session,
    oid: UUID,
    gid: UUID,
    w_map: dict[UUID, cm.CollabWork],
    item: StageUpsertInput | WorkUpsertInput,
    *,
    principal: Principal | None = None,
    vis: cp.VisibilityMode | None = None,
    emps: Mapping[UUID, om.Employee] | None = None,
) -> cm.CollabWork:
    is_st = isinstance(item, StageUpsertInput)
    if item.window_end < item.window_start or not (ttl := item.title.strip()):
        raise HTTPException(status_code=422, detail="名称或起止日期无效")
    pwid = None if is_st else item.parent_work_id  # type: ignore[union-attr]
    if pwid is not None and pwid not in w_map:
        raise HTTPException(status_code=422, detail="所属阶段不存在")
    ex = w_map.get(item.id) if item.id is not None else None
    if ex is not None and ex.is_stage != is_st:
        raise HTTPException(status_code=422, detail="阶段与工作项类型不可混改")
    data = item.model_dump(exclude={"id"}) | {"title": ttl}
    if not is_st:
        spec_patch = data.pop("draft_spec_patch", None)
        if "draft_spec_patch" in item.model_fields_set and isinstance(
            spec_patch, Mapping
        ):
            data["draft_spec"] = _merge_preserved_draft_spec(
                ex.draft_spec if ex else None,
                spec_patch,
                is_patch=True,
                principal=principal,
                vis=vis,
                emps=emps,
            )
        elif "draft_spec" not in item.model_fields_set:
            data.pop("draft_spec", None)
        else:
            data["draft_spec"] = _merge_preserved_draft_spec(
                ex.draft_spec if ex else None,
                data.get("draft_spec")
                if isinstance(data.get("draft_spec"), Mapping)
                else None,
                principal=principal,
                vis=vis,
                emps=emps,
            )
        if ex is not None and isinstance(item, WorkUpsertInput):
            pct_chg = (
                item.allocation_percent is not None
                and item.allocation_percent != ex.allocation_percent
            )
            win_chg = (
                item.window_start != ex.window_start or item.window_end != ex.window_end
            )
            explicit_asg = (
                "draft_spec" in item.model_fields_set
                and isinstance(item.draft_spec, Mapping)
                and "assignments" in item.draft_spec
            )
            cur_spec = data.get("draft_spec") if "draft_spec" in data else ex.draft_spec
            if (
                (pct_chg or win_chg)
                and not explicit_asg
                and isinstance(cur_spec, Mapping)
                and isinstance(cur_asgs := cur_spec.get("assignments"), list)
            ):
                synced_asgs: list[Any] = []
                asg_dirty = False
                for r in cur_asgs:
                    if (
                        isinstance(r, Mapping)
                        and str(r.get("role_in_work") or "execution") == "execution"
                    ):
                        eid_r = _opt_str_uuid(r.get("employee_id"))
                        vis_ok = (
                            principal is None
                            or vis is None
                            or emps is None
                            or (
                                eid_r is not None
                                and _can(principal, vis, emps.get(eid_r), False)
                            )
                        )
                        if vis_ok:
                            nr = dict(r)
                            if pct_chg and item.allocation_percent is not None:
                                nr["allocation_percent"] = item.allocation_percent
                            if item.window_start != ex.window_start:
                                nr["start_date"] = item.window_start.isoformat()
                            if item.window_end != ex.window_end:
                                nr["end_date"] = item.window_end.isoformat()
                            synced_asgs.append(nr)
                            asg_dirty = True
                            continue
                    synced_asgs.append(r)
                if asg_dirty:
                    data["draft_spec"] = {**cur_spec, "assignments": synced_asgs}
        if "required_capabilities" not in item.model_fields_set:
            data.pop("required_capabilities", None)
        elif data.get("required_capabilities") is None:
            data["required_capabilities"] = []
    if ex is None:
        if item.id is not None and db.get(cm.CollabWork, item.id) is not None:
            raise HTTPException(status_code=409, detail="工作项标识已存在")
        row = cm.CollabWork(
            id=item.id or uuid4(), org_id=oid, goal_id=gid, is_stage=is_st, **data
        )
    else:
        for k, v in data.items():
            setattr(ex, k, v)
        row = ex
    w_map[row.id] = row
    db.add(row)
    return row


def _delete_work_subtree(
    db: Session,
    oid: UUID,
    w_map: dict[UUID, cm.CollabWork],
    del_sids: set[UUID],
    del_wids: set[UUID],
) -> None:
    gone = del_sids | del_wids
    while extra := {
        k for k, v in w_map.items() if k not in gone and v.parent_work_id in gone
    }:
        gone |= extra
    rem = [w_map.pop(i) for i in gone if i in w_map]
    if not rem:
        return
    gone_ids = {w.id for w in rem}
    for w in w_map.values():
        if w.parent_work_id in gone_ids:
            w.parent_work_id = None
            db.add(w)
    for w in rem:
        w.parent_work_id = None
        db.add(w)
    CC, CR = cm.CollabCommitment, cm.CollabRelation
    if (
        db.exec(
            select(CC.id)
            .where(CC.org_id == oid, col(CC.work_id).in_(gone_ids))
            .limit(1)
        ).first()
        is not None
    ):
        raise HTTPException(
            status_code=409,
            detail="该计划已存在正式提交或协作承诺，不可作为草稿直接修改或删除",
        )
    rc = (
        col(CR.source_work_id).in_(gone_ids)
        | col(CR.target_work_id).in_(gone_ids)
        | col(CR.work_id).in_(gone_ids)
    )
    for rel_row in db.exec(select(CR).where(CR.org_id == oid, rc)).all():
        db.delete(rel_row)
    db.flush()
    for w in rem:
        db.delete(w)
    db.flush()


def _validate_work_tree(w_map: Mapping[UUID, cm.CollabWork]) -> None:
    for w in w_map.values():
        if w.is_stage and w.parent_work_id is not None:
            raise HTTPException(status_code=422, detail="阶段不能挂载在其他工作项下")
        cur, seen = w.parent_work_id, {w.id}
        while cur is not None:
            if cur in seen:
                raise HTTPException(status_code=422, detail="工作项层级存在循环引用")
            if cur not in w_map:
                raise HTTPException(status_code=422, detail="所属父工作项或阶段不存在")
            seen.add(cur)
            cur = w_map[cur].parent_work_id


def _has_pending_goal_patch(session: Session, oid: UUID, goal_id: UUID) -> bool:
    return (
        session.exec(
            select(cm.CollabPatch.id).where(
                cm.CollabPatch.org_id == oid,
                cm.CollabPatch.goal_id == goal_id,
                cm.CollabPatch.status == cm.PatchStatus.PENDING,
            )
        ).first()
        is not None
    )


def update_goal(
    principal: Principal,
    session: Session,
    goal_id: UUID,
    body: GoalPatchInput,
    *,
    org_id: UUID | None = None,
) -> GoalDetail:
    """Update a draft CollabGoal, stages, child works, and draft_spec."""
    vis = _setup(principal, session, org_id)
    _require_goal_creator(principal)
    oid, CG, CW = principal.org_id, cm.CollabGoal, cm.CollabWork
    gq = select(CG).where(CG.org_id == oid, CG.id == goal_id).with_for_update()
    if (goal := session.exec(gq).one_or_none()) is None:
        raise commit_gate.CollabNotFound()
    emps, u_map = _people(session, oid)
    if not _can_edit_goal_target(principal, goal, vis, emps, u_map):
        raise cp.CollabForbidden("无权修改该计划")
    if goal.status != cm.GoalStatus.DRAFT:
        raise HTTPException(status_code=409, detail="仅草稿计划支持直接编辑")
    if graph_store.has_published_records(session, oid, goal_id):
        raise HTTPException(
            status_code=409,
            detail="该计划已存在正式提交或协作承诺，不可作为草稿直接修改或删除",
        )
    if _has_pending_goal_patch(session, oid, goal_id):
        raise HTTPException(
            status_code=409,
            detail="当前存在待确认的邀请，暂不可直接修改或删除草稿计划",
        )
    if body.expected_revision is not None and goal.revision != body.expected_revision:
        raise HTTPException(status_code=409, detail="计划已被其他人更新，请刷新后重试")
    if body.title is not None:
        if not (t := body.title.strip()):
            raise HTTPException(status_code=422, detail="计划名称不能为空")
        goal.title = t
    for f in ("description", "rejection_mode"):
        if (v := getattr(body, f)) is not None:
            setattr(goal, f, v)
    ps, pe = body.target_start or goal.target_start, body.target_end or goal.target_end
    if pe < ps:
        raise HTTPException(status_code=422, detail="结束日期不能早于开始日期")
    wq = select(CW).where(CW.org_id == oid, CW.goal_id == goal_id).with_for_update()
    w_map = {w.id: w for w in session.exec(wq).all()}
    del_sids, del_wids = set(body.delete_stage_ids), set(body.delete_work_ids)
    gone_ids = del_sids | del_wids
    if gone_ids:
        if any((s := w_map.get(i)) is not None and not s.is_stage for i in del_sids):
            raise HTTPException(status_code=422, detail="指定删除的阶段标识无效")
        if any((w := w_map.get(i)) is not None and w.is_stage for i in del_wids):
            raise HTTPException(
                status_code=422, detail="请使用 delete_stage_ids 删除阶段"
            )
        detached = False
        for uw in body.upsert_works:
            if (
                uw.id is not None
                and uw.id not in gone_ids
                and uw.parent_work_id not in gone_ids
                and uw.parent_work_id != uw.id
                and (ex_w := w_map.get(uw.id)) is not None
                and ex_w.parent_work_id != uw.parent_work_id
            ):
                # Detach moved works temporarily before subtree delete; _upsert_node sets final parent.
                ex_w.parent_work_id = None
                session.add(ex_w)
                detached = True
        if detached:
            session.flush()
        if has_redacted_work_relations(principal, session, goal_id, gone_ids):
            raise HTTPException(
                409, "所选阶段或工作下存在受限跨部门排人或协作关系，不可在此删除"
            )
    _delete_work_subtree(session, oid, w_map, del_sids, del_wids)
    nodes: Sequence[StageUpsertInput | WorkUpsertInput] = [
        *body.upsert_stages,
        *body.upsert_works,
    ]
    spec_rows: list[cm.CollabWork] = []
    with session.no_autoflush:
        for item in nodes:
            row = _upsert_node(
                session,
                oid,
                goal_id,
                w_map,
                item,
                principal=principal,
                vis=vis,
                emps=emps,
            )
            if (
                isinstance(item, WorkUpsertInput)
                and (
                    "draft_spec" in item.model_fields_set
                    or "draft_spec_patch" in item.model_fields_set
                )
                and row.draft_spec is not None
            ):
                spec_rows.append(row)
        _validate_work_tree(w_map)
    if body.upsert_relations:
        CR = cm.CollabRelation
        ex_rids = {
            r.id
            for r in session.exec(
                select(CR).where(CR.org_id == oid, CR.goal_id == goal_id)
            ).all()
        }
        for ur in body.upsert_relations:
            if ur.id in ex_rids:
                continue
            if ur.relation_kind == cm.RelationKind.WORK_DEPENDENCY:
                if (
                    ur.source_work_id not in w_map
                    or ur.target_work_id not in w_map
                    or ur.source_work_id == ur.target_work_id
                    or ur.dependency_kind is None
                    or ur.work_id is not None
                    or ur.source_employee_id is not None
                    or ur.target_employee_id is not None
                    or ur.collaboration_kind is not None
                ):
                    raise HTTPException(status_code=422, detail="工作依赖关系字段无效")
            else:
                if (
                    ur.work_id not in w_map
                    or ur.source_work_id is not None
                    or ur.target_work_id is not None
                    or ur.dependency_kind is not None
                    or ur.collaboration_kind is None
                    or ur.source_employee_id is None
                    or ur.target_employee_id is None
                    or ur.source_employee_id == ur.target_employee_id
                ):
                    raise HTTPException(status_code=422, detail="人员协作关系字段无效")
                se = emps.get(ur.source_employee_id)
                te = emps.get(ur.target_employee_id)
                if (
                    se is None
                    or te is None
                    or se.employment_status != om.EmploymentStatus.ACTIVE
                    or te.employment_status != om.EmploymentStatus.ACTIVE
                    or not _can(principal, vis, se, False)
                    or not _can(principal, vis, te, False)
                ):
                    raise cp.CollabForbidden("无权关联不可见或非在职成员关系")
            session.add(CR(org_id=oid, goal_id=goal_id, **ur.model_dump()))
    if new_ids := {w.id for w in w_map.values() if w in session.new}:
        if deferred := [
            (w, w.parent_work_id) for w in w_map.values() if w.parent_work_id in new_ids
        ]:
            # Insert newly created parent stages/works before linking child rows to them.
            for w, _ in deferred:
                w.parent_work_id = None
            session.flush()
            for w, pid in deferred:
                w.parent_work_id = pid
    if spec_rows:
        _sync_draft_mentors(principal, session, vis, emps, w_map, spec_rows)
    stages = [s for s in w_map.values() if s.is_stage]
    bad = [
        {
            "stage_id": str(s.id),
            "stage_title": s.title,
            "window_start": str(s.window_start),
            "window_end": str(s.window_end),
        }
        for s in stages
        if s.window_start < ps or s.window_end > pe
    ]
    if bad and not body.extend_project_dates:
        raise HTTPException(
            422,
            {
                "code": "stage_window_out_of_bounds",
                "message": "阶段起止日期超出项目起止范围",
                "violations": bad,
            },
        )
    if bad:
        ps, pe = (
            min(ps, *(s.window_start for s in stages)),
            max(pe, *(s.window_end for s in stages)),
        )
    goal.target_start, goal.target_end, goal.revision = ps, pe, goal.revision + 1
    session.add(goal)
    session.flush()
    det: dict[str, JsonValue] = {"title": goal.title, "revision": goal.revision}
    record_audit(
        session,
        org_id=oid,
        actor_type=principal.actor_type,
        actor_id=str(principal.user_id),
        action="collab.goal_updated",
        target_type="collab_goal",
        target_id=str(goal_id),
        details=det,
    )
    return get_goal_detail(principal, session, goal_id)


def draft_card_lock(db: Session, oid: UUID, card_id: UUID) -> None:
    if db.get_bind().dialect.name != "postgresql":
        return
    lk = int.from_bytes(
        sha256(f"dc-card:{oid}:{card_id}".encode()).digest()[:8], "big", signed=True
    )
    db.execute(sa.text("SELECT pg_advisory_xact_lock(:k)"), {"k": lk})


def find_materialized_draft_goal_id(
    principal: Principal, session: Session, card_id: UUID
) -> UUID | None:
    vis = _setup(principal, session, None)
    oid = principal.org_id
    det_gid = bot_draft_goal_id(oid, card_id)
    ex = session.exec(
        select(cm.CollabGoal).where(
            cm.CollabGoal.org_id == oid, cm.CollabGoal.id == det_gid
        )
    ).one_or_none()
    if ex is None:
        return None
    emps, u_map = _people(session, oid)
    if not _can_edit_goal_target(principal, ex, vis, emps, u_map):
        raise cp.CollabForbidden("无权访问该草稿计划")
    return det_gid


def _build_draft_source_scope(
    vis: cp.VisibilityMode, src: Mapping[str, Any] | None, dec: sc.GraphPatch
) -> dict[str, JsonValue]:
    ks = (
        "collab_visibility_mode collab_read_employee_ids read_employee_ids "
        "visible_employee_ids managed_department_ids is_org_admin "
        "legacy_sensitive read_scope_format"
    ).split()
    out: dict[str, JsonValue] = (
        {k: cast(JsonValue, src[k]) for k in ks if k in src}
        if isinstance(src, Mapping)
        else {}
    )
    out.setdefault("collab_visibility_mode", str(vis))
    raw_c = out.get("collab_read_employee_ids")
    cids = [str(x) for x in raw_c] if isinstance(raw_c, list) else []
    for op in dec.ops:
        if isinstance(op, sc.UpsertCommitment) and op.commitment.person_id not in cids:
            cids.append(op.commitment.person_id)
        elif (
            isinstance(op, sc.AddRelation)
            and op.relation.relation_type != "work_dependency"
        ):
            for rid in (op.relation.source_id, op.relation.target_id):
                if rid and rid not in cids:
                    cids.append(rid)
    if cids or "collab_read_employee_ids" in out:
        out["collab_read_employee_ids"] = cast(list[JsonValue], cids)
    return out


def materialize_bot_draft(
    principal: Principal,
    session: Session,
    card_id: UUID,
    card: Mapping[str, Any],
    draft_pl: Mapping[str, Any] | None = None,
    *,
    source_scope: Mapping[str, Any] | None = None,
) -> GoalSummary:
    """Materialize an unsubmitted bot draft card into a DRAFT CollabGoal."""
    vis = _setup(principal, session, None)
    _require_goal_creator(principal)
    oid, CG, CW, CP = principal.org_id, cm.CollabGoal, cm.CollabWork, cm.CollabPatch
    draft_card_lock(session, oid, card_id)
    single, group = resolve_draft_card_request(principal, session, card, draft_pl)
    tgid, ng, ops = single[:3] if single else (None, None, [])
    if group is not None:
        if len(group.members) > 1:
            raise HTTPException(
                status_code=422,
                detail="一起调整的方案请通过原确认入口提交，暂不支持拆开处理",
            )
        m = group.members[0]
        tgid, ng, ops = m.goal_id, m.new_goal, m.ops
    fgid = uuid5(NAMESPACE_URL, f"orgpace-draft-card-group:{oid}:{card_id}")
    fpid = commit_gate._draft_card_patch_uuid(oid, card_id)
    emps, u_map = _people(session, oid)
    for p_row in session.exec(
        select(CP).where(
            CP.org_id == oid, (CP.id == fpid) | (CP.patch_group_id == fgid)
        )
    ).all():
        if p_row.status == cm.PatchStatus.COMMITTED and p_row.goal_id is not None:
            ex_g = session.exec(
                select(CG).where(CG.org_id == oid, CG.id == p_row.goal_id)
            ).one_or_none()
            if ex_g is not None:
                if not _can_edit_goal_target(principal, ex_g, vis, emps, u_map):
                    raise cp.CollabForbidden("无权访问该草稿计划")
                return _gsum(ex_g, principal, vis, u_map, False, emps=emps)[0]
        if p_row.status in (cm.PatchStatus.PENDING, cm.PatchStatus.COMMITTED):
            raise commit_gate.PatchConflict(
                "Draft card patch has already been finalized"
            )
    det_gid = bot_draft_goal_id(oid, card_id)
    if (lk := det_gid if ng is not None else tgid) is None:
        raise commit_gate.CollabNotFound("未找到可物化的新建计划草稿")
    ex = session.exec(select(CG).where(CG.org_id == oid, CG.id == lk)).one_or_none()
    if ex is not None:
        if not _can_edit_goal_target(principal, ex, vis, emps, u_map):
            raise cp.CollabForbidden("无权访问该草稿计划")
        s = _gsum(ex, principal, vis, u_map, False, emps=emps)[0]
        return (
            s.model_copy(update={"is_bot_draft": True, "draft_card_id": card_id})
            if ng
            else s
        )
    if ng is None:
        raise commit_gate.CollabNotFound()
    dec = patch_codec.decode_patch(ops)
    res = create_goal(
        principal,
        session,
        GoalCreateInput(**ng.model_dump(), origin="bot"),
        _goal_id=det_gid,
        _draft_source_scope=_build_draft_source_scope(vis, source_scope, dec),
    )
    aw: dict[str, list[dict[str, JsonValue]]] = defaultdict(list)
    ar: dict[str, list[dict[str, JsonValue]]] = defaultdict(list)
    wmap = {
        o.work.work_id: commit_gate._opt_uuid(o.work.work_id) or uuid4()
        for o in dec.ops
        if isinstance(o, sc.AddWork)
    }
    w_deps: list[Any] = []
    for op in dec.ops:
        if isinstance(op, sc.UpsertCommitment):
            c = op.commitment
            cuid = commit_gate._opt_uuid(c.person_id) if c.person_id else None
            emp_c = emps.get(cuid) if cuid is not None else None
            entry: dict[str, JsonValue] = {
                "employee_id": c.person_id,
                "allocation_percent": c.allocation_percent,
                "start_date": str(c.start_date),
                "end_date": str(c.end_date),
                "role_in_work": c.role_in_work,
            }
            if emp_c is not None:
                entry["employee_name"] = emp_c.display_name
            aw[c.work_id].append(entry)
        elif isinstance(op, sc.AddRelation):
            r = op.relation
            if r.relation_type == "work_dependency":
                w_deps.append(r)
            elif rwid := r.work_id:
                ar[rwid].append(
                    {
                        "relation_type": r.relation_type,
                        "kind": r.kind,
                        "source_id": r.source_id,
                        "target_id": r.target_id,
                    }
                )
        elif not isinstance(op, sc.AddWork):
            raise HTTPException(
                status_code=422,
                detail=tr(
                    "新建草稿物化暂不支持操作: {op_name}",
                    op_name=type(op).__name__,
                ),
            )
    for idx, op in enumerate(dec.ops):
        if isinstance(op, sc.AddWork):
            w = op.work
            spec: dict[str, JsonValue] = {
                k: cast(list[JsonValue], v)
                for k, v in (
                    ("assignments", aw.get(w.work_id)),
                    ("relations", ar.get(w.work_id)),
                )
                if v
            }
            session.add(
                CW(
                    id=wmap[w.work_id],
                    org_id=oid,
                    goal_id=det_gid,
                    sort_order=idx,
                    title=w.title,
                    deliverable=w.deliverable,
                    window_start=w.window_start,
                    window_end=w.window_end,
                    headcount=w.headcount,
                    allocation_percent=w.allocation_percent,
                    parent_work_id=wmap.get(w.parent_work_id)
                    if w.parent_work_id
                    else None,
                    work_kind=cm.WorkKind(str(w.work_kind)),
                    required_capabilities=[
                        cast(dict[str, JsonValue], asdict(k))
                        for k in w.required_capabilities
                    ],
                    draft_spec=spec or None,
                )
            )
    session.flush()
    for r in w_deps:
        if (sw := wmap.get(r.source_id)) and (tw := wmap.get(r.target_id)):
            session.add(
                cm.CollabRelation(
                    org_id=oid,
                    goal_id=det_gid,
                    relation_kind=cm.RelationKind.WORK_DEPENDENCY,
                    source_work_id=sw,
                    target_work_id=tw,
                    dependency_kind=cm.DependencyKind(r.kind),
                )
            )
    session.flush()
    return res.model_copy(update={"is_bot_draft": True, "draft_card_id": card_id})


_SAFE_OPS = frozenset(
    "add_work remove_work shift_work_window remove_relation remove_commitment".split()
)


def _work_titles(db: Session, oid: UUID, gids: Collection[UUID]) -> dict[str, str]:
    if not gids:
        return {}
    CW = cm.CollabWork
    q = select(CW.id, CW.title).where(CW.org_id == oid, col(CW.goal_id).in_(list(gids)))
    return {str(wid): title for wid, title in db.exec(q).all()}


def _stage_titles_map(
    db: Session, oid: UUID, goals: Mapping[UUID, cm.CollabGoal]
) -> tuple[dict[str, str], dict[str, str]]:
    if not goals:
        return {}, {}
    CW = cm.CollabWork
    rows = db.exec(
        select(CW)
        .where(CW.org_id == oid, col(CW.goal_id).in_(list(goals)))
        .order_by(col(CW.sort_order), col(CW.id))
    ).all()
    w_titles = {str(w.id): w.title for w in rows}
    by_g: dict[UUID, list[cm.CollabWork]] = defaultdict(list)
    for w in rows:
        by_g[w.goal_id].append(w)
    s_titles = {
        k: st.title
        for gid, g in goals.items()
        for st in _project_stages(g, by_g.get(gid, ()))
        for k in ([str(st.id)] if st.id is not None else [])
        + [str(wid) for wid in st.work_ids]
    }
    return w_titles, s_titles


def _visible_stage_titles(
    ops_out: Sequence[Mapping[str, JsonValue]],
    all_stage_titles: Mapping[str, str] | None,
) -> dict[str, str]:
    if not all_stage_titles:
        return {}
    wids: set[str] = set()

    def _add(m: object) -> None:
        if isinstance(m, Mapping) and not m.get("person_redacted"):
            wids.update(
                v
                for k in ("work_id", "id", "parent_work_id", "source_work_id")
                if isinstance(v := m.get(k), str)
            )

    for op in ops_out:
        if op.get("redacted"):
            continue
        _add(op)
        if isinstance(sw := op.get("source_work_ids"), list):
            wids.update(x for x in sw if isinstance(x, str))
        for k in ("work", "merged_work", "commitment"):
            _add(op.get(k))
        for k in ("new_commitments", "new_works"):
            if isinstance(arr := op.get(k), list):
                for row in arr:
                    _add(row)
    return {k: all_stage_titles[k] for k in wids if k in all_stage_titles}


_COMM_FIELDS = frozenset(
    {
        "commitment_id",
        "person_id",
        "work_id",
        "allocation_percent",
        "start_date",
        "end_date",
        "role_in_work",
        "work_title",
    }
)
_WORK_DEP_FIELDS = frozenset(
    {
        "relation_id",
        "relation_type",
        "source_id",
        "target_id",
        "kind",
        "work_id",
        "work_title",
        "source_work_title",
        "target_work_title",
    }
)


def _redact_ops(
    raw_ops: Sequence[Mapping[str, JsonValue]],
    p: Principal,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    gp: bool,
    prop_uid: UUID | None = None,
    work_titles: Mapping[str, str] | None = None,
) -> tuple[tuple[dict[str, JsonValue], ...], bool]:
    priv = vis == cp.VisibilityMode.OPEN or p.is_org_admin or gp
    red, sc_s, sr_s, sf_s = False, set[str](), set[Any](), set[tuple[str, str]]()
    wt = work_titles or {}

    def _ve(v: object) -> om.Employee | None:
        eid = commit_gate._opt_uuid(v) if isinstance(v, str) else None
        e = emps.get(eid) if eid is not None else None
        return e if e is not None and _can(p, vis, e, gp) else None

    def _wt(d: dict[str, Any], wid: object, fk: str = "work_title") -> None:
        if isinstance(wid, str) and (t := wt.get(wid)):
            d[fk] = t

    def _mc(raw: object, sw: set[str]) -> tuple[Any, bool]:
        nonlocal red
        if not isinstance(raw, Mapping):
            return raw, True
        if (e := _ve(raw.get("person_id"))) is not None:
            d = {str(k): v for k, v in raw.items() if k in _COMM_FIELDS}
            d["person_name"] = e.display_name
            _wt(d, d.get("work_id"))
            return d, True
        red, wid = True, raw.get("work_id")
        if (wk := str(wid or "")) in sw:
            return None, False
        sw.add(wk)
        d = {"work_id": wid, "person_id": _RED, "person_redacted": True}
        _wt(d, wid)
        return d, True

    def _mr(raw: object, sr: set[Any]) -> tuple[Any, bool]:
        nonlocal red
        if not isinstance(raw, Mapping):
            return raw, True
        rt = raw.get("relation_type")
        if rt == "work_dependency":
            d = {str(k): v for k, v in raw.items() if k in _WORK_DEP_FIELDS}
            _wt(d, d.get("source_id"), "source_work_title")
            _wt(d, d.get("target_id"), "target_work_title")
            return d, True
        if rt != "person_collaboration":
            return raw, True
        se, te = _ve(raw.get("source_id")), _ve(raw.get("target_id"))
        if se and te:
            s, t = raw.get("source_id"), raw.get("target_id")
        else:
            red, g = True, raw.get
            s, t = (g("source_id") if se else _RED), (g("target_id") if te else _RED)
            rk = (str(g("work_id") or ""), str(s), str(t), str(g("kind") or ""))
            if rk in sr:
                return None, False
            sr.add(rk)
        d = {str(k): raw[k] for k in ("relation_type", "work_id", "kind") if k in raw}
        if se and te and "relation_id" in raw:
            d["relation_id"] = raw["relation_id"]
        d["source_id"], d["target_id"] = s, t
        if not (se and te):
            d["person_redacted"] = True
        _wt(d, d.get("work_id"))
        for e, fn_ in ((se, "source_person_name"), (te, "target_person_name")):
            if e:
                d[fn_] = e.display_name
        return d, True

    out: list[dict[str, JsonValue]] = []
    smap: dict[Any, tuple[str, Any, set[Any]]] = {
        "upsert_commitment": ("commitment", _mc, sc_s),
        "add_relation": ("relation", _mr, sr_s),
    }
    for item in raw_ops:
        op, k = dict(item), item.get("op")
        if k in smap:
            fk, fn, ss = smap[k]
            v, kp = fn(op.get(fk), ss)
            if not kp:
                continue
            op[fk] = cast(JsonValue, v)
        elif k in {"split_work", "merge_works"}:
            if k == "split_work":
                _wt(op, op.get("source_work_id"))
            elif isinstance(sw := op.get("source_work_ids"), list) and wt:
                if ts := [wt[w] for w in sw if isinstance(w, str) and w in wt]:
                    op["source_work_titles"] = cast(JsonValue, ts)
            for fk, fn in (("new_commitments", _mc), ("new_relations", _mr)):
                if isinstance(arr := op.get(fk), list):
                    sn: set[Any] = set()
                    kept = [v for x in arr for v, kp in [fn(x, sn)] if kp]
                    op[fk] = cast(JsonValue, kept)
        elif k in {"remove_work", "shift_work_window"}:
            _wt(op, op.get("work_id"))
        elif k == "inject_rt_feedback":
            wid = op.get("work_id")
            if (pid := op.get("person_id")) is not None:
                if (emp := _ve(pid)) is None:
                    red = True
                    if (fkk := (str(op.get("kind") or ""), str(wid or ""))) in sf_s:
                        continue
                    sf_s.add(fkk)
                    wk = {} if wid is None else {"work_id": wid}
                    op = {"op": k, "kind": op.get("kind"), "person_id": _RED, **wk}
                    op["person_redacted"] = True
                else:
                    op["person_name"] = emp.display_name
            else:
                op.pop("person_name", None)
            _wt(op, wid)
        elif k == "patch_meta":
            el = item.get("allow_elastic")
            em: dict[str, JsonValue] = {"allow_elastic": el} if type(el) is bool else {}
            if priv or p.user_id == prop_uid:
                if isinstance(nt := item.get("note"), str):
                    em["note"] = nt
            elif "note" in item:
                red, em["note_redacted"] = True, True
            op = {"op": "patch_meta", **em}
        elif not priv and k != "patch_meta" and k not in _SAFE_OPS:
            red, op = True, {"op": str(k), "redacted": True}
        out.append(op)
    return tuple(out), red


def _resolve_approval_plan(
    db: Session,
    oid: UUID,
    patch: cm.CollabPatch,
    goal: cm.CollabGoal | None,
    now: datetime,
    *,
    group_idx: int | None = None,
) -> tuple[cp.ApprovalPlan, set[tuple[str, UUID | None]]] | None:
    """Resolve (plan, done) once; shared by pending-role check and full chain projection.

    Independent of hold expiry: `required_approvals` stays populated for PENDING
    rows even once the hold has expired (expiry only gates `my_pending_roles`).
    """
    try:
        dec = patch_codec.decode_patch(patch.ops)
        patch_codec.validate_patch_scope(goal.id if goal is not None else None, dec)
        _, plan, _, done, _ = commit_gate._approval_state(
            db, oid, goal, patch, dec, now, group_idx=group_idx
        )
    except (
        patch_codec.PatchInvalid,
        sc.PatchError,
        ValueError,
        cp.CollabForbidden,
        commit_gate.PatchConflict,
    ):
        return None
    return plan, done


def _pending_roles_for(
    p: Principal,
    db: Session,
    patch: cm.CollabPatch,
    goal: cm.CollabGoal | None,
    apps: Sequence[cm.CollabPatchApproval],
    now: datetime,
    *,
    group_idx: int | None = None,
    resolved: tuple[cp.ApprovalPlan, set[tuple[str, UUID | None]]] | None = None,
) -> tuple[cm.ApprovalRole, ...]:
    if (
        patch.status != cm.PatchStatus.PENDING
        or p.actor_type != ActorKind.USER
        or p.user_id is None
        or patch.proposed_by_user_id == p.user_id
    ):
        return ()
    if patch.hold_expires_at and commit_gate._utc(patch.hold_expires_at) <= now:
        return ()
    if any(a.decision == cm.ApprovalDecision.REJECTED for a in apps):
        return ()
    oid, uid = p.org_id, patch.proposed_by_user_id
    st = resolved or _resolve_approval_plan(
        db, oid, patch, goal, now, group_idx=group_idx
    )
    if st is None:
        return ()
    plan, done = st
    roles: set[cm.ApprovalRole] = set()
    for req in plan.required_approvals:
        if commit_gate._rk(req) in done:
            continue
        try:
            cp.ApprovalPolicy.verify_approver(
                db, p, req, org_id=oid, proposed_by_user_id=uid
            )
        except cp.CollabForbidden:
            continue
        roles.add(cm.ApprovalRole(req.approval_role.value))
    sc_role = cm.ApprovalRole.SELF_CONSENT
    return tuple(sorted(roles, key=lambda r: (r != sc_role, r.value)))


def _acting_managers(
    db: Session,
    p: Principal,
    roles: tuple[cm.ApprovalRole, ...],
    resolved: tuple[cp.ApprovalPlan, set[tuple[str, UUID | None]]] | None,
) -> set[UUID]:
    """Original managers the viewer represents on still-open delegated approvals.

    Uses the routing result the write path audits, so the badge and the audit
    trail name the same manager even when several managers share a duty.
    """
    if resolved is None or cm.ApprovalRole.MANAGER_OF_PERSON not in roles:
        return set()
    plan, done = resolved
    if not any(
        commit_gate._rk(req) not in done
        and p.user_id in req.delegated_user_ids
        and p.user_id not in req.eligible_user_ids
        for req in plan.required_approvals
    ):
        return set()
    return {
        m
        for m in commit_gate.represented_managers(db, p, plan, done).values()
        if m is not None and m != p.user_id
    }


def _acting_for_name(
    p: Principal,
    managers: set[UUID],
    vis: cp.VisibilityMode,
    u_map: Mapping[UUID, om.Employee | None],
    gp: bool,
) -> str | None:
    """Name the manager a hierarchy delegate acts for (read-only, no manual delegation)."""
    return _vis_u(p, vis, min(managers, key=str), u_map, gp)[1] if managers else None


def _full_required_approvals(
    plan: cp.ApprovalPlan,
    done: set[tuple[str, UUID | None]],
    apps: Sequence[cm.CollabPatchApproval],
    p: Principal,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    gp: bool,
    *,
    is_group: bool,
) -> tuple[PatchRequiredApprovalOut, ...]:
    """Project the complete required-approval chain regardless of viewer's own role."""
    by_key = {(a.approval_role.value, a.subject_employee_id): a for a in apps}
    order = {cm.ApprovalRole.GOAL_OWNER: 0, cm.ApprovalRole.MANAGER_OF_PERSON: 1}
    out: list[PatchRequiredApprovalOut] = []
    seen: set[tuple[cm.ApprovalRole, str, bool]] = set()
    for req in plan.required_approvals:
        role = cm.ApprovalRole(req.approval_role.value)
        sid = req.subject_employee_id
        semp = emps.get(sid) if sid is not None else None
        sok = sid is None or _can(p, vis, semp, gp)
        rk_in_done = commit_gate._rk(req) in done
        a = by_key.get((req.approval_role.value, sid))
        if rk_in_done and a is not None and a.decision == cm.ApprovalDecision.APPROVED:
            rad = _project_approval_decision(a, p, vis, is_group=is_group)
            decision, reason, red = rad.decision, rad.reason, rad.is_redacted
        elif rk_in_done:
            decision, reason, red = "approved", None, False
        elif a is not None and a.decision == cm.ApprovalDecision.REJECTED:
            rad = _project_approval_decision(a, p, vis, is_group=is_group)
            decision, reason, red = rad.decision, rad.reason, rad.is_redacted
        else:
            # Either no approval recorded yet, or a recorded APPROVED row whose
            # approver has since lost eligibility (revalidated out of `done`):
            # surface as pending and drop the stale reason.
            decision, reason, red = "pending", None, False
        red = red or not sok
        if red:
            if (k := (role, decision, True)) in seen:
                continue
            seen.add(k)
        out.append(
            PatchRequiredApprovalOut(
                approval_role=role,
                subject_employee_id=None if red else sid,
                subject_employee_name=None if red or not semp else semp.display_name,
                decision=cast(Any, decision),
                reason=None if red else reason,
                is_redacted=red,
            )
        )
    return tuple(
        sorted(
            out,
            key=lambda ra: (
                order.get(ra.approval_role, 2),
                ra.is_redacted,
                ra.subject_employee_name or "",
                str(ra.subject_employee_id),
            ),
        )
    )


def _project_approval_decision(
    a: cm.CollabPatchApproval,
    p: Principal,
    vis: cp.VisibilityMode,
    *,
    is_group: bool,
) -> cp.RedactedApprovalDecision:
    VP, SC = cp.VisibilityPolicy, cm.ApprovalRole.SELF_CONSENT
    sid = a.subject_employee_id
    if is_group and a.decision == cm.ApprovalDecision.REJECTED:
        is_rej = p.user_id == a.approver_user_id or (
            a.approval_role == SC and sid is not None and p.employee_id == sid
        )
        return (
            cp.RedactedApprovalDecision(decision=a.decision.value, reason=a.reason)
            if is_rej
            else cp.RedactedApprovalDecision(decision="not_reached", is_redacted=True)
        )
    if a.approval_role == SC and sid is None and a.decision == "rejected":
        return cp.RedactedApprovalDecision(decision="not_reached", is_redacted=True)
    return VP.redact_rejection_for_viewer(
        p,
        subject_employee_id=sid or UUID(int=0),
        approval_role=a.approval_role.value,
        decision=a.decision.value,
        reason=a.reason,
        org_id=p.org_id,
        mode=vis,
    )


def _neutral_fail_reason(patch: cm.CollabPatch, r_rej: bool, v_rej: bool) -> str | None:
    keep = not (r_rej and not v_rej and patch.fail_reason not in (None, "expired"))
    return patch.fail_reason if keep else "not_reached"


def _serialize_patch(
    patch: cm.CollabPatch,
    g_title: str,
    apps: Sequence[cm.CollabPatchApproval],
    p: Principal,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    u_map: Mapping[UUID, om.Employee | None],
    gp: bool,
    my_pending_roles: tuple[cm.ApprovalRole, ...] = (),
    work_titles: Mapping[str, str] | None = None,
    stage_titles: Mapping[str, str] | None = None,
    new_goal: commit_gate.NewGoalDraftInput | None = None,
    group_members: tuple[PatchGroupMemberSummary, ...] = (),
    required_approvals: tuple[PatchRequiredApprovalOut, ...] = (),
) -> PatchOut:
    pu = patch.proposed_by_user_id
    p_uid, p_name, p_red = _vis_u(p, vis, pu, u_map, gp)
    ops_out, ops_red = _redact_ops(patch.ops, p, vis, emps, gp, pu, work_titles)
    vis_stage_titles = _visible_stage_titles(ops_out, stage_titles)
    red, out, r_rej, v_rej = p_red or ops_red, [], False, False
    seen_ra: set[tuple[cm.ApprovalRole, str, bool]] = set()
    is_group = patch.patch_group_id is not None
    for a in apps:
        semp = emps.get(sid) if (sid := a.subject_employee_id) is not None else None
        sok = sid is None or _can(p, vis, semp, gp)
        auid, _, ured = _vis_u(p, vis, a.approver_user_id, u_map, gp)
        red = red or (not sok) or ured
        rad = _project_approval_decision(a, p, vis, is_group=is_group)
        r_rej = r_rej or rad.is_redacted
        v_rej = v_rej or (not rad.is_redacted and rad.decision == "rejected")
        ak: dict[str, Any] = {"approval_role": a.approval_role, "reason": rad.reason}
        ak |= {"decision": rad.decision, "is_redacted": rad.is_redacted}
        if rad.is_redacted or not sok or auid is None:
            if (ak_k := (a.approval_role, rad.decision, rad.is_redacted)) in seen_ra:
                continue
            seen_ra.add(ak_k)
        else:
            ak |= {"id": a.id, "via": a.via, "approver_user_id": auid}
            ak["subject_employee_id"] = sid
            ak["subject_employee_name"] = semp.display_name if semp else None
        out.append(PatchApprovalOut(**ak))
    fr = _neutral_fail_reason(patch, r_rej, v_rej)
    red = red or any(ra.is_redacted for ra in required_approvals)
    props = {
        "goal_title": g_title,
        "new_goal": new_goal,
        "fail_reason": fr,
        "ops": ops_out,
        "stage_titles": vis_stage_titles,
        "allow_elastic": patch_codec.extract_allow_elastic(patch.ops),
        "proposed_by_user_id": p_uid,
        "proposed_by_name": p_name,
        "approvals": tuple(out),
        "my_pending_roles": my_pending_roles,
        "group_members": group_members,
        "visibility_mode": vis,
        "has_redacted_cross_department": red,
        "required_approvals": required_approvals,
    }
    return PatchOut.model_validate(patch).model_copy(update=props)


def _query_patches(
    p: Principal,
    db: Session,
    *,
    gid: UUID | None = None,
    pid: UUID | None = None,
    group_id: UUID | None = None,
    st: cm.PatchStatus | None = None,
    pending_for_me: bool = False,
    gp: bool = False,
    org_id: UUID | None = None,
    now: datetime | None = None,
    include_alternatives: bool = True,
) -> list[PatchOut]:
    vis, PS = _setup(p, db, org_id), cm.PatchStatus
    bad_p = p.actor_type != ActorKind.USER or p.user_id is None
    if pending_for_me and (bad_p or st not in (None, PS.PENDING)):
        return []
    CP, CPA, CG, oid = cm.CollabPatch, cm.CollabPatchApproval, cm.CollabGoal, p.org_id
    q, est = select(CP).where(CP.org_id == oid), PS.PENDING if pending_for_me else st
    for fld, val in (
        (CP.id, pid),
        (CP.goal_id, gid),
        (CP.patch_group_id, group_id),
        (CP.status, est),
    ):
        if val is not None:
            q = q.where(fld == val)
    if not (rows := db.exec(q.order_by(col(CP.created_at).desc(), col(CP.id))).all()):
        return []
    grp_ids = sorted({r.patch_group_id for r in rows if r.patch_group_id is not None})
    grp_rows = (
        list(
            db.exec(
                select(CP)
                .where(CP.org_id == oid, col(CP.patch_group_id).in_(grp_ids))
                .order_by(col(CP.created_at), col(CP.id))
            ).all()
        )
        if grp_ids
        else []
    )
    pids = sorted({*(r.id for r in rows), *(mr.id for mr in grp_rows)})
    gids = sorted({r.goal_id for r in (*rows, *grp_rows) if r.goal_id})
    gq = select(CG).where(CG.org_id == oid, col(CG.id).in_(gids))
    goals = {g.id: g for g in db.exec(gq).all()} if gids else {}
    amap: dict[UUID, list[cm.CollabPatchApproval]] = defaultdict(list)
    aq = select(CPA).where(CPA.org_id == oid, col(CPA.patch_id).in_(pids))
    for a in db.exec(aq.order_by(col(CPA.created_at), col(CPA.id))).all():
        amap[a.patch_id].append(a)
    if pid is not None:
        from app.domains.collab import patch_apply

        all_r = (*rows, *grp_rows)
        ref_u = {
            u
            for u in (
                p.user_id,
                *(r.proposed_by_user_id for r in all_r),
                *(g.owner_user_id for g in goals.values()),
                *(a.approver_user_id for ls in amap.values() for a in ls),
            )
            if u is not None
        }
        ref_e = {
            e
            for e in (
                p.employee_id,
                *(a.subject_employee_id for ls in amap.values() for a in ls),
            )
            if e is not None
        }
        for r in all_r:
            ref_e.update(
                patch_apply.collect_touched_employee_ids(
                    db, oid, patch_codec.decode_patch(r.ops)
                )
            )
        emps, u_map = _people(db, oid, employee_ids=ref_e, user_ids=ref_u)
    else:
        emps, u_map = _people(db, oid)
    work_titles, all_stage_titles = _stage_titles_map(db, oid, goals)
    pub_drafts = (
        graph_store.published_draft_goal_ids(
            db, oid, [g.id for g in goals.values() if g.status == cm.GoalStatus.DRAFT]
        )
        if goals
        else set()
    )
    eff_now = commit_gate._utc(now) if now is not None else utc_now()
    out, NG = list[PatchOut](), commit_gate.NewGoalDraftInput

    def _holder(
        row: cm.CollabPatch,
    ) -> tuple[Any, commit_gate.NewGoalDraftInput | None]:
        ng = (
            NG.model_validate(row.new_goal_payload)
            if not row.goal_id and row.new_goal_payload
            else None
        )
        return ((goals.get(row.goal_id) if row.goal_id is not None else None) or ng), ng

    grp_red = {}
    for gid in grp_ids:
        rads = [
            _project_approval_decision(a, p, vis, is_group=True)
            for mr in grp_rows
            if mr.patch_group_id == gid
            for a in amap.get(mr.id, ())
        ]
        grp_red[gid] = (
            any(x.is_redacted for x in rads),
            any(not x.is_redacted and x.decision == "rejected" for x in rads),
        )
    grp_sums: dict[UUID, list[PatchGroupMemberSummary]] = defaultdict(list)
    grp_idx: dict[UUID, int] = {}
    grp_pos: dict[UUID, int] = defaultdict(int)
    for mr in grp_rows:
        mh, _ = _holder(mr)
        if (gid := mr.patch_group_id) is not None:
            grp_idx[mr.id] = grp_pos[gid]
            grp_pos[gid] += 1
            if mh is not None:
                r_rej_g, v_rej_g = grp_red[gid]
                grp_sums[gid].append(
                    PatchGroupMemberSummary(
                        patch_id=mr.id,
                        goal_id=mr.goal_id,
                        goal_title=mh.title,
                        status=mr.status,
                        fail_reason=_neutral_fail_reason(mr, r_rej_g, v_rej_g),
                    )
                )
    impact_cache: dict[
        tuple[UUID, bool],
        tuple[
            tuple[DisplacedProjectOut, ...],
            tuple[SafeAlternativeOut, ...],
            tuple[PatchLoadImpactOut, ...],
        ]
        | None,
    ] = {}
    for r in rows:
        holder, ng = _holder(r)
        if holder is None:
            continue
        goal = goals.get(r.goal_id) if r.goal_id is not None else None
        pa = amap.get(r.id, ())
        ares = (
            _resolve_approval_plan(
                db, oid, r, goal, eff_now, group_idx=grp_idx.get(r.id)
            )
            if r.status == cm.PatchStatus.PENDING
            else None
        )
        roles = _pending_roles_for(
            p, db, r, goal, pa, eff_now, group_idx=grp_idx.get(r.id), resolved=ares
        )
        req_apps = (
            _full_required_approvals(
                ares[0],
                ares[1],
                pa,
                p,
                vis,
                emps,
                gp,
                is_group=r.patch_group_id is not None,
            )
            if ares is not None
            else ()
        )
        if not (pending_for_me and not roles):
            can_st = True
            if (
                goal is not None
                and goal.status == cm.GoalStatus.DRAFT
                and goal.id not in pub_drafts
            ):
                emp_id = p.employee_id
                can_st = bool(
                    gp
                    or _can_access_draft_goal(p, goal, vis, emps, u_map)
                    or r.proposed_by_user_id == p.user_id
                    or roles
                    or any(
                        a.approver_user_id == p.user_id
                        or (emp_id is not None and a.subject_employee_id == emp_id)
                        for a in pa
                    )
                )
            gms = (
                tuple(grp_sums.get(r.patch_group_id, ()))
                if r.patch_group_id is not None
                else ()
            )
            po = _serialize_patch(
                r,
                holder.title,
                pa,
                p,
                vis,
                emps,
                u_map,
                gp,
                roles,
                work_titles,
                all_stage_titles if can_st else None,
                ng,
                gms,
                req_apps,
            )
            acting_ids = _acting_managers(db, p, roles, ares)
            if missing := acting_ids - u_map.keys():
                u_map.update(_people(db, oid, user_ids=missing)[1])
            if acting := _acting_for_name(p, acting_ids, vis, u_map, gp):
                po = po.model_copy(update={"acting_for_name": acting})
            is_fail_oc = r.status == cm.PatchStatus.FAILED and "over_capacity" in (
                r.fail_reason or ""
            ).split(",")
            if r.status == cm.PatchStatus.PENDING or is_fail_oc:
                cache_key = (r.patch_group_id or r.id, is_fail_oc)
                if cache_key not in impact_cache:
                    impact_cache[cache_key] = _patch_displaced_and_alternatives(
                        p,
                        db,
                        r,
                        grp_rows,
                        vis,
                        emps,
                        u_map,
                        gp,
                        eff_now,
                        row_resolved=ares,
                        include_alternatives=include_alternatives,
                        load_only=is_fail_oc,
                    )
                if (impact := impact_cache[cache_key]) is None:
                    po = po.model_copy(update={"impact_available": False})
                    out.append(po)
                    continue
                disp, alts, load_impact = impact
                if disp or alts or load_impact:
                    li_red = any(li.is_redacted for li in load_impact)
                    po = po.model_copy(
                        update={
                            "displaced_projects": disp,
                            "safe_alternatives": alts,
                            "load_impact": load_impact,
                            "has_redacted_cross_department": (
                                po.has_redacted_cross_department or li_red
                            ),
                        }
                    )
            out.append(po)
    return out


def list_patches(
    principal: Principal,
    session: Session,
    *,
    goal_id: UUID | None = None,
    patch_group_id: UUID | None = None,
    status: cm.PatchStatus | None = None,
    pending_for_me: bool = False,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
    now: datetime | None = None,
) -> list[PatchOut]:
    """List collaboration patches with rejection redaction and pending_for_me filter."""
    kw: dict[str, Any] = {
        "gid": goal_id,
        "group_id": patch_group_id,
        "st": status,
        "now": now,
        "org_id": org_id,
    }
    kw |= {"pending_for_me": pending_for_me, "gp": is_authorized_global_planner}
    return _query_patches(principal, session, **kw)


def get_patch_detail(
    principal: Principal,
    session: Session,
    patch_id: UUID,
    *,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
    now: datetime | None = None,
    include_alternatives: bool = True,
) -> PatchOut:
    """Fetch a single collaboration patch with redacted approvals and ops."""
    gp = is_authorized_global_planner
    rows = _query_patches(
        principal,
        session,
        pid=patch_id,
        gp=gp,
        org_id=org_id,
        now=now,
        include_alternatives=include_alternatives,
    )
    if not rows:
        raise commit_gate.CollabNotFound()
    return rows[0]


def get_patch_group_detail(
    principal: Principal,
    session: Session,
    patch_group_id: UUID,
    *,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
) -> PatchGroupOut:
    """Fetch all member patches belonging to a linked patch group."""
    rows = _query_patches(
        principal,
        session,
        group_id=patch_group_id,
        gp=is_authorized_global_planner,
        org_id=org_id,
    )
    if not rows:
        raise commit_gate.CollabNotFound(tr("未找到该协作调整方案"))
    ordered = tuple(sorted(rows, key=lambda r: (r.created_at, r.id)))
    st = (
        cm.PatchStatus.PENDING
        if any(r.status == cm.PatchStatus.PENDING for r in ordered)
        else ordered[0].status
    )
    return PatchGroupOut(patch_group_id=patch_group_id, status=st, patches=ordered)


def _agg_findings(
    fs: Sequence[commit_gate.PreviewFinding], priv: bool
) -> tuple[commit_gate.PreviewFinding, ...]:
    if priv:
        return tuple(fs)
    out, seen = list[commit_gate.PreviewFinding](), set[tuple[Any, ...]]()
    for f in fs:
        if f.person_id is None and f.message == f.code:
            if (k := (f.code, f.severity, f.work_id, f.goal_id)) in seen:
                continue
            seen.add(k)
            f = f.model_copy(update={"week_start": None, "details": {}})
        out.append(f)
    return tuple(out)


def _validate_exclude_patch(
    db: Session,
    oid: UUID,
    gid: UUID | None,
    new_goal: commit_gate.NewGoalDraftInput | None,
    excl: UUID,
    dec: sc.GraphPatch,
    eff_now: datetime,
) -> None:
    ep = db.exec(
        select(cm.CollabPatch).where(
            cm.CollabPatch.org_id == oid, cm.CollabPatch.id == excl
        )
    ).one_or_none()
    ok = False
    if (
        ep is not None
        and ep.goal_id == gid
        and ep.status == cm.PatchStatus.PENDING
        and ep.hold_expires_at is not None
        and commit_gate._utc(ep.hold_expires_at) > eff_now
    ):
        try:
            ep_dec, cg = patch_codec.decode_patch(ep.ops), commit_gate
            if gid is not None:
                ok = ep_dec.ops == dec.ops
            elif new_goal is not None and ep.new_goal_payload is not None:
                eg = cg._draft_goal_uuid(oid, new_goal, salt=cg._draft_goal_salt(False))
                ok = (
                    cg.NewGoalDraftInput.model_validate(ep.new_goal_payload) == new_goal
                )
                ok = (
                    ok
                    and cg._rebind_patch_goal(ep_dec, eg).ops
                    == cg._rebind_patch_goal(dec, eg).ops
                )
        except patch_codec.PatchInvalid, pydantic.ValidationError:
            ok = False
    if not ok:
        raise HTTPException(
            status_code=422,
            detail={
                "message": tr("指定的待排除协作提议不存在或与当前预览不一致"),
                "codes": ["invalid_exclude_patch_id"],
            },
        )


def _workdays_between(start: date, end: date) -> int:
    if end <= start:
        return 0
    w, r = divmod((end - start).days, 7)
    return w * 5 + sum(
        1 for i in range(1, r + 1) if (start + timedelta(days=i)).weekday() < 5
    )


def _build_displaced_and_alternatives(
    p: Principal,
    db: Session,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    u_map: Mapping[UUID, om.Employee | None],
    gp: bool,
    redacted_diff: outputs.ImpactDiffOut | None,
    *,
    touched_by_goal: Mapping[UUID, set[UUID]] | None = None,
    approved_goal_owners: Collection[UUID] = (),
    proposer_user_id: UUID | None = None,
    now: datetime | None = None,
    include_alternatives: bool = True,
) -> tuple[tuple[DisplacedProjectOut, ...], tuple[SafeAlternativeOut, ...]]:
    if redacted_diff is None:
        return (), ()
    oid, CG, CW, ou = p.org_id, cm.CollabGoal, cm.CollabWork, commit_gate._opt_uuid
    gi_map = {g: x for x in redacted_diff.goal_impacts if (g := ou(x.goal_id))}
    wi_gids = {
        g
        for x in redacted_diff.work_impacts
        if (x.direct_delay_days > 0 or x.cascade_delay_days > 0)
        and (g := ou(x.goal_id))
    }
    ch_wids = [
        wu
        for ch in redacted_diff.new_resource_conflict_chains
        for wid in ch.work_ids
        if (wu := ou(wid)) is not None
    ]
    q_ch = select(col(CW.goal_id)).where(CW.org_id == oid, col(CW.id).in_(ch_wids))
    ch_gids = set(db.exec(q_ch).all()) if ch_wids else set()
    disp_gids = sorted(
        {g for g, gi in gi_map.items() if gi.delay_days > 0} | wi_gids | ch_gids,
        key=str,
    )
    if not disp_gids:
        return (), ()
    q_g = select(CG).where(CG.org_id == oid, col(CG.id).in_(disp_gids))
    g_rows = {g.id: g for g in db.exec(q_g).all()}
    q_w = select(CW).where(CW.org_id == oid, col(CW.goal_id).in_(disp_gids))
    w_by_id = {str(w.id): w for w in db.exec(q_w).all()}
    aff_by_g: dict[UUID, set[UUID]] = defaultdict(set)
    for gid, eids in (touched_by_goal or {}).items():
        aff_by_g[gid].update(eids)
    for ch in redacted_diff.new_resource_conflict_chains:
        if (pid_u := ou(ch.person_id)) is not None:
            for wid in ch.work_ids:
                if (w_hit := w_by_id.get(wid)) is not None:
                    aff_by_g[w_hit.goal_id].add(pid_u)
    miss_u = {g.owner_user_id for g in g_rows.values() if g.owner_user_id not in u_map}
    miss_e = {e for es in aff_by_g.values() for e in es if e not in emps}
    if miss_u or miss_e:
        ex_e, ex_u = _people(db, oid, employee_ids=miss_e, user_ids=miss_u)
        emps, u_map = {**emps, **ex_e}, {**u_map, **ex_u}
    prop, aset = proposer_user_id or p.user_id, set(approved_goal_owners)
    members = set(touched_by_goal or ())

    def _owner_gap(gid: UUID, owner: UUID, gi: Any) -> bool:
        # Mirrors the commit gate: members need their own valid GOAL_OWNER approval,
        # outside projects only when their critical path is delayed.
        if owner == prop:
            return False
        return gid not in aset if gid in members else bool(gi and gi.delay_days > 0)

    def _d_days(gi: Any) -> int:
        if gi and gi.delay_days > 0:
            return _workdays_between(
                gi.before_delivery_date, gi.after_effective_delivery_date
            )
        return 0

    def _a_names(gid: UUID) -> tuple[str, ...]:
        nms = {
            emps[e].display_name
            for e in aff_by_g.get(gid, ())
            if e in emps and _can(p, vis, emps[e], gp)
        }
        return tuple(sorted(nms))

    disp = tuple(
        DisplacedProjectOut(
            goal_id=gid,
            project_name=grow.title,
            is_critical_path=bool((gi := gi_map.get(gid)) and gi.delay_days > 0),
            delay_workdays=_d_days(gi),
            goal_owner_name=_vis_u(p, vis, grow.owner_user_id, u_map, gp)[1],
            goal_owner_approval_missing=_owner_gap(
                gid, grow.owner_user_id, gi_map.get(gid)
            ),
            affected_employee_names=_a_names(gid),
        )
        for gid in disp_gids
        if (grow := g_rows.get(gid)) is not None
    )
    if not disp or not include_alternatives:
        return disp, ()
    imp_wids = [
        wi.work_id
        for wi in redacted_diff.work_impacts
        if wi.direct_delay_days > 0 or wi.cascade_delay_days > 0
    ] or [str(wu) for wu in ch_wids]
    # each work counts once, however many conflict chains or weeks mention it
    imp_works = [w_by_id[wid] for wid in dict.fromkeys(imp_wids) if wid in w_by_id]
    if imp_works:
        ws_t = min(w.window_start for w in imp_works)
        we_t = max(w.window_end for w in imp_works)
        req_caps = [
            sc.CapabilityRequirement(
                str(r["key"]), str(r.get("minimum_level") or ""), True
            )
            for w in imp_works
            for r in (w.required_capabilities or ())
            if isinstance(r, Mapping)
            and isinstance(r.get("key"), str)
            and r.get("required", True)
        ]
    else:
        ws_t = min(g.target_start for g in g_rows.values())
        we_t, req_caps = max(g.target_end for g in g_rows.values()), []
    req_wks = sc.iter_weeks(ws_t, we_t) or (sc.week_start(ws_t),)
    week_demand = {
        wk: d
        for wk in req_wks
        if (
            d := sum(
                (w.allocation_percent or 1)
                for w in imp_works
                if w.window_start <= wk + timedelta(days=6) and w.window_end >= wk
            )
            if imp_works
            else 1
        )
    }  # only weeks with real demand are checked
    wl_kw: dict[str, Any] = {"window_start": ws_t, "window_end": we_t, "now": now}
    wl = outputs.get_workload_output(p, db, is_authorized_global_planner=gp, **wl_kw)
    tset = {str(e) for eids in (touched_by_goal or {}).values() for e in eids}
    pw_map: dict[str, dict[date, sc.PersonWeekLoad]] = defaultdict(dict)
    for pw in wl.person_weeks:
        pw_map[pw.person_id][pw.week_start] = pw
    cand_eids = [
        eu
        for ic in wl.visible_idle_people
        if ic.person_id not in tset and (eu := ou(ic.person_id))
    ]
    wg_cap: sc.WorldGraph | None = None
    caps_emp: dict[UUID, Any] = {}
    if req_caps and cand_eids:
        cap_lvls, caps_emp = graph_store._load_caps(db, oid, cand_eids)
        wg_cap = sc.WorldGraph(capability_levels=cap_lvls)
    cands: list[tuple[int, sc.IdleCapabilityPerson]] = []
    for ic in wl.visible_idle_people:
        if ic.person_id in tset:
            continue
        if req_caps:
            eu = ou(ic.person_id)
            if eu is None or wg_cap is None:
                continue
            pnode = sc.PersonNode(ic.person_id, caps_emp.get(eu, ()))
            if not all(
                wg_cap.person_satisfies_requirement(pnode, req) for req in req_caps
            ):
                continue
        ew = pw_map.get(ic.person_id, {})
        frees = [
            (x.free_regular_percent, d)
            for wk, d in week_demand.items()
            if (x := ew.get(wk)) is not None
            and not x.is_insufficient_data
            and not x.used_forecast
        ]
        if frees and len(frees) == len(week_demand) and all(f >= d for f, d in frees):
            cands.append((min(f for f, _ in frees), ic))
    alts: list[SafeAlternativeOut] = []
    for free, ic in sorted(cands, key=lambda x: (-x[0], x[1].person_id))[:3]:
        eid, did = ou(ic.person_id), ou(wl.person_department_ids.get(ic.person_id, ""))
        dpth, nm = (
            wl.person_department_paths.get(ic.person_id, ()),
            wl.person_names.get(ic.person_id, ""),
        )
        alts.append(
            SafeAlternativeOut(
                kind="visible_employee",
                employee_id=eid,
                employee_name=nm,
                department_id=did,
                department_name=dpth[-1] if dpth else None,
                available_percent=free,
                manager_approval_required=bool(
                    did and did not in p.managed_department_ids
                ),
                summary=f"{nm}（可用 {free}%，0 天延误）",
            )
        )
    for s in wl.redacted_department_summaries:
        if s.available_borrow_count > 0 and len(alts) < 5:
            alts.append(
                SafeAlternativeOut(
                    kind="redacted_department_borrow",
                    department_id=s.department_id,
                    department_name=s.department_name,
                    available_borrow_count=s.available_borrow_count,
                    manager_approval_required=True,
                    summary=f"{s.department_name}（可借调 {s.available_borrow_count} 人，需部门经理双签）",
                )
            )
    return disp, tuple(alts)


def _project_load_impact(
    p: Principal,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    gp: bool,
    before: sc.WorldGraph,
    after: sc.WorldGraph,
    touched_eids: Collection[UUID],
    allow_elastic: bool,
) -> tuple[PatchLoadImpactOut, ...]:
    """Project before/after weekly load for touched employees (scoped, no full-org reload)."""
    if not touched_eids:
        return ()

    def displayable(r: sc.PersonWeekLoad | None) -> int | None:
        if r is None or r.is_insufficient_data or r.used_forecast:
            return None
        return r.total_load_percent

    pstrs = {str(e) for e in touched_eids}
    eid_by_pstr = {str(e): e for e in touched_eids}
    scope = sc.ProjectionScope(person_ids=frozenset(pstrs), allow_elastic=allow_elastic)
    out: list[PatchLoadImpactOut] = []
    red_keys: set[tuple[date, LoadState, bool, bool]] = set()
    by_pw_b: dict[tuple[str, date], sc.PersonWeekLoad] = {
        (r.person_id, r.week_start): r
        for r in sc.project_workload(before, scope).person_weeks
    }
    by_pw_a: dict[tuple[str, date], sc.PersonWeekLoad] = {
        (r.person_id, r.week_start): r
        for r in sc.project_workload(after, scope).person_weeks
    }
    nom_caps: dict[tuple[str, date], tuple[int, int]] = {
        (pid, wa.week_start): (wa.regular_cap_percent, wa.elastic_cap_percent)
        for g in (before, after)
        for p_node in g.people
        if (pid := p_node.person_id) in pstrs
        for wa in p_node.weekly_availability
    }

    def tot(
        m: Mapping[tuple[str, date], sc.PersonWeekLoad], k: tuple[str, date]
    ) -> int:
        return r.total_load_percent if (r := m.get(k)) is not None else 0

    affected_set: set[tuple[str, date]] = {
        k
        for k in {*by_pw_b, *by_pw_a}
        if tot(by_pw_b, k) != tot(by_pw_a, k)
        or (
            (rb_k := by_pw_b.get(k)) is not None
            and (ra_k := by_pw_a.get(k)) is not None
            and (rb_k.regular_cap_percent, rb_k.elastic_cap_percent)
            != (ra_k.regular_cap_percent, ra_k.elastic_cap_percent)
        )
    }
    # The assumed "other" load inside a week total (confirmed or forecast) is not
    # known work: the write gate adds only commitments to the self-reported load.
    assumed_other: dict[tuple[str, date], int] = {
        (pid, wa.week_start): wa.effective_other()[0] or 0
        for p_node in before.people
        if (pid := p_node.person_id) in pstrs
        for wa in p_node.weekly_availability
    }
    cb = {c.commitment_id: c for c in before.all_commitments()}
    ca = {c.commitment_id: c for c in after.all_commitments()}
    for cid in {*cb, *ca}:
        eb, ea = cb.get(cid), ca.get(cid)
        if eb != ea:
            for c in (eb, ea):
                if (
                    c is not None
                    and c.person_id in pstrs
                    and c.end_date >= c.start_date
                ):
                    for wk in sc.iter_weeks(c.start_date, c.end_date):
                        affected_set.add((c.person_id, wk))
    affected = sorted(affected_set)
    for pstr, wk_s in affected:
        eid = eid_by_pstr.get(pstr)
        if eid is None:
            continue
        emp = emps.get(eid)
        sok = _can(p, vis, emp, gp)
        rb, ra = by_pw_b.get((pstr, wk_s)), by_pw_a.get((pstr, wk_s))
        if rb is None and ra is None:
            continue
        ref = ra if ra is not None else rb
        assert ref is not None
        has_wa = (pstr, wk_s) in nom_caps
        reg_cap, el_cap = (
            (ref.regular_cap_percent, ref.elastic_cap_percent) if has_wa else (70, 100)
        )
        bp, ap = displayable(rb), displayable(ra)
        known_after = ra.total_load_percent if ra is not None else 0
        eff_cap = 100 if not has_wa else (el_cap if allow_elastic else reg_cap)
        exceeds_eff = known_after > eff_cap
        exceeds_hard = known_after > el_cap
        lstate = (
            compute_load_state(
                ap, regular_cap=reg_cap, elastic_cap=el_cap, confirmed=True
            )
            if ap is not None
            else ("over_limit" if exceeds_hard else "unconfirmed")
        )
        # A week whose load is unknown on both sides still carries the cap the
        # write gate enforces for it, so a visible week with an availability
        # record is reported rather than dropped.
        unknown_week = bp is None and ap is None and has_wa and sok
        if bp == ap and not exceeds_eff and not exceeds_hard and not unknown_week:
            continue
        if sok:
            self_base = (
                max(
                    0,
                    (rb.total_load_percent if rb else 0)
                    - assumed_other.get((pstr, wk_s), 0),
                )
                if bp is None
                else None
            )
            out.append(
                PatchLoadImpactOut(
                    employee_id=eid,
                    employee_name=emp.display_name if emp else None,
                    week_start=wk_s,
                    before_percent=bp,
                    after_percent=ap,
                    regular_cap=reg_cap,
                    elastic_cap=el_cap,
                    load_state=lstate,
                    exceeds_effective_cap=exceeds_eff,
                    exceeds_hard_cap=exceeds_hard,
                    is_redacted=False,
                    self_report_base_percent=self_base,
                )
            )
        else:
            nom_reg, nom_el = nom_caps.get((pstr, wk_s), (reg_cap, el_cap))
            rk = (wk_s, lstate, exceeds_eff, exceeds_hard)
            if rk in red_keys:
                continue
            red_keys.add(rk)
            out.append(
                PatchLoadImpactOut(
                    week_start=wk_s,
                    regular_cap=nom_reg,
                    elastic_cap=nom_el,
                    load_state=lstate,
                    exceeds_effective_cap=exceeds_eff,
                    exceeds_hard_cap=exceeds_hard,
                    is_redacted=True,
                )
            )
    return tuple(out)


def _valid_goal_owner_approvals(
    db: Session,
    oid: UUID,
    mrows: Sequence[cm.CollabPatch],
    now: datetime,
    resolved: Mapping[
        UUID, tuple[cp.ApprovalPlan, set[tuple[str, UUID | None]]] | None
    ],
) -> set[UUID]:
    """Member goals whose GOAL_OWNER requirement is satisfied by a currently valid approver."""
    CG = cm.CollabGoal
    gids = [mr.goal_id for mr in mrows if mr.goal_id is not None]
    goals = (
        {
            g.id: g
            for g in db.exec(
                select(CG).where(CG.org_id == oid, col(CG.id).in_(gids))
            ).all()
        }
        if gids
        else {}
    )
    key = (cm.ApprovalRole.GOAL_OWNER.value, None)
    out: set[UUID] = set()
    for mr in mrows:
        if mr.goal_id is None or (g := goals.get(mr.goal_id)) is None:
            continue
        res = resolved.get(mr.id) or _resolve_approval_plan(db, oid, mr, g, now)
        if res is not None and key in res[1]:
            out.add(g.id)
    return out


def _patch_displaced_and_alternatives(
    p: Principal,
    db: Session,
    row: cm.CollabPatch,
    grp_rows: Sequence[cm.CollabPatch],
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    u_map: Mapping[UUID, om.Employee | None],
    gp: bool,
    eff_now: datetime,
    *,
    row_resolved: tuple[cp.ApprovalPlan, set[tuple[str, UUID | None]]] | None = None,
    include_alternatives: bool = True,
    load_only: bool = False,
) -> (
    tuple[
        tuple[DisplacedProjectOut, ...],
        tuple[SafeAlternativeOut, ...],
        tuple[PatchLoadImpactOut, ...],
    ]
    | None
):
    from app.domains.collab import patch_apply

    try:
        mrows = (
            [mr for mr in grp_rows if mr.patch_group_id == row.patch_group_id]
            if row.patch_group_id
            else [row]
        )
        decs = [patch_codec.decode_patch(mr.ops) for mr in mrows]
        t_by_g: dict[UUID, set[UUID]] = defaultdict(set)
        touched_eids: set[UUID] = set()
        for mr, d in zip(mrows, decs, strict=True):
            te = patch_apply.collect_touched_employee_ids(db, p.org_id, d)
            touched_eids.update(te)
            if mr.goal_id is not None:
                t_by_g[mr.goal_id].update(te)
        el = any(patch_codec.extract_allow_elastic(mr.ops) for mr in mrows)
        ngs = [
            commit_gate.NewGoalDraftInput.model_validate(mr.new_goal_payload)
            if mr.goal_id is None and mr.new_goal_payload
            else None
            for mr in mrows
        ]
        kw: dict[str, Any] = {
            "allow_elastic": el,
            "is_authorized_global_planner": gp,
            "now": eff_now,
            "include_diff": not load_only,
        }
        if row.patch_group_id is not None:
            specs = [
                commit_gate.PatchGroupMemberSpec(
                    patch=d, goal_id=mr.goal_id, new_goal=ng, kind=mr.kind
                )
                for mr, d, ng in zip(mrows, decs, ngs, strict=True)
            ]
            _, raw_diff, bh, after = commit_gate.preview_patch_group_with_impact(
                p,
                db,
                specs,
                exclude_patch_ids=[mr.id for mr in mrows],
                allow_same_goal=True,  # persisted all_or_nothing groups may share a goal
                **kw,
            )
        else:
            _, raw_diff, bh, after = commit_gate.preview_patch_with_impact(
                p,
                db,
                row.goal_id,
                decs[0],
                new_goal=ngs[0],
                exclude_patch_id=row.id,
                **kw,
            )
        load_impact = _project_load_impact(
            p, vis, emps, gp, bh, after, touched_eids, el
        )
        if load_only or raw_diff is None:
            return (), (), load_impact
        ou, CG = commit_gate._opt_uuid, cm.CollabGoal
        approved = _valid_goal_owner_approvals(
            db, p.org_id, mrows, eff_now, {row.id: row_resolved}
        )
        d_gs = {
            g
            for s in (
                *(x.goal_id for x in raw_diff.goal_impacts),
                *(x.goal_id for x in raw_diff.work_impacts),
            )
            if (g := ou(s)) is not None
        }
        q_ou = select(col(CG.owner_user_id)).where(
            CG.org_id == p.org_id, col(CG.id).in_(sorted(d_gs))
        )
        miss_u = (set(db.exec(q_ou).all()) if d_gs else set()) - set(u_map)
        d_es = {
            e
            for s in (
                *(c.person_id for c in raw_diff.new_resource_conflict_chains),
                *(pid for pid, _ in raw_diff.new_overloaded_weeks),
                *(pid for pid, _ in raw_diff.inactive_assigned_works),
                *(pid for pid, _ in raw_diff.new_insufficient_data_weeks),
            )
            if (e := ou(s)) is not None
        }
        miss_e = d_es - set(emps)
        if miss_u or miss_e:
            ex_e, ex_u = _people(db, p.org_id, employee_ids=miss_e, user_ids=miss_u)
            emps, u_map = {**emps, **ex_e}, {**u_map, **ex_u}
        di, _ = outputs._redact_diff(raw_diff, p, vis, emps, gp, {}, db=db)
    except Exception:
        return None
    kw_d: dict[str, Any] = {
        "touched_by_goal": t_by_g,
        "approved_goal_owners": approved,
        "proposer_user_id": row.proposed_by_user_id,
        "now": eff_now,
        "include_alternatives": include_alternatives,
    }
    disp, alts = _build_displaced_and_alternatives(
        p, db, vis, emps, u_map, gp, di, **kw_d
    )
    return disp, alts, load_impact


def preview_goal_patch(
    principal: Principal,
    session: Session,
    body: PatchPreviewInput,
    *,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
    now: datetime | None = None,
) -> PatchPreviewOut:
    """Pure read-only sandbox preview combining CommitGate validation and diff_impact."""
    vis, gp = _setup(principal, session, org_id), is_authorized_global_planner
    dec = patch_codec.decode_patch(body.ops)
    if body.note and not dec.note:
        dec = sc.GraphPatch(ops=dec.ops, note=body.note)
    eff_now = commit_gate._utc(now) if now is not None else utc_now()
    oid, ex_id = principal.org_id, body.exclude_patch_id
    if ex_id is not None:
        _validate_exclude_patch(
            session, oid, body.goal_id, body.new_goal, ex_id, dec, eff_now
        )
    kw_p: dict[str, Any] = {
        "new_goal": body.new_goal,
        "allow_elastic": body.allow_elastic,
        "now": eff_now,
    }
    kw_p |= {"is_authorized_global_planner": gp, "exclude_patch_id": ex_id}
    try:
        pv, raw_diff, bh, after = commit_gate.preview_patch_with_impact(
            principal, session, body.goal_id, dec, **kw_p
        )
    except commit_gate.PatchValidationFailed as exc:
        det = {"message": "沙盒变更无法应用，请核对后重试", "codes": list(exc.codes)}
        raise HTTPException(status_code=422, detail=det) from exc
    from app.domains.collab import patch_apply

    pf, di, dep_red = pv.feasibility, None, False
    displaced: tuple[DisplacedProjectOut, ...] = ()
    safe_alts: tuple[SafeAlternativeOut, ...] = ()
    emps, u_map = _people(session, principal.org_id)
    t_eids = patch_apply.collect_touched_employee_ids(session, principal.org_id, dec)
    load_impact = _project_load_impact(
        principal, vis, emps, gp, bh, after, t_eids, body.allow_elastic
    )
    if raw_diff is not None:
        dg = (
            {pv.goal_id: (principal.user_id, body.new_goal.context_department_id)}
            if body.new_goal is not None
            else None
        )
        di, dep_red = outputs._redact_diff(
            raw_diff,
            principal,
            vis,
            emps,
            gp,
            {},
            db=session,
            draft_goals=dg,
            extra_rels=_patch_rels(dec) or None,
        )
        displaced, safe_alts = _build_displaced_and_alternatives(
            principal,
            session,
            vis,
            emps,
            u_map,
            gp,
            di,
            touched_by_goal={pv.goal_id: t_eids},
            now=eff_now,
        )
    priv = vis == cp.VisibilityMode.OPEN or principal.is_org_admin or gp
    data = pv.model_dump() | {
        "diff_impact": di,
        "new_goal": body.new_goal,
        "displaced_projects": displaced,
        "safe_alternatives": safe_alts,
        "load_impact": load_impact,
    }
    data["hard_findings"] = _agg_findings(pv.hard_findings, priv)
    data["soft_risks"] = _agg_findings(pv.soft_risks, priv)
    data["has_redacted_cross_department"] = (
        pf.has_redacted_cross_department
        or dep_red
        or any(x.is_redacted for x in load_impact)
    )
    return PatchPreviewOut(**data)


def _patch_rels(patch: sc.GraphPatch) -> dict[str, tuple[str, str]]:
    out: dict[str, tuple[str, str]] = {}
    for op in patch.ops:
        rs = (
            (op.relation,)
            if isinstance(op, sc.AddRelation)
            else op.new_relations
            if isinstance(op, (sc.SplitWork, sc.MergeWorks))
            else ()
        )
        for r in rs:
            if r.relation_type == "work_dependency":
                out[r.relation_id] = (r.source_id, r.target_id)
    return out


def decode_group_member_spec(
    m: PatchGroupMemberInput,
) -> commit_gate.PatchGroupMemberSpec:
    dec = patch_codec.decode_patch(m.ops)
    if m.note and not dec.note:
        dec = sc.GraphPatch(ops=dec.ops, note=m.note)
    return commit_gate.PatchGroupMemberSpec(
        patch=dec, goal_id=m.goal_id, new_goal=m.new_goal, kind=m.kind
    )


def preview_goal_patch_group(
    principal: Principal,
    session: Session,
    body: PatchGroupInput,
    *,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
    now: datetime | None = None,
) -> PatchGroupPreviewOut:
    """Pure read-only sandbox preview for a linked multi-goal patch group."""
    vis, gp = _setup(principal, session, org_id), is_authorized_global_planner
    persisted = (
        session.exec(
            select(cm.CollabPatch).where(
                cm.CollabPatch.org_id == principal.org_id,
                cm.CollabPatch.patch_group_id == body.source_patch_group_id,
                cm.CollabPatch.status == cm.PatchStatus.PENDING,
            )
        ).all()
        if body.source_patch_group_id is not None
        else []
    )
    # Only a verified persisted group of existing projects (same member goals) may repeat a
    # goal; not-yet-created projects (goal_id None) are never matched by id.
    is_persisted = (
        len(persisted) == len(body.members)
        and all(r.goal_id is not None for r in persisted)
        and all(m.goal_id is not None for m in body.members)
        and sorted(str(r.goal_id) for r in persisted)
        == sorted(str(m.goal_id) for m in body.members)
    )
    if len(body.members) > 10 and not is_persisted:
        raise HTTPException(
            status_code=422, detail=tr("一起调整最多包含 10 个项目计划")
        )
    specs = [decode_group_member_spec(m) for m in body.members]
    eff_now = commit_gate._utc(now) if now is not None else utc_now()
    try:
        pv, raw_diff, bh, after = commit_gate.preview_patch_group_with_impact(
            principal,
            session,
            specs,
            allow_elastic=body.allow_elastic,
            is_authorized_global_planner=gp,
            now=eff_now,
            exclude_patch_ids=[r.id for r in persisted] if is_persisted else (),
            allow_same_goal=is_persisted,
        )
    except commit_gate.PatchValidationFailed as exc:
        det = {"message": "沙盒变更无法应用，请核对后重试", "codes": list(exc.codes)}
        raise HTTPException(status_code=422, detail=det) from exc
    from app.domains.collab import patch_apply

    pf, di, dep_red = pv.feasibility, None, False
    displaced: tuple[DisplacedProjectOut, ...] = ()
    safe_alts: tuple[SafeAlternativeOut, ...] = ()
    emps, u_map = _people(session, principal.org_id)
    t_by_g: dict[UUID, set[UUID]] = defaultdict(set)
    for m_pv, sp in zip(pv.members, specs, strict=True):
        t_by_g[m_pv.goal_id].update(
            patch_apply.collect_touched_employee_ids(
                session, principal.org_id, sp.patch
            )
        )
    load_impact = _project_load_impact(
        principal,
        vis,
        emps,
        gp,
        bh,
        after,
        {e for es in t_by_g.values() for e in es},
        body.allow_elastic,
    )
    if raw_diff is not None:
        dg = {
            m.goal_id: (principal.user_id, m.new_goal.context_department_id)
            for m in pv.members
            if m.new_goal is not None and m.goal_id is not None
        }
        er = {
            k: v
            for idx, sp in enumerate(specs)
            for k, v in _patch_rels(
                commit_gate._scope_temp_ids(idx, sp.patch)
                if len(specs) > 1
                else sp.patch
            ).items()
        }
        di, dep_red = outputs._redact_diff(
            raw_diff,
            principal,
            vis,
            emps,
            gp,
            {},
            db=session,
            draft_goals=dg or None,
            extra_rels=er or None,
        )
        displaced, safe_alts = _build_displaced_and_alternatives(
            principal,
            session,
            vis,
            emps,
            u_map,
            gp,
            di,
            touched_by_goal=t_by_g,
            now=eff_now,
        )
    priv = vis == cp.VisibilityMode.OPEN or principal.is_org_admin or gp
    data = pv.model_dump() | {
        "diff_impact": di,
        "displaced_projects": displaced,
        "safe_alternatives": safe_alts,
        "load_impact": load_impact,
    }
    data["hard_findings"] = _agg_findings(pv.hard_findings, priv)
    data["soft_risks"] = _agg_findings(pv.soft_risks, priv)
    data["has_redacted_cross_department"] = (
        pf.has_redacted_cross_department
        or dep_red
        or any(x.is_redacted for x in load_impact)
    )
    return PatchGroupPreviewOut(**data)


def preview_active_plan_displacement(
    principal: Principal,
    session: Session,
    goal_id: UUID,
    ops_spec: Mapping[str, Any],
    *,
    allow_elastic: bool = False,
    is_authorized_global_planner: bool = False,
    now: datetime | None = None,
) -> (
    tuple[tuple[DisplacedProjectOut, ...], tuple[SafeAlternativeOut, ...], set[str]]
    | None
):
    """Read-only displaced projects, safe alternatives and the visible employee IDs
    they disclose; ``None`` when the preview could not be computed (impact unverified).
    """
    from app.domains.collab import patch_apply

    gp = is_authorized_global_planner
    eff_now = commit_gate._utc(now) if now is not None else utc_now()
    try:
        patch, windows = commit_gate.active_plan_changes_patch(
            session, principal.org_id, goal_id, ops_spec
        )
        if not patch.ops and not windows:
            return (), (), set()
        vis = _setup(principal, session, None)
        pv, raw_diff, _, _ = commit_gate.preview_patch_with_impact(
            principal,
            session,
            goal_id,
            patch,
            allow_elastic=allow_elastic,
            is_authorized_global_planner=gp,
            now=eff_now,
            work_windows=windows,
        )
    except HTTPException, ValueError:
        return None
    if raw_diff is None:
        return None
    emps, u_map = _people(session, principal.org_id)
    di, _ = outputs._redact_diff(raw_diff, principal, vis, emps, gp, {}, db=session)
    t_eids = patch_apply.collect_touched_employee_ids(session, principal.org_id, patch)
    disp, alts = _build_displaced_and_alternatives(
        principal,
        session,
        vis,
        emps,
        u_map,
        gp,
        di,
        touched_by_goal={pv.goal_id: t_eids},
        now=eff_now,
    )
    CG = cm.CollabGoal
    owner_q = select(col(CG.owner_user_id)).where(
        CG.org_id == principal.org_id,
        col(CG.id).in_({d.goal_id for d in disp if d.goal_owner_name is not None}),
    )
    owner_uids = set(session.exec(owner_q).all()) if disp else set()
    _, owner_map = _people(session, principal.org_id, user_ids=owner_uids)
    cand = {
        *(e.id for e in owner_map.values() if e is not None),
        *t_eids,
        *(e for a in alts if (e := a.employee_id) is not None),
        *(
            e
            for ch in (di.new_resource_conflict_chains if di else ())
            if (e := commit_gate._opt_uuid(ch.person_id)) is not None
        ),
    }
    seen = {
        str(e) for e in cand if (emp := emps.get(e)) and _can(principal, vis, emp, gp)
    }
    return disp, alts, seen


def require_draft_card_access(
    p: Principal, db: Session, *, org_id: UUID | None = None
) -> cp.VisibilityMode:
    """Validate draft-card caller eligibility (read-only)."""
    vis = _setup(p, db, org_id)
    if p.actor_type != ActorKind.USER or p.employee_id is None:
        raise commit_gate.CollabNotFound("未找到该协作草稿卡")
    return vis


def _parse_draft_target(
    p: Principal, db: Session, src: Mapping[str, Any]
) -> tuple[cm.CollabGoal | None, commit_gate.NewGoalDraftInput | None]:
    miss = commit_gate.CollabNotFound("未找到该协作草稿卡")
    ag, raw_ng = src.get("goal_id"), src.get("new_goal")
    if (ag is None) == (raw_ng is None):
        raise patch_codec.PatchInvalid(tr("必须且只能提供已有计划或新建计划草稿"))
    if ag is not None:
        gid, CG = commit_gate._opt_uuid(str(ag)), cm.CollabGoal
        gq = select(CG).where(CG.org_id == p.org_id, CG.id == gid)
        if gid is None or (goal := db.exec(gq).one_or_none()) is None:
            raise miss
        return goal, None
    try:
        ng = commit_gate.NewGoalDraftInput.model_validate(raw_ng)
    except pydantic.ValidationError as exc:
        raise patch_codec.PatchInvalid("Invalid new_goal draft payload") from exc
    if (did := ng.context_department_id) and not commit_gate._has_dept(
        db, p.org_id, did
    ):
        raise miss
    return None, ng


def _decode_draft_ops(
    goal: cm.CollabGoal | None, src: Mapping[str, Any]
) -> tuple[list[JsonValue], str]:
    raw_ops = src.get("ops")
    ops = list(raw_ops) if isinstance(raw_ops, list) else []
    dec = patch_codec.decode_patch(ops)
    if not dec.ops:
        raise patch_codec.PatchInvalid("Patch ops must not be empty")
    patch_codec.validate_patch_scope(goal.id if goal is not None else None, dec)
    note = rn if isinstance(rn := src.get("note"), str) else dec.note
    return ops, note


def resolve_draft_card_payload(
    p: Principal,
    db: Session,
    card: Mapping[str, Any],
    draft_payload: Mapping[str, Any] | None = None,
) -> tuple[
    UUID | None, commit_gate.NewGoalDraftInput | None, list[JsonValue], str, bool
]:
    """Extract canonical draft payload from server storage (or unredacted fallback)."""
    single, group = resolve_draft_card_request(p, db, card, draft_payload)
    if group is not None or single is None:
        raise patch_codec.PatchInvalid(
            tr("必须且只能提供已有计划、新建计划草稿或一起调整的成员列表")
        )
    return single


def resolve_draft_card_request(
    p: Principal,
    db: Session,
    card: Mapping[str, Any],
    draft_payload: Mapping[str, Any] | None = None,
) -> tuple[
    tuple[UUID | None, commit_gate.NewGoalDraftInput | None, list[JsonValue], str, bool]
    | None,
    PatchGroupInput | None,
]:
    """Resolve either a single-goal draft card or a linked patch_group draft card."""
    src = draft_payload if draft_payload is not None else card.get("arguments")
    if not isinstance(src, Mapping):
        raise commit_gate.CollabNotFound("未找到该协作草稿卡")
    raw_ms, rel = src.get("members"), src.get("allow_elastic")
    if raw_ms is None:
        goal, ng = _parse_draft_target(p, db, src)
        ops, note = _decode_draft_ops(goal, src)
        el = rel if type(rel) is bool else patch_codec.extract_allow_elastic(ops)
        return (goal.id if goal is not None else None, ng, ops, note, el), None
    if src.get("goal_id") is not None or src.get("new_goal") is not None:
        raise patch_codec.PatchInvalid(
            tr("必须且只能提供已有计划、新建计划草稿或一起调整的成员列表")
        )
    if not isinstance(raw_ms, list) or not (2 <= len(raw_ms) <= 10):
        raise patch_codec.PatchInvalid(tr("一起调整至少需要 2 个项目"))
    seen_gids, members = set[UUID](), list[PatchGroupMemberInput]()
    for rm in raw_ms:
        if not isinstance(rm, Mapping):
            raise patch_codec.PatchInvalid("Invalid patch group member payload")
        mg, mng = _parse_draft_target(p, db, rm)
        if mg is not None:
            if mg.id in seen_gids:
                raise patch_codec.PatchInvalid(tr("一起调整内不能重复包含同一项目计划"))
            seen_gids.add(mg.id)
        m_ops, m_note = _decode_draft_ops(mg, rm)
        gid = mg.id if mg is not None else None
        members.append(
            PatchGroupMemberInput(goal_id=gid, new_goal=mng, ops=m_ops, note=m_note)
        )
    any_el = any(patch_codec.extract_allow_elastic(m.ops) for m in members)
    return None, PatchGroupInput(
        members=members, allow_elastic=rel if type(rel) is bool else any_el
    )


def _card_summary_lines(card: Mapping[str, Any], args: Mapping[str, Any]) -> list[str]:
    rl = args.get("summary_lines")
    if isinstance(rl, list):
        return [s.strip() for s in rl if isinstance(s, str) and s.strip()]
    ls: list[str] = []
    for f in fs if isinstance(fs := card.get("fields"), list) else ():
        if isinstance(f, Mapping) and isinstance(lb := f.get("label"), str):
            if isinstance(v := f.get("value"), str) and v.strip():
                ls.append(f"{lb}：{v.strip()}")
    if not ls and isinstance(c := card.get("content"), str) and c.strip():
        ls.append(c.strip())
    return ls


def _decode_note(raw: Sequence[Mapping[str, Any]]) -> str:
    try:
        return patch_codec.decode_patch(raw).note if raw else ""
    except patch_codec.PatchInvalid:
        return ""


def get_draft_card(
    p: Principal,
    db: Session,
    cid: UUID,
    card: Mapping[str, Any],
    vis: cp.VisibilityMode,
    *,
    draft_payload: Mapping[str, Any] | None = None,
) -> DraftCardOut:
    """Project an authorized Bot collab_patch draft card with redaction (zero writes)."""
    oid, args = p.org_id, card.get("arguments")
    miss = commit_gate.CollabNotFound("未找到该协作草稿卡")
    if not isinstance(args, Mapping):
        raise miss
    try:
        resolve_draft_card_request(p, db, card, draft_payload)
        submittable = True
    except patch_codec.PatchInvalid, commit_gate.CollabNotFound:
        submittable = False

    is_grp = (raw_ms := args.get("members")) is not None
    if is_grp and (
        args.get("goal_id")
        or args.get("new_goal")
        or not isinstance(raw_ms, list)
        or not (2 <= len(raw_ms) <= 10)
    ):
        raise miss
    entries = raw_ms if is_grp and isinstance(raw_ms, list) else (args,)
    parsed: list[
        tuple[
            Mapping[str, Any],
            cm.CollabGoal | None,
            commit_gate.NewGoalDraftInput | None,
        ]
    ] = []
    for rm in entries:
        if not isinstance(rm, Mapping):
            raise miss
        try:
            parsed.append((rm, *_parse_draft_target(p, db, rm)))
        except patch_codec.PatchInvalid as exc:
            raise miss from exc

    gids = tuple(mg.id for _, mg, _ in parsed if mg is not None)
    wts, emps = _work_titles(db, oid, gids) if gids else {}, _people(db, oid)[0]
    m_outs, any_el = list[DraftCardMemberOut](), False
    for rm, mg, mng in parsed:
        mxs = rv if isinstance(rv := rm.get("ops"), list) else ()
        mraw = [dict(x) for x in mxs if isinstance(x, Mapping)]
        m_ops, _ = _redact_ops(mraw, p, vis, emps, False, p.user_id, wts)
        any_el = any_el or patch_codec.extract_allow_elastic(mraw)
        mt = sanitize_collab_display(
            mg.title if mg is not None else (mng.title if mng is not None else "")
        )
        mrn = rm.get("note")
        m_note = sanitize_collab_display(
            mrn if isinstance(mrn, str) else _decode_note(mraw)
        )
        m_outs.append(
            DraftCardMemberOut(
                goal_id=mg.id if mg else None,
                goal_title=mt,
                new_goal=sanitize_new_goal(mng) if mng is not None else None,
                ops=sanitize_public_ops(m_ops),
                note=m_note,
            )
        )

    ls = [sanitize_collab_display(s) for s in _card_summary_lines(card, args)]
    rn, rel, ct = args.get("note"), args.get("allow_elastic"), card.get("title")
    el = rel if type(rel) is bool else any_el
    m0 = m_outs[0]
    g_title = sanitize_collab_display(
        tr("、").join(m.goal_title for m in m_outs if m.goal_title)
        if is_grp
        else m0.goal_title
    )
    t_out = sanitize_collab_display(ct) if isinstance(ct, str) and ct else g_title
    n_out = (
        sanitize_collab_display(rn)
        if (is_grp and isinstance(rn, str))
        else ("" if is_grp else m0.note)
    )
    return DraftCardOut(
        card_id=cid,
        goal_id=None if is_grp else m0.goal_id,
        goal_title=g_title,
        new_goal=None if is_grp else m0.new_goal,
        title=t_out,
        ops=() if is_grp else m0.ops,
        note=n_out,
        summary_lines=tuple(ls),
        allow_elastic=el,
        submittable=submittable,
        is_group=is_grp,
        members=tuple(m_outs) if is_grp else (),
    )


def _opt_str_uuid(raw: object) -> UUID | None:
    return commit_gate._opt_uuid(raw) if isinstance(raw, str) else None


def _opt_date(raw: object, default: date) -> date:
    if isinstance(raw, date) and not isinstance(raw, datetime):
        return raw
    try:
        return date.fromisoformat(raw) if isinstance(raw, str) else default
    except ValueError:
        return default


def _spec_assignment_rows(
    w: cm.CollabWork,
) -> list[tuple[UUID, int, date, date, str]]:
    sp = w.draft_spec if isinstance(w.draft_spec, Mapping) else {}
    asgs = sp.get("assignments")
    if not isinstance(asgs, list):
        return []
    def_pct = w.allocation_percent if w.allocation_percent is not None else 20
    rows: list[tuple[UUID, int, date, date, str]] = []
    for it in asgs:
        if (
            not isinstance(it, Mapping)
            or (eid := _opt_str_uuid(it.get("employee_id"))) is None
        ):
            continue
        rp = it.get("allocation_percent")
        pct = (
            rp
            if isinstance(rp, int) and not isinstance(rp, bool) and 1 <= rp <= 100
            else def_pct
        )
        sd = _opt_date(it.get("start_date"), w.window_start)
        ed = max(sd, _opt_date(it.get("end_date"), w.window_end))
        rows.append((eid, pct, sd, ed, str(it.get("role_in_work") or "execution")))
    return rows


def _spec_candidate_id(w: cm.CollabWork) -> UUID | None:
    if not isinstance(sp := w.draft_spec, Mapping):
        return None
    if (cid := _opt_str_uuid(sp.get("candidate_id"))) is not None:
        return cid
    rows = _spec_assignment_rows(w)
    return next(
        (eid for eid, _, _, _, role in rows if role == "execution"),
        rows[0][0] if rows else None,
    )


def _work_reqs(w: cm.CollabWork) -> list[sc.CapabilityRequirement]:
    raw = [
        sc.CapabilityRequirement(
            str(r["key"]),
            str(r.get("minimum_level") or ""),
            bool(r.get("required", True)),
        )
        for r in (w.required_capabilities or ())
        if isinstance(r, Mapping) and r.get("key")
    ]
    req = [r for r in raw if r.required]
    return req or raw


def _emp_window_load(
    g: sc.WorldGraph,
    eid: UUID,
    ws_d: date,
    we_d: date,
    req_alloc: int,
    exclude_wid: UUID | None,
    draft_loads: Mapping[tuple[UUID, UUID, date], int],
    *,
    req_wk_loads: Mapping[date, int] | None = None,
    extra_base_wks: Mapping[date, int] | None = None,
) -> tuple[bool, int | None, int | None, int, int, int, bool, bool, float | None]:
    wks = (
        tuple(sorted(req_wk_loads))
        if req_wk_loads
        else (sc.iter_weeks(ws_d, we_d) or (sc.week_start(ws_d),))
    )
    pnode = g.person(str(eid))
    avail = {wa.week_start: wa for wa in pnode.weekly_availability} if pnode else {}
    cmt_wk: dict[date, int] = defaultdict(int)
    ex_s = str(exclude_wid) if exclude_wid else None
    for c in g.all_commitments(str(eid)):
        if (
            c.end_date >= c.start_date
            and c.allocation_percent > 0
            and c.work_id != ex_s
        ):
            for wk in sc.iter_weeks(c.start_date, c.end_date):
                cmt_wk[wk] += c.allocation_percent
    for (deid, dwid, dwk), dpct in draft_loads.items():
        if deid == eid and dwid != exclude_wid:
            cmt_wk[dwk] += dpct
    unk, blk, need_sp = False, False, False
    known_base, known_proj, regs, els, frees = [], [], [], [], []
    for wk in wks:
        wa = avail.get(wk)
        other, _ = wa.effective_other() if wa is not None else (None, False)
        ext = wa.external_committed_percent if wa is not None else 0
        extra = extra_base_wks.get(wk, 0) if extra_base_wks else 0
        req_wk = req_wk_loads.get(wk, req_alloc) if req_wk_loads else req_alloc
        reg = wa.effective_regular_cap() if wa is not None else 70
        el = wa.effective_elastic_cap() if wa is not None else 100
        regs.append(reg)
        els.append(el)
        if wa is None or other is None:
            unk = True
            known_wk = cmt_wk.get(wk, 0) + ext + extra + req_wk
            blk = blk or known_wk > el
            need_sp = need_sp or (known_wk <= el and known_wk > reg)
            continue
        base = other + ext + cmt_wk.get(wk, 0) + extra
        proj = base + req_wk
        blk = blk or proj > el
        need_sp = need_sp or (proj <= el and proj > reg)
        known_base.append(base)
        known_proj.append(proj)
        frees.append(max(0, reg - base))
    need_sp = need_sp and not blk
    min_reg, min_el = min(regs), min(els)
    if unk:
        return True, None, None, min_reg, min_el, 0, need_sp, blk, None
    min_free = min(frees)
    return (
        False,
        max(known_base),
        max(known_proj),
        min_reg,
        min_el,
        min_free,
        need_sp,
        blk,
        round(min_free / 20, 1),
    )


def _is_recent_ev(c: sc.CapabilityRecord, cutoff: date) -> bool:
    if c.evidence_count <= 0:
        return False
    if (lat := c.latest_evidence_at) is None:
        return False
    return (lat.date() if isinstance(lat, datetime) else lat) >= cutoff


def _cap_eval(
    g: sc.WorldGraph,
    pnode: sc.PersonNode | None,
    reqs: Sequence[sc.CapabilityRequirement],
    now_d: date | None = None,
) -> tuple[
    int,
    Literal["confirmed", "tentative", "unverified", "none"],
    str | None,
    int,
    bool,
    bool,
]:
    cutoff = (now_d or utc_now().date()) - timedelta(days=180)
    caps = {c.key: c for c in (pnode.capabilities if pnode else ())}
    if not reqs:
        if not caps:
            return 3, "none", None, 0, True, False
        best = max(
            caps.values(),
            key=lambda c: (
                c.status == "confirmed",
                c.status == "tentative",
                _is_recent_ev(c, cutoff),
                c.evidence_count,
                g.capability_rank(c.level),
            ),
        )
        rec = _is_recent_ev(best, cutoff)
        no_rec = best.status == "unverified" or not rec
        t_map = {"confirmed": 0, "tentative": 1}
        need_m = best.status == "tentative" or best.level == "needs_support"
        ev_n = best.evidence_count if rec else 0
        return (
            t_map.get(best.status, 2),
            best.status,
            best.level or None,
            ev_n,
            no_rec,
            need_m,
        )
    matched = [caps[r.key] for r in reqs if r.key in caps]
    if len(matched) < len(reqs):
        bm = max(
            matched,
            key=lambda c: (
                c.status == "confirmed",
                _is_recent_ev(c, cutoff),
                c.evidence_count,
            ),
            default=None,
        )
        r_sum = sum(c.evidence_count for c in matched if _is_recent_ev(c, cutoff))
        return (
            (3 if not matched else 2),
            bm.status if bm else "none",
            bm.level if bm else None,
            r_sum,
            True,
            True,
        )
    ok_lvls = [
        c.level != "needs_support"
        and (
            g.capability_rank(c.level) >= rk
            if (rk := g.requirement_min_rank(r.minimum_level) or 0) > 0
            else g.capability_rank(c.level) >= 0 or not r.minimum_level
        )
        for r in reqs
        for c in (caps[r.key],)
    ]
    rec_list = [caps[r.key] for r in reqs if _is_recent_ev(caps[r.key], cutoff)]
    sts = [caps[r.key].status for r in reqs]
    st: Literal["confirmed", "tentative", "unverified", "none"] = (
        "confirmed"
        if all(s == "confirmed" for s in sts)
        else "tentative"
        if any(s in ("confirmed", "tentative") for s in sts)
        else "unverified"
    )
    all_ok = st == "confirmed" and all(ok_lvls)
    tier = (
        0
        if all_ok
        else 1
        if (st == "confirmed" or (st == "tentative" and all(ok_lvls)))
        else 2
    )
    return (
        tier,
        st,
        caps[reqs[0].key].level or None,
        sum(c.evidence_count for c in rec_list),
        st == "unverified" or len(rec_list) < len(reqs),
        not all_ok,
    )


def _pick_mentor(
    principal: Principal,
    g: sc.WorldGraph,
    reqs: Sequence[sc.CapabilityRequirement],
    cand_id: UUID,
    ws_d: date,
    we_d: date,
    vis_emps: Sequence[om.Employee],
    draft_loads: Mapping[tuple[UUID, UUID, date], int],
    exclude_wid: UUID | None,
    *,
    other_work_loads: Mapping[UUID, Mapping[date, int]] | None = None,
) -> MentorRecommendationOut | None:
    target_reqs = list(reqs)
    if not target_reqs and (pnode := g.person(str(cand_id))) is not None:
        target_reqs = [
            sc.CapabilityRequirement(c.key, "", True)
            for c in pnode.capabilities
            if c.status == "tentative" or c.level == "needs_support"
        ]
    if not target_reqs:
        return None
    best: tuple[tuple[Any, ...], MentorRecommendationOut] | None = None
    for m in vis_emps:
        if m.id == cand_id or (mp := g.person(str(m.id))) is None:
            continue
        mcaps = {c.key: c for c in mp.capabilities}
        rks = [
            g.capability_rank(c.level)
            for r in target_reqs
            if (c := mcaps.get(r.key)) is not None
            and c.status == "confirmed"
            and c.level != "needs_support"
            and g.capability_rank(c.level)
            >= (g.requirement_min_rank(r.minimum_level) or 0)
        ]
        if len(rks) < len(target_reqs):
            continue
        unk, _, _, _, _, free_pct, need_sp, blk, _ = _emp_window_load(
            g,
            m.id,
            ws_d,
            we_d,
            10,
            exclude_wid,
            draft_loads,
            extra_base_wks=other_work_loads.get(m.id) if other_work_loads else None,
        )
        if blk or need_sp:
            continue
        cross = m.id != principal.employee_id and not manages_department(
            principal, m.department_id
        )
        key = (unk, cross, -sum(rks), -free_pct, m.display_name, str(m.id))
        cand_m = MentorRecommendationOut(
            mentor_employee_id=m.id,
            mentor_name=m.display_name,
            mentor_days_per_week=0.5,
            mentor_checked=True,
            cross_department=cross,
        )
        if best is None or key < best[0]:
            best = (key, cand_m)
    return best[1] if best else None


def _norm_mentor_pct(raw: object) -> int:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return 10
    return max(1, min(100, round(float(raw) * 20))) if raw > 0 else 0


def _work_role_entries(w: cm.CollabWork) -> list[tuple[UUID, int, date, date, str]]:
    sp = w.draft_spec if isinstance(w.draft_spec, Mapping) else {}
    rows = _spec_assignment_rows(w)
    if (cid := _opt_str_uuid(sp.get("candidate_id"))) is not None:
        rows = [r for r in rows if r[4] != "execution" or r[0] == cid]
        if not any(e == cid and role == "execution" for e, _, _, _, role in rows):
            pct = w.allocation_percent if w.allocation_percent is not None else 20
            rows.append((cid, pct, w.window_start, w.window_end, "execution"))
    if (
        sp.get("mentor_checked") is True
        and (mid := _opt_str_uuid(sp.get("mentor_employee_id"))) is not None
        and (mpct := _norm_mentor_pct(sp.get("mentor_days_per_week"))) > 0
    ):
        rows = [r for r in rows if not (r[0] == mid and r[4] == "mentor")]
        rows.append((mid, mpct, w.window_start, w.window_end, "mentor"))
    dedup: dict[tuple[UUID, str], tuple[UUID, int, date, date, str]] = {}
    for r in rows:
        dedup[(r[0], r[4])] = r
    return list(dedup.values())


def _work_role_wk_map(
    w: cm.CollabWork, exclude_roles: Collection[str] = ()
) -> dict[UUID, dict[date, int]]:
    out: dict[UUID, dict[date, int]] = defaultdict(lambda: defaultdict(int))
    for eid, pct, sd, ed, role in _work_role_entries(w):
        if role not in exclude_roles:
            for wk in sc.iter_weeks(sd, ed) or (sc.week_start(sd),):
                out[eid][wk] += pct
    return out


def _draft_loads_for_works(
    works: Sequence[cm.CollabWork],
) -> dict[tuple[UUID, UUID, date], int]:
    loads: dict[tuple[UUID, UUID, date], int] = defaultdict(int)
    for w in works:
        if w.is_stage:
            continue
        for eid, pct, sd, ed, _ in _work_role_entries(w):
            for wk in sc.iter_weeks(sd, ed) or (sc.week_start(sd),):
                loads[(eid, w.id, wk)] += pct
    return loads


def _sync_draft_mentors(
    principal: Principal,
    session: Session,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    w_map: Mapping[UUID, cm.CollabWork],
    spec_rows: Sequence[cm.CollabWork],
) -> None:
    need_rows: list[tuple[cm.CollabWork, UUID]] = []
    for w in spec_rows:
        if w.is_stage or not isinstance(sp := w.draft_spec, Mapping):
            continue
        sp_d = dict(sp)
        mid_ex = _opt_str_uuid(sp_d.get("mentor_employee_id"))
        hidden_mentor = mid_ex is not None and (
            (me_ex := emps.get(mid_ex)) is None
            or not _can(principal, vis, me_ex, False)
        )
        cid = _spec_candidate_id(w)
        if cid is None:
            if hidden_mentor:
                continue
            for k in (
                "mentor_employee_id",
                "mentor_name",
                "mentor_days_per_week",
                "mentor_checked",
            ):
                sp_d.pop(k, None)
            w.draft_spec = sp_d or None
            session.add(w)
            continue
        if (
            (cid_emp := emps.get(cid)) is None
            or not _can(principal, vis, cid_emp, False)
            or not can_view_employee(principal, cid_emp)
        ):
            continue
        if sp_d.get("mentor_checked") is False:
            if hidden_mentor:
                continue
            for k in ("mentor_employee_id", "mentor_name", "mentor_days_per_week"):
                sp_d.pop(k, None)
            w.draft_spec = sp_d
            session.add(w)
            continue
        if sp_d.get("mentor_employee_id") is not None:
            mid = _opt_str_uuid(sp_d.get("mentor_employee_id"))
            if (
                mid
                and (me := emps.get(mid)) is not None
                and _can(principal, vis, me, False)
            ):
                sp_d.setdefault("mentor_name", me.display_name)
                sp_d.setdefault("mentor_days_per_week", 0.5)
                sp_d["mentor_checked"] = True
                w.draft_spec = sp_d
                session.add(w)
            continue
        need_rows.append((w, cid))
    if not need_rows:
        return
    ws_min = min(w.window_start for w, _ in need_rows)
    we_max = max(w.window_end for w, _ in need_rows)
    g = graph_store.load_world_graph(
        session,
        principal.org_id,
        window_start=ws_min,
        window_end=we_max,
        include_pending_holds=True,
        include_draft_goals=False,
    )
    vis_emps = [
        e
        for e in emps.values()
        if e.employment_status == om.EmploymentStatus.ACTIVE
        and _can(principal, vis, e, False)
    ]
    d_loads = _draft_loads_for_works(list(w_map.values()))
    for w, cid in need_rows:
        reqs = _work_reqs(w)
        if (
            _cap_eval(g, g.person(str(cid)), reqs)[5]
            and (
                m := _pick_mentor(
                    principal,
                    g,
                    reqs,
                    cid,
                    w.window_start,
                    w.window_end,
                    vis_emps,
                    d_loads,
                    w.id,
                    other_work_loads=_work_role_wk_map(w, ("mentor",)),
                )
            )
            is not None
        ):
            w.draft_spec = dict(w.draft_spec or {}) | {
                "mentor_employee_id": str(m.mentor_employee_id),
                "mentor_name": m.mentor_name,
                "mentor_days_per_week": m.mentor_days_per_week,
                "mentor_checked": True,
            }
            session.add(w)
            mpct = _norm_mentor_pct(m.mentor_days_per_week)
            for wk in sc.iter_weeks(w.window_start, w.window_end) or (
                sc.week_start(w.window_start),
            ):
                d_loads[(m.mentor_employee_id, w.id, wk)] += mpct


def _cand_env(
    principal: Principal,
    session: Session,
    goal_id: UUID,
    ws_d: date | None,
    we_d: date | None,
    *,
    gp: bool = False,
    org_id: UUID | None = None,
) -> tuple[
    cp.VisibilityMode,
    cp.ApprovalMode,
    cm.CollabGoal,
    list[cm.CollabWork],
    dict[UUID, om.Employee],
    list[om.Employee],
    dict[UUID, str],
    dict[UUID, str],
    sc.WorldGraph,
    dict[tuple[UUID, UUID, date], int],
]:
    if ws_d is not None and we_d is not None and we_d < ws_d:
        raise HTTPException(status_code=422, detail="结束日期不能早于开始日期")
    vis, oid = _setup(principal, session, org_id), principal.org_id
    if (
        goal := session.exec(
            select(cm.CollabGoal).where(
                cm.CollabGoal.org_id == oid, cm.CollabGoal.id == goal_id
            )
        ).one_or_none()
    ) is None:
        raise commit_gate.CollabNotFound()
    emps, u_map = _people(session, oid)
    is_pub = goal.status == cm.GoalStatus.DRAFT and graph_store.has_published_records(
        session, oid, goal_id
    )
    if not gp and not _can_edit_goal_target(
        principal, goal, vis, emps, u_map, published=is_pub
    ):
        raise cp.CollabForbidden("无权查看或排定该计划候选人")
    cs = session.exec(
        select(CapacitySetting).where(CapacitySetting.org_id == oid)
    ).one_or_none()
    app_mode = (
        cp.ApprovalMode(cs.approval_mode) if cs else cp.ApprovalMode.MANAGER_ROUTED
    )
    works = _grows(
        session,
        cm.CollabWork,
        oid,
        goal_id,
        col(cm.CollabWork.sort_order),
        col(cm.CollabWork.window_start),
        col(cm.CollabWork.id),
    )
    vis_emps = [
        e
        for e in emps.values()
        if e.employment_status == om.EmploymentStatus.ACTIVE
        and _can(principal, vis, e, gp)
    ]
    depts = {
        d.id: d.name
        for d in session.exec(
            select(om.Department).where(om.Department.org_id == oid)
        ).all()
    }
    cross_ids = [
        e.id
        for e in vis_emps
        if e.id != principal.employee_id
        and not manages_department(principal, e.department_id)
    ]
    mgr_names = {
        eid: emp.display_name
        for eid, (uids, _, _) in (
            routing._review_assignments(session, oid, cross_ids).items()
            if cross_ids
            else ()
        )
        if (
            emp := next(
                (u_map.get(uid) for uid in uids if u_map.get(uid) is not None), None
            )
        )
        is not None
    }
    leaf = [w for w in works if not w.is_stage]
    g_ws = min([ws_d or goal.target_start, *(w.window_start for w in leaf)])
    g_we = max([we_d or goal.target_end, *(w.window_end for w in leaf)])
    g = graph_store.load_world_graph(
        session,
        oid,
        window_start=g_ws,
        window_end=g_we,
        include_pending_holds=True,
        include_draft_goals=False,
    )
    return (
        vis,
        app_mode,
        goal,
        works,
        emps,
        vis_emps,
        depts,
        mgr_names,
        g,
        _draft_loads_for_works(works),
    )


def _overload_text(
    base: int | None,
    proj: int | None,
    alloc: int,
    need_sp: bool,
    blk: bool,
    *,
    redact: bool = False,
) -> str | None:
    days = f"{round(alloc / 20, 1):g}"
    if redact:
        if blk:
            return tr("负荷已超 100%，不能发出")
        return tr("需明确勾选「用赶工额度」") if need_sp else None
    if base is None or proj is None:
        return (
            tr("已知排期叠加每周 {days} 天将超过 100%，不能发出", days=days)
            if blk
            else None
        )
    if blk:
        return tr(
            "已排 {base}%，再加每周 {days} 天会到 {proj}%，不能发出",
            base=base,
            days=days,
            proj=proj,
        )
    return (
        tr("加上后到 {proj}%，需明确勾选「用赶工额度」", proj=proj) if need_sp else None
    )


def _cross_info(
    p: Principal,
    emp: om.Employee,
    app_mode: cp.ApprovalMode,
    mgr_names: Mapping[UUID, str],
) -> tuple[bool, bool, bool, str | None]:
    cross = emp.id != p.employee_id and not manages_department(p, emp.department_id)
    req_mgr = cross and app_mode == cp.ApprovalMode.MANAGER_ROUTED
    mgr_nm = mgr_names.get(emp.id) if cross else None
    return cross, can_view_employee(p, emp), req_mgr, mgr_nm


def require_visible_candidate(
    principal: Principal,
    session: Session,
    goal_id: UUID,
    employee_id: UUID,
    *,
    is_authorized_global_planner: bool = False,
) -> om.Employee:
    """Verify an active org employee exists and is within principal's visible candidate scope."""
    vis, oid = _setup(principal, session, None), principal.org_id
    if not session.exec(
        select(cm.CollabGoal.id).where(
            cm.CollabGoal.org_id == oid, cm.CollabGoal.id == goal_id
        )
    ).one_or_none():
        raise commit_gate.CollabNotFound()
    emp = session.exec(
        select(om.Employee).where(
            om.Employee.org_id == oid, om.Employee.id == employee_id
        )
    ).one_or_none()
    if (
        emp is None
        or emp.employment_status != om.EmploymentStatus.ACTIVE
        or not _can(principal, vis, emp, is_authorized_global_planner)
    ):
        raise HTTPException(422, tr("存在不可见或已离职的成员，请重新选择"))
    return emp


def list_work_candidates(
    principal: Principal,
    session: Session,
    goal_id: UUID,
    work_id: UUID,
    *,
    allocation_percent: int | None = None,
    window_start: date | None = None,
    window_end: date | None = None,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
) -> WorkCandidatesOut:
    """List ranked read-only candidate recommendations for a work item."""
    if allocation_percent is not None and not 1 <= allocation_percent <= 100:
        raise HTTPException(status_code=422, detail="每周投入比例需在 1% 到 100% 之间")
    _, app_mode, _, works, _, vis_emps, depts, mgr_names, g, d_loads = _cand_env(
        principal,
        session,
        goal_id,
        window_start,
        window_end,
        gp=is_authorized_global_planner,
        org_id=org_id,
    )
    w_map = {w.id: w for w in works}
    if (work := w_map.get(work_id)) is None or work.is_stage:
        raise commit_gate.CollabNotFound("未找到工作项")
    ws_d, we_d = window_start or work.window_start, window_end or work.window_end
    if we_d < ws_d:
        raise HTTPException(status_code=422, detail="结束日期不能早于开始日期")
    req_alloc = (
        allocation_percent
        if allocation_percent is not None
        else (work.allocation_percent or 20)
    )
    CS, CD, oid = CapabilitySchemaVersion, CapabilityDefinition, principal.org_id
    sid = (
        session.exec(
            select(CS.id).where(CS.org_id == oid, CS.status == SchemaStatus.ACTIVE)
        ).first()
        or session.exec(
            select(CS.id).where(CS.org_id == oid).order_by(col(CS.version).desc())
        ).first()
    )
    cap_q = select(CD.key, CD.name).where(CD.org_id == oid)
    cap_names = dict(
        session.exec(cap_q.where(CD.schema_version_id == sid) if sid else cap_q).all()
    )
    reqs = _work_reqs(work)
    req_names = tuple(cap_names.get(r.key, r.key) for r in reqs)
    cap_lbl = req_names[0] if req_names else None
    cand_other_wks = _work_role_wk_map(work, ("execution", "mentor"))
    mentor_other_wks = _work_role_wk_map(work, ("mentor",))
    ranked: list[tuple[tuple[Any, ...], bool, WorkCandidateOut]] = []
    for emp in vis_emps:
        tier, cap_st, cap_lvl, ev_cnt, no_rec, need_m = _cap_eval(
            g, g.person(str(emp.id)), reqs
        )
        unk, base, proj, reg, el, free_pct, need_sp, blk, free_days = _emp_window_load(
            g,
            emp.id,
            ws_d,
            we_d,
            req_alloc,
            work.id,
            d_loads,
            extra_base_wks=cand_other_wks.get(emp.id),
        )
        cross, can_prof, req_mgr, mgr_name = _cross_info(
            principal, emp, app_mode, mgr_names
        )
        mentor = (
            _pick_mentor(
                principal,
                g,
                reqs,
                emp.id,
                ws_d,
                we_d,
                vis_emps,
                d_loads,
                work.id,
                other_work_loads=mentor_other_wks,
            )
            if need_m and can_prof
            else None
        )
        cross_msg = (
            (
                tr("其他部门，还需他的经理 {name} 同意", name=mgr_name)
                if req_mgr and mgr_name
                else tr("其他部门，还需他的经理同意")
                if req_mgr
                else tr("其他部门")
            )
            if cross
            else None
        )
        st_lbl = tr(
            "已确认"
            if cap_st == "confirmed"
            else "暂定"
            if cap_st == "tentative"
            else "未核实"
        )
        rec_msg = (
            tr("没有近期记录（不等于不会）")
            if no_rec
            else (tr("有近期记录") if ev_cnt > 0 else None)
        )
        parts = [
            f"{cap_lbl} · {st_lbl}"
            if can_prof
            and cap_lbl
            and cap_st in ("confirmed", "tentative", "unverified")
            else None,
            rec_msg if can_prof else None,
            tr("忙闲未知") if unk else None,
            cross_msg,
        ]
        has_profile_basis = cap_st in ("confirmed", "tentative")
        rec_eligible = has_profile_basis and not no_rec and not blk
        out = WorkCandidateOut(
            employee_id=emp.id,
            display_name=emp.display_name,
            department_id=emp.department_id if can_prof else None,
            department_name=depts.get(emp.department_id)
            if can_prof and emp.department_id
            else None,
            cross_department=cross,
            requires_manager_approval=req_mgr,
            approver_manager_name=mgr_name,
            capability_status=cap_st if can_prof else "none",
            capability_level=cap_lvl if can_prof else None,
            evidence_count=ev_cnt if can_prof else 0,
            no_recent_record=no_rec if can_prof else False,
            needs_mentoring=need_m if can_prof else False,
            default_mentor=mentor,
            availability_unknown=unk,
            baseline_load_percent=base if can_prof else None,
            projected_load_percent=proj if can_prof else None,
            regular_cap_percent=reg if can_prof else None,
            elastic_cap_percent=el if can_prof else None,
            free_days_per_week=free_days,
            needs_sprint_quota=need_sp,
            blocked_over_100=blk,
            overload_reason=_overload_text(
                base, proj, req_alloc, need_sp, blk, redact=not can_prof
            ),
            reason_summary=" · ".join(p for p in parts if p),
        )
        ranked.append(
            (
                (
                    not has_profile_basis,
                    blk,
                    tier,
                    unk,
                    need_sp,
                    cross,
                    -free_pct,
                    emp.display_name,
                    str(emp.id),
                ),
                rec_eligible,
                out,
            )
        )
    ranked.sort(key=lambda x: x[0])
    rec_top: list[WorkCandidateOut] = []
    cands: list[WorkCandidateOut] = []
    for _, elig, cand_out in ranked:
        is_rec = elig and len(rec_top) < 3
        upd = cand_out.model_copy(update={"recommended": is_rec})
        cands.append(upd)
        if is_rec:
            rec_top.append(upd)
    stage = w_map.get(work.parent_work_id) if work.parent_work_id else None
    return WorkCandidatesOut(
        work_id=work.id,
        work_title=work.title,
        stage_title=stage.title if stage else None,
        window_start=ws_d,
        window_end=we_d,
        allocation_percent=req_alloc,
        required_capability_names=req_names,
        recommended=tuple(rec_top),
        candidates=tuple(cands),
    )


def list_available_people(
    principal: Principal,
    session: Session,
    goal_id: UUID,
    *,
    window_start: date | None = None,
    window_end: date | None = None,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
) -> AvailablePeopleOut:
    """List draggable available people (excluding unknown availability) and per-work draft load alerts."""
    _, app_mode, goal, works, emps, vis_emps, depts, mgr_names, g, d_loads = _cand_env(
        principal,
        session,
        goal_id,
        window_start,
        window_end,
        gp=is_authorized_global_planner,
        org_id=org_id,
    )
    ws_d, we_d = window_start or goal.target_start, window_end or goal.target_end
    pool: list[tuple[tuple[Any, ...], AvailablePersonOut]] = []
    for emp in vis_emps:
        unk, base, _, reg, _, free_pct, _, _, free_days = _emp_window_load(
            g, emp.id, ws_d, we_d, 0, None, d_loads
        )
        if unk or free_pct <= 0 or base is None or free_days is None:
            continue
        cross, can_prof, req_mgr, mgr_name = _cross_info(
            principal, emp, app_mode, mgr_names
        )
        pool.append(
            (
                (cross, -free_pct, emp.display_name, str(emp.id)),
                AvailablePersonOut(
                    employee_id=emp.id,
                    display_name=emp.display_name,
                    department_id=emp.department_id if can_prof else None,
                    department_name=(
                        depts.get(emp.department_id)
                        if can_prof and emp.department_id
                        else None
                    ),
                    cross_department=cross,
                    requires_manager_approval=req_mgr,
                    approver_manager_name=mgr_name,
                    free_percent=free_pct,
                    free_days_per_week=free_days,
                    baseline_load_percent=base if can_prof else None,
                    regular_cap_percent=reg if can_prof else None,
                ),
            )
        )
    pool.sort(key=lambda x: x[0])
    vis_set, work_assessments = {e.id for e in vis_emps}, {}
    for w in (x for x in works if not x.is_stage):
        cid = _spec_candidate_id(w)
        wk_by_emp = {
            eid: wks for eid, wks in _work_role_wk_map(w).items() if eid in vis_set
        }
        if not wk_by_emp or cid is None or cid not in vis_set:
            work_assessments[w.id] = WorkDraftAssessmentOut(work_id=w.id)
            continue
        emp, reqs = emps[cid], _work_reqs(w)
        can_prof = can_view_employee(principal, emp)
        p_unk, p_base, p_proj, max_proj = False, None, None, None
        blk_peak, any_red_blk = None, False
        any_unk, any_sp, any_blk, ov_msgs = False, False, False, []
        ordered_emps = [cid, *(eid for eid in wk_by_emp if eid != cid)]
        for teid in ordered_emps:
            if (emp_wks := wk_by_emp.get(teid)) is None:
                continue
            t_req = max(emp_wks.values())
            t_unk, t_base, t_proj, _, _, _, t_sp, t_blk, _ = _emp_window_load(
                g,
                teid,
                w.window_start,
                w.window_end,
                t_req,
                w.id,
                d_loads,
                req_wk_loads=emp_wks,
            )
            t_can = can_view_employee(principal, emps[teid])
            if teid == cid:
                p_unk, p_base, p_proj = t_unk, t_base, t_proj
            if t_can and t_proj is not None:
                max_proj = t_proj if max_proj is None else max(max_proj, t_proj)
            if t_blk:
                if t_can and t_proj is not None:
                    blk_peak = t_proj if blk_peak is None else max(blk_peak, t_proj)
                else:
                    any_red_blk = True
            any_unk, any_sp, any_blk = (
                any_unk or t_unk,
                any_sp or t_sp,
                any_blk or t_blk,
            )
            if msg := _overload_text(
                t_base, t_proj, t_req, t_sp, t_blk, redact=not t_can
            ):
                ov_msgs.append(
                    msg if teid == cid else f"{emps[teid].display_name}：{msg}"
                )
        any_sp = any_sp and not any_blk
        peak_out = (
            (None if any_red_blk else (blk_peak if blk_peak is not None else max_proj))
            if any_blk
            else max_proj
        )
        cross, can_prof, _, mgr_nm = _cross_info(principal, emp, app_mode, mgr_names)
        need_m = can_prof and _cap_eval(g, g.person(str(cid)), reqs)[5]
        mentor = (
            _pick_mentor(
                principal,
                g,
                reqs,
                cid,
                w.window_start,
                w.window_end,
                vis_emps,
                d_loads,
                w.id,
                other_work_loads=_work_role_wk_map(w, ("mentor",)),
            )
            if need_m
            else None
        )
        work_assessments[w.id] = WorkDraftAssessmentOut(
            work_id=w.id,
            candidate_id=cid,
            candidate_name=emp.display_name,
            availability_unknown=p_unk,
            participant_availability_unknown=any_unk,
            baseline_load_percent=p_base if can_prof else None,
            projected_load_percent=p_proj if can_prof else None,
            participant_peak_load_percent=peak_out,
            needs_sprint_quota=any_sp,
            blocked_over_100=any_blk,
            overload_reason="；".join(ov_msgs) if ov_msgs else None,
            cross_department=cross,
            approver_manager_name=mgr_nm,
            needs_mentoring=need_m,
            default_mentor=mentor,
        )
    return AvailablePeopleOut(
        goal_id=goal_id,
        window_start=ws_d,
        window_end=we_d,
        people=tuple(p[1] for p in pool),
        work_assessments=work_assessments,
    )


class PublishPreviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allow_elastic: StrictBool = False


class PublishInviteItemOut(_Out):
    work_id: UUID
    work_title: str
    stage_title: str | None = None
    stage_index: int | None = None
    employee_id: UUID | None = None
    employee_name: str
    role_in_work: str = "execution"
    mentee_name: str | None = None
    allocation_percent: int
    days_per_week: float
    window_start: date
    window_end: date
    cross_department: bool = False
    requires_manager_approval: bool = False
    approver_manager_name: str | None = None
    availability_unknown: bool = False
    needs_sprint_quota: bool = False
    sprint_quota_confirmed: bool = False
    blocked_over_100: bool = False
    overload_reason: str | None = None
    person_redacted: bool = False


class PublishUnassignedWorkOut(_Out):
    work_id: UUID
    work_title: str
    stage_title: str | None = None
    stage_index: int | None = None


class PublishPreviewOut(_Out):
    goal_id: UUID
    goal_title: str
    rejection_mode: Literal["vacate_one", "all_or_nothing"] = "vacate_one"
    can_publish: bool
    blocked_over_100: bool = False
    needs_elastic_confirm: bool = False
    has_sprint_quota: bool = False
    blocking_reasons: tuple[str, ...] = ()
    invitations: tuple[PublishInviteItemOut, ...] = ()
    unassigned_works: tuple[PublishUnassignedWorkOut, ...] = ()
    has_redacted_cross_department: bool = False


class PublishPlanInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rejection_mode: Literal["vacate_one", "all_or_nothing"] = "vacate_one"
    allow_elastic: StrictBool = False
    elastic_reason: str | None = Field(default=None, max_length=500)
    expected_revision: int | None = Field(default=None, strict=True, ge=1)

    @pydantic.field_validator("elastic_reason")
    @classmethod
    def _strip_elastic_reason(cls, v: str | None) -> str | None:
        if v is None:
            return None
        s = v.strip()
        if not s:
            raise ValueError(tr("请填写使用赶工额度的理由"))
        return s


class PublishPlanOut(_Out):
    goal: GoalDetail
    patches: tuple[PatchOut, ...] = ()
    patch_group_id: UUID | None = None
    rejection_mode: Literal["vacate_one", "all_or_nothing"]
    unassigned_work_ids: tuple[UUID, ...] = ()


class PatchAdjustRequestInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(min_length=1, max_length=500)
    suggested_days_per_week: float | None = Field(default=None, ge=0.5, le=5.0)
    suggested_start: date | None = None
    suggested_end: date | None = None

    @pydantic.field_validator("message")
    @classmethod
    def _strip_message(cls, v: str) -> str:
        if not (s := v.strip()):
            raise ValueError(tr("请填写希望调整的说明"))
        return s

    @pydantic.model_validator(mode="after")
    def _check_dates(self) -> PatchAdjustRequestInput:
        if (
            self.suggested_start is not None
            and self.suggested_end is not None
            and self.suggested_end < self.suggested_start
        ):
            raise ValueError(tr("结束日期不能早于开始日期"))
        return self


def _ensure_draft_publishable(
    principal: Principal,
    session: Session,
    goal: cm.CollabGoal,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    u_map: Mapping[UUID, om.Employee | None],
) -> None:
    _require_goal_creator(principal)
    if not _can_edit_goal_target(principal, goal, vis, emps, u_map):
        raise cp.CollabForbidden("无权发出该计划")
    if goal.status != cm.GoalStatus.DRAFT:
        raise HTTPException(status_code=409, detail="仅草稿计划支持检查并发出")
    if graph_store.has_published_records(session, principal.org_id, goal.id):
        raise HTTPException(status_code=409, detail="该计划已发出，不能重复发送")
    if _has_pending_goal_patch(session, principal.org_id, goal.id):
        raise HTTPException(
            status_code=409, detail="当前已有待确认的邀请，请先撤回或等待处理后再发出"
        )


def _stage_lookup(
    goal: cm.CollabGoal, works: Sequence[cm.CollabWork]
) -> dict[UUID, tuple[int, str, str, date, date]]:
    out: dict[UUID, tuple[int, str, str, date, date]] = {}
    for idx, st in enumerate(_project_stages(goal, works), start=1):
        for wid in st.work_ids:
            out[wid] = (idx, st.title, st.stage_goal, st.window_start, st.window_end)
    return out


def _build_publish_plan(
    principal: Principal,
    session: Session,
    goal_id: UUID,
    *,
    allow_elastic: bool = False,
    org_id: UUID | None = None,
) -> tuple[
    cm.CollabGoal,
    list[cm.CollabWork],
    dict[UUID, om.Employee | None],
    PublishPreviewOut,
    list[tuple[UUID, UUID, int, date, date, str, bool]],
]:
    vis, app_mode, goal, works, emps, vis_emps, _, mgr_names, g, d_loads = _cand_env(
        principal, session, goal_id, None, None, gp=False, org_id=org_id
    )
    _, u_map = _people(session, principal.org_id)
    _ensure_draft_publishable(principal, session, goal, vis, emps, u_map)
    vis_set = {e.id for e in vis_emps}
    st_map = _stage_lookup(goal, works)
    invitations: list[PublishInviteItemOut] = []
    unassigned: list[PublishUnassignedWorkOut] = []
    specs: list[tuple[UUID, UUID, int, date, date, str, bool]] = []
    reasons: list[str] = []
    any_blk, any_need_el, any_sp, any_red = False, False, False, False

    def _add_reason(msg: str) -> None:
        if msg not in reasons:
            reasons.append(msg)

    for w in (x for x in works if not x.is_stage):
        st_idx, st_ttl, _, _, _ = st_map.get(
            w.id, (1, goal.title, goal.description, goal.target_start, goal.target_end)
        )
        entries = _work_role_entries(w)
        non_mentors = [r for r in entries if r[4] != "mentor"]
        if not non_mentors:
            unassigned.append(
                PublishUnassignedWorkOut(
                    work_id=w.id,
                    work_title=w.title,
                    stage_title=st_ttl,
                    stage_index=st_idx,
                )
            )
            continue
        me = emps.get(non_mentors[0][0])
        m_nm = (
            me.display_name
            if me is not None and _can(principal, vis, me, False)
            else None
        )
        sp = w.draft_spec if isinstance(w.draft_spec, Mapping) else {}
        sp_conf = sp.get("sprint_quota_confirmed") is True
        wk_by_emp = _work_role_wk_map(w)
        for eid, pct, sd, ed, role in entries:
            emp = emps.get(eid)
            bkw: dict[str, Any] = {
                "work_id": w.id,
                "work_title": w.title,
                "stage_title": st_ttl,
                "stage_index": st_idx,
                "role_in_work": role,
                "mentee_name": m_nm if role == "mentor" else None,
                "allocation_percent": pct,
                "days_per_week": round(pct / 20, 1),
                "window_start": sd,
                "window_end": ed,
            }
            if (
                emp is None
                or emp.employment_status != om.EmploymentStatus.ACTIVE
                or eid not in vis_set
            ):
                any_red = True
                _add_reason(tr("存在不可见或已离职的成员，请重新选择后再发出"))
                invitations.append(
                    PublishInviteItemOut(
                        **bkw,
                        employee_name=tr("其他部门成员（细节已隐藏）"),
                        person_redacted=True,
                    )
                )
                continue
            emp_wks = wk_by_emp.get(eid)
            t_req = max(emp_wks.values()) if emp_wks else pct
            unk, base, proj, _, _, _, need_sp, blk, _ = _emp_window_load(
                g, eid, sd, ed, t_req, w.id, d_loads, req_wk_loads=emp_wks
            )
            cross, can_prof, req_mgr, mgr_nm = _cross_info(
                principal, emp, app_mode, mgr_names
            )
            if eid == principal.employee_id:
                pri, dlg = routing.review_participants(session, principal.org_id, eid)
                non_prop = (set(pri) | set(dlg)) - (
                    {principal.user_id} if principal.user_id else set()
                )
                if not non_prop:
                    _add_reason(
                        tr("你本人没有可审批的上级或管理员，无法替自己发出邀请")
                    )
                else:
                    req_mgr = True
                    mgr_nm = next(
                        (
                            me2.display_name
                            for u in sorted(non_prop, key=str)
                            if (me2 := u_map.get(u)) is not None
                        ),
                        None,
                    )
            ov_msg = _overload_text(
                base, proj, t_req, need_sp, blk, redact=not can_prof
            )
            if blk:
                any_blk = True
                _add_reason(
                    f"{emp.display_name} · {w.title}：{ov_msg or tr('负荷已超 100%，不能发出')}"
                )
            elif need_sp:
                any_sp = True
                if not allow_elastic:
                    any_need_el = True
                    _add_reason(
                        f"{emp.display_name} · {w.title}：{ov_msg or tr('需明确勾选「用赶工额度」')}"
                    )
            invitations.append(
                PublishInviteItemOut(
                    **bkw,
                    employee_id=eid,
                    employee_name=emp.display_name,
                    cross_department=cross,
                    requires_manager_approval=req_mgr,
                    approver_manager_name=mgr_nm,
                    availability_unknown=unk,
                    needs_sprint_quota=need_sp,
                    sprint_quota_confirmed=sp_conf,
                    blocked_over_100=blk,
                    overload_reason=ov_msg,
                )
            )
            specs.append((w.id, eid, pct, sd, ed, role, bool(need_sp or allow_elastic)))

    rm_val: Literal["vacate_one", "all_or_nothing"] = (
        "all_or_nothing" if goal.rejection_mode == "all_or_nothing" else "vacate_one"
    )
    preview = PublishPreviewOut(
        goal_id=goal.id,
        goal_title=goal.title,
        rejection_mode=rm_val,
        can_publish=not reasons and not any_blk and not any_need_el,
        blocked_over_100=any_blk,
        needs_elastic_confirm=any_need_el,
        has_sprint_quota=any_sp,
        blocking_reasons=tuple(reasons),
        invitations=tuple(invitations),
        unassigned_works=tuple(unassigned),
        has_redacted_cross_department=any_red,
    )
    return goal, works, u_map, preview, specs


def publish_preview(
    principal: Principal,
    session: Session,
    goal_id: UUID,
    body: PublishPreviewInput | None = None,
    *,
    org_id: UUID | None = None,
) -> PublishPreviewOut:
    """Preview invitees, gap warnings, and overload gates before publishing a plan."""
    _, _, _, preview, _ = _build_publish_plan(
        principal,
        session,
        goal_id,
        allow_elastic=body.allow_elastic if body else False,
        org_id=org_id,
    )
    return preview


def publish_goal(
    principal: Principal,
    session: Session,
    goal_id: UUID,
    body: PublishPlanInput,
    *,
    org_id: UUID | None = None,
) -> PublishPlanOut:
    """Publish a draft plan into independent (vacate_one) or grouped (all_or_nothing) patches."""
    _setup(principal, session, org_id)
    oid, CG = principal.org_id, cm.CollabGoal
    locked = session.exec(
        select(CG).where(CG.org_id == oid, CG.id == goal_id).with_for_update()
    ).one_or_none()
    if locked is None:
        raise commit_gate.CollabNotFound()
    if body.expected_revision is not None and locked.revision != body.expected_revision:
        raise HTTPException(status_code=409, detail="计划已被其他人更新，请刷新后重试")
    goal, works, u_map, preview, specs = _build_publish_plan(
        principal, session, goal_id, allow_elastic=body.allow_elastic, org_id=org_id
    )
    if not preview.can_publish:
        code = "over_capacity" if preview.blocked_over_100 else "needs_elastic_confirm"
        msg = (
            preview.blocking_reasons[0]
            if preview.blocking_reasons
            else tr("当前计划存在阻塞问题，暂无法发出")
        )
        raise HTTPException(status_code=422, detail={"code": code, "message": msg})
    if preview.has_sprint_quota and body.allow_elastic and not body.elastic_reason:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "needs_elastic_reason",
                "message": tr("使用赶工额度须先填写理由"),
            },
        )
    goal.rejection_mode = body.rejection_mode
    for w in works:
        if not w.is_stage and w.draft_spec is not None:
            w.draft_spec = None
            session.add(w)
    commit_gate._lock_emps(session, oid, {eid for _, eid, _, _, _, _, _ in specs})
    proposer_emp = u_map.get(principal.user_id) if principal.user_id else None
    prop_name = proposer_emp.display_name if proposer_emp else tr("项目负责人")
    if body.elastic_reason:
        notice = bilingual(
            "{name} 邀请你参加「{title}」，请在收件箱确认。赶工额度理由：{reason}",
            name=prop_name,
            title=goal.title,
            reason=body.elastic_reason,
        )
    else:
        notice = bilingual(
            "{name} 邀请你参加「{title}」，请在收件箱确认。",
            name=prop_name,
            title=goal.title,
        )
    patch_note = (
        f"{goal.title} · {tr('赶工额度理由')}：{body.elastic_reason}"
        if body.elastic_reason
        else goal.title
    )
    patch_objs: list[cm.CollabPatch] = []
    patches_in: list[tuple[sc.GraphPatch, bool]] = [
        (
            sc.GraphPatch(
                ops=(
                    sc.UpsertCommitment(
                        sc.CommitmentEdge(
                            str(uuid4()), str(eid), str(wid), pct, sd, ed, role
                        )
                    ),
                ),
                note=patch_note,
            ),
            el and bool(body.elastic_reason),
        )
        for wid, eid, pct, sd, ed, role, el in specs
    ]
    if body.rejection_mode == "vacate_one" or len(patches_in) <= 1:
        if body.rejection_mode == "vacate_one" or not patches_in:
            goal.status = cm.GoalStatus.ACTIVE
    goal.revision += 1
    session.add(goal)
    session.flush()
    if body.rejection_mode == "vacate_one" or len(patches_in) <= 1:
        patch_objs = [
            commit_gate.propose_patch(
                principal,
                session,
                goal.id,
                gp_patch,
                allow_elastic=el,
                kind=cm.PatchKind.PROPOSE,
                custom_notice=notice,
                allow_unknown_workload=True,
            )
            for gp_patch, el in patches_in
        ]
    else:
        grp_specs = [
            commit_gate.PatchGroupMemberSpec(patch=gp_patch, goal_id=goal.id)
            for gp_patch, _ in patches_in
        ]
        patch_objs = commit_gate.propose_patch_group(
            principal,
            session,
            grp_specs,
            allow_elastic=any(el for _, el in patches_in),
            allow_same_goal=True,
            custom_notices=[notice] * len(grp_specs),
            allow_unknown_workload=True,
        )
    audit_details: dict[str, JsonValue] = {
        "rejection_mode": body.rejection_mode,
        "invitation_count": len(patch_objs),
        "unassigned_count": len(preview.unassigned_works),
    }
    if body.elastic_reason:
        audit_details["elastic_reason"] = body.elastic_reason
    record_audit(
        session,
        org_id=oid,
        actor_type=principal.actor_type,
        actor_id=str(principal.user_id) if principal.user_id else None,
        action="collab.goal_published",
        target_type="collab_goal",
        target_id=str(goal.id),
        details=audit_details,
    )
    grp_id = patch_objs[0].patch_group_id if patch_objs else None
    return PublishPlanOut(
        goal=get_goal_detail(principal, session, goal.id, plan_scope=True),
        patches=tuple(get_patch_detail(principal, session, p.id) for p in patch_objs),
        patch_group_id=grp_id,
        rejection_mode=body.rejection_mode,
        unassigned_work_ids=tuple(u.work_id for u in preview.unassigned_works),
    )


def get_inbox_patch_invitation(
    principal: Principal, session: Session, patch_id: UUID
) -> InboxCollabInvitationDetail | None:
    """Build structured invitation card projection for a collab_patch inbox item."""
    try:
        pout = get_patch_detail(principal, session, patch_id)
    except commit_gate.CollabNotFound:
        return None
    oid, vis = principal.org_id, _setup(principal, session, None)
    emps, _ = _people(session, oid)
    goal = (
        session.exec(
            select(cm.CollabGoal).where(
                cm.CollabGoal.org_id == oid, cm.CollabGoal.id == pout.goal_id
            )
        ).one_or_none()
        if pout.goal_id
        else None
    )
    works = (
        _grows(
            session,
            cm.CollabWork,
            oid,
            goal.id,
            col(cm.CollabWork.sort_order),
            col(cm.CollabWork.id),
        )
        if goal
        else []
    )
    w_map, st_map = (
        {w.id: w for w in works},
        (_stage_lookup(goal, works) if goal else {}),
    )
    mentors_by_w: dict[UUID, tuple[UUID, float]] = {}
    mentees_by_w: dict[UUID, UUID] = {}
    active_cmts: list[cm.CollabCommitment] = []
    if goal is not None:

        def _reg_role(
            wid_x: UUID | None, pid_x: UUID | None, rl: object, pct_x: object
        ) -> None:
            if not (wid_x and pid_x):
                return
            if rl == "mentor":
                days = round(int(pct_x) / 20, 1) if isinstance(pct_x, int) else 0.5
                mentors_by_w.setdefault(wid_x, (pid_x, days))
            else:
                mentees_by_w.setdefault(wid_x, pid_x)

        for c in _grows(
            session, cm.CollabCommitment, oid, goal.id, col(cm.CollabCommitment.id)
        ):
            if c.status == cm.CommitmentStatus.ACTIVE:
                active_cmts.append(c)
                _reg_role(
                    c.work_id, c.employee_id, c.role_in_work, c.allocation_percent
                )
        for op in (
            o
            for pp in session.exec(
                select(cm.CollabPatch).where(
                    cm.CollabPatch.org_id == oid,
                    cm.CollabPatch.goal_id == goal.id,
                    cm.CollabPatch.status == cm.PatchStatus.PENDING,
                )
            ).all()
            for o in pp.ops
        ):
            if op.get("op") == "upsert_commitment" and isinstance(
                cm_d := op.get("commitment"), Mapping
            ):
                _reg_role(
                    _opt_str_uuid(cm_d.get("work_id")),
                    _opt_str_uuid(cm_d.get("person_id")),
                    cm_d.get("role_in_work"),
                    cm_d.get("allocation_percent"),
                )

    def _vis_name(eid: UUID | None) -> str | None:
        if eid is None or (e := emps.get(eid)) is None:
            return None
        return (
            e.display_name
            if _can(principal, vis, e, False)
            else tr("其他部门成员（细节已隐藏）")
        )

    patch_row = session.exec(
        select(cm.CollabPatch).where(
            cm.CollabPatch.org_id == oid, cm.CollabPatch.id == patch_id
        )
    ).one_or_none()
    raw_meta = patch_codec.extract_patch_meta(patch_row.ops) if patch_row else {}
    raw_ec = raw_meta.get("expected_commitments")
    exp_c_map = {
        cid_e: ec
        for ec in (raw_ec if isinstance(raw_ec, list) else ())
        if isinstance(ec, Mapping) and isinstance(cid_e := ec.get("commitment_id"), str)
    }
    my_roles = set(pout.my_pending_roles)
    is_self = cm.ApprovalRole.SELF_CONSENT in my_roles
    is_mgr = cm.ApprovalRole.MANAGER_OF_PERSON in my_roles
    is_goal_owner = cm.ApprovalRole.GOAL_OWNER in my_roles

    items: list[InboxCollabInvitationItem] = []
    my_wks: dict[date, int] = defaultdict(int)
    raw_cc = raw_meta.get("cancel_commitments")
    own_cids: set[str] = {
        str(cc_d["commitment_id"])
        for cc_d in (raw_cc if isinstance(raw_cc, list) else ())
        if isinstance(cc_d, Mapping)
        and cc_d.get("commitment_id")
        and (
            not principal.employee_id
            or cc_d.get("employee_id") == str(principal.employee_id)
        )
    }
    pre_cmts: dict[str, tuple[UUID, UUID, date, date, int, str]] = {}
    min_sd: date | None = None
    max_ed: date | None = None
    omit_cur = False

    def _parse_snap(raw: object) -> tuple[date, date, int] | None:
        if isinstance(raw, tuple) and len(raw) == 3:
            return cast(tuple[date, date, int], raw)
        if not isinstance(raw, Mapping) or not isinstance(
            pct_s := raw.get("allocation_percent"), int
        ):
            return None
        return (
            date.fromisoformat(str(raw["start_date"])),
            date.fromisoformat(str(raw["end_date"])),
            pct_s,
        )

    def _fallback_rows(
        raw_ops_src: Sequence[Mapping[str, Any]], *, legacy_committed: bool = False
    ) -> list[dict[str, Any]]:
        nonlocal omit_cur
        out_r, shift_wids = list[dict[str, Any]](), set[UUID]()
        mods = {
            "shift_work_window",
            "inject_rt_feedback",
            "remove_commitment",
            "remove_work",
            "split_work",
            "merge_works",
        }
        has_mod = any(o.get("op") in mods for o in raw_ops_src)
        is_adj = patch_row is not None and patch_row.kind == cm.PatchKind.ADJUST
        for o in raw_ops_src:
            ok_op = o.get("op")
            is_sh = ok_op == "shift_work_window" or (
                ok_op == "inject_rt_feedback" and o.get("kind") == "work_delay"
            )
            if (
                is_sh
                and o.get("shift_commitments", True)
                and (ws_id := _opt_str_uuid(o.get("work_id")))
            ):
                shift_wids.add(ws_id)
            if ok_op != "upsert_commitment" or not isinstance(
                cm_o := o.get("commitment"), Mapping
            ):
                continue
            rcid = str(cm_o.get("commitment_id") or "")
            wk_o = (
                w_map.get(wid_o)
                if (wid_o := _opt_str_uuid(cm_o.get("work_id")))
                else None
            )
            sd_o = _opt_date(
                cm_o.get("start_date"), wk_o.window_start if wk_o else date.today()
            )
            ed_o = _opt_date(cm_o.get("end_date"), wk_o.window_end if wk_o else sd_o)
            ep_o = exp_c_map.get(rcid)
            if legacy_committed and ep_o is None and (has_mod or is_adj):
                omit_cur = True
            a_v = (
                (sd_o, ed_o, pct_o)
                if isinstance(pct_o := cm_o.get("allocation_percent"), int)
                else None
            )
            out_r.append(
                {
                    "commitment_id": rcid,
                    "employee_id": str(cm_o.get("person_id") or ""),
                    "work_id": str(cm_o.get("work_id") or ""),
                    "role_in_work": str(cm_o.get("role_in_work") or "execution"),
                    "work_title": str(cm_o.get("work_title") or ""),
                    "from_upsert": True,
                    "before": ep_o,
                    "after": a_v,
                }
            )
        if legacy_committed and shift_wids and not out_r:
            omit_cur = True
            for c_r in active_cmts:
                if c_r.work_id in shift_wids:
                    out_r.append(
                        {
                            "commitment_id": str(c_r.id),
                            "employee_id": str(c_r.employee_id),
                            "work_id": str(c_r.work_id),
                            "role_in_work": c_r.role_in_work or "execution",
                            "work_title": "",
                            "from_upsert": False,
                            "before": exp_c_map.get(str(c_r.id)),
                            "after": (
                                c_r.start_date,
                                c_r.end_date,
                                c_r.allocation_percent,
                            ),
                        }
                    )
        return out_r

    diff_rows: Sequence[Mapping[str, Any]]
    if pout.status == cm.PatchStatus.COMMITTED:
        if isinstance(raw_cd := raw_meta.get("committed_diff"), list):
            diff_rows = [r for r in raw_cd if isinstance(r, Mapping)]
        else:
            diff_rows = _fallback_rows(
                patch_row.ops if patch_row is not None else pout.ops,
                legacy_committed=True,
            )
    elif patch_row is not None:
        try:
            gp_dec = patch_codec.decode_patch(patch_row.ops)
            bg = graph_store.load_world_graph(
                session,
                oid,
                goal_ids=(goal.id,) if goal else (),
                include_pending_holds=False,
            )
            diff_rows = patch_codec.diff_patch_commitments(bg, gp_dec)[0]
        except patch_codec.PatchInvalid, sc.PatchError:
            diff_rows = _fallback_rows(pout.ops)
    else:
        diff_rows = _fallback_rows(pout.ops)

    has_own_shift = bool(
        principal.employee_id
        and any(
            not r.get("from_upsert")
            and r.get("after") is not None
            and _opt_str_uuid(r.get("employee_id")) == principal.employee_id
            for r in diff_rows
        )
    )
    seen_red_wids: set[str] = set()
    for row in diff_rows:
        cid_x = str(row.get("commitment_id") or "")
        eid_x = _opt_str_uuid(row.get("employee_id"))
        wid_x = _opt_str_uuid(row.get("work_id"))
        role_x = str(row.get("role_in_work") or "execution")
        is_own = principal.employee_id is not None and eid_x == principal.employee_id
        b_snap = _parse_snap(row.get("before"))
        a_snap = _parse_snap(row.get("after"))
        if a_snap is None:
            if is_own and cid_x:
                own_cids.add(cid_x)
                if b_snap is not None and wid_x and principal.employee_id:
                    pre_cmts[cid_x] = (
                        principal.employee_id,
                        wid_x,
                        b_snap[0],
                        b_snap[1],
                        b_snap[2],
                        role_x,
                    )
            continue
        emp_c = emps.get(eid_x) if eid_x else None
        if not row.get("from_upsert"):
            if is_self and not (is_mgr or is_goal_owner):
                if not is_own:
                    continue
            else:
                mgr_or_owner = (
                    is_mgr or is_goal_owner or (not my_roles and not has_own_shift)
                )
                can_see = emp_c is not None and (
                    principal.is_org_admin
                    or manages_department(principal, emp_c.department_id)
                    or (is_goal_owner and _can(principal, vis, emp_c, False))
                )
                if not (is_own or (mgr_or_owner and can_see)):
                    continue
            red_x, subj_x = False, _vis_name(eid_x)
        else:
            can_u = emp_c is not None and _can(principal, vis, emp_c, False)
            red_x = not can_u
            subj_x = emp_c.display_name if (can_u and emp_c is not None) else None
        if red_x:
            rk_w = str(wid_x or row.get("work_id") or "")
            if rk_w in seen_red_wids:
                continue
            seen_red_wids.add(rk_w)
        wk_row = w_map.get(wid_x) if wid_x else None
        st_idx, st_ttl, st_goal, st_start, st_end = (
            st_map.get(wid_x, (None, None, None, None, None))
            if wid_x
            else (None, None, None, None, None)
        )
        if st_ttl is None and goal is not None:
            st_ttl, st_goal, st_start, st_end = (
                goal.title,
                goal.description,
                goal.target_start,
                goal.target_end,
            )
        w_ttl = str(row.get("work_title") or "") or (
            wk_row.title if wk_row else tr("协作工作")
        )
        if red_x:
            items.append(
                InboxCollabInvitationItem(
                    work_id=wid_x,
                    work_title=w_ttl,
                    stage_index=st_idx,
                    stage_title=st_ttl,
                    stage_goal=st_goal or None,
                    stage_start=st_start,
                    stage_end=st_end,
                    role_in_work="execution",
                    person_redacted=True,
                )
            )
            continue
        sd_x, ed_x, pct_x = a_snap
        m_info = mentors_by_w.get(wid_x) if (wid_x and role_x != "mentor") else None
        m_emp = emps.get(m_info[0]) if m_info else None
        m_vis = m_emp is not None and _can(principal, vis, m_emp, False)
        me_eid = mentees_by_w.get(wid_x) if (wid_x and role_x == "mentor") else None
        show_prev = b_snap is not None and (b_snap[0], b_snap[1]) != (sd_x, ed_x)
        items.append(
            InboxCollabInvitationItem(
                work_id=wid_x,
                work_title=w_ttl,
                stage_index=st_idx,
                stage_title=st_ttl,
                stage_goal=st_goal or None,
                stage_start=st_start,
                stage_end=st_end,
                previous_window_start=b_snap[0] if (show_prev and b_snap) else None,
                previous_window_end=b_snap[1] if (show_prev and b_snap) else None,
                window_start=sd_x,
                window_end=ed_x,
                role_in_work=role_x,
                days_per_week=round(pct_x / 20, 1),
                allocation_percent=pct_x,
                mentor_name=_vis_name(m_info[0]) if m_info is not None else None,
                mentor_days_per_week=(
                    m_info[1] if (m_info is not None and m_vis) else None
                ),
                mentee_name=_vis_name(me_eid) if me_eid else None,
                subject_employee_name=subj_x,
                person_redacted=False,
                is_own=is_own,
                is_shift=not row.get("from_upsert"),
            )
        )
        if is_own:
            if cid_x:
                own_cids.add(cid_x)
                if b_snap is not None and wid_x and principal.employee_id:
                    pre_cmts[cid_x] = (
                        principal.employee_id,
                        wid_x,
                        b_snap[0],
                        b_snap[1],
                        b_snap[2],
                        role_x,
                    )
            min_sd = sd_x if min_sd is None else min(min_sd, sd_x)
            max_ed = ed_x if max_ed is None else max(max_ed, ed_x)
            for wk in sc.iter_weeks(sd_x, ed_x) or (sc.week_start(sd_x),):
                my_wks[wk] += pct_x

    load_kw: dict[str, Any] = {
        "workload_unknown": False,
        "overloaded": False,
        "needs_sprint_quota": False,
    }
    if principal.employee_id and my_wks and min_sd is not None and max_ed is not None:
        g = graph_store.load_world_graph(
            session,
            oid,
            goal_ids=(goal.id,) if goal else (),
            window_start=min_sd,
            window_end=max_ed,
            include_pending_holds=False,
        )
        g_aft = (
            replace(
                g,
                commitments=tuple(
                    r for r in g.commitments if r.commitment_id not in own_cids
                ),
                people=tuple(
                    replace(
                        p,
                        active_commitments=tuple(
                            r
                            for r in p.active_commitments
                            if r.commitment_id not in own_cids
                        ),
                    )
                    if any(r.commitment_id in own_cids for r in p.active_commitments)
                    else p
                    for p in g.people
                ),
            )
            if own_cids
            else g
        )
        if pout.status != cm.PatchStatus.COMMITTED:
            g_cur = g
        elif pre_cmts:
            rest = tuple(
                sc.CommitmentEdge(ck, str(ek), str(wk_), pk, sk, ek_d, rk)
                for ck, (ek, wk_, sk, ek_d, pk, rk) in pre_cmts.items()
            )
            g_cur = replace(
                g_aft,
                commitments=(*g_aft.commitments, *rest),
                people=tuple(
                    replace(p, active_commitments=(*p.active_commitments, *rest))
                    if p.person_id == str(principal.employee_id)
                    else p
                    for p in g_aft.people
                ),
            )
        else:
            g_cur = g_aft
        req_peak = max(my_wks.values())
        cur_unk, cur_pct, *_ = _emp_window_load(
            g_cur,
            principal.employee_id,
            min_sd,
            max_ed,
            0,
            None,
            {},
            req_wk_loads=dict.fromkeys(my_wks, 0),
        )
        aft_unk, _, aft_pct, _, _, _, need_sp, ov, _ = _emp_window_load(
            g_aft,
            principal.employee_id,
            min_sd,
            max_ed,
            req_peak,
            None,
            {},
            req_wk_loads=my_wks,
        )
        wl_unk = cur_unk or aft_unk
        load_kw = {
            "workload_unknown": wl_unk,
            "current_percent": None if (wl_unk or omit_cur) else cur_pct,
            "current_days_per_week": (
                None
                if (wl_unk or omit_cur or cur_pct is None)
                else round(cur_pct / 20, 1)
            ),
            "added_days_per_week": round(req_peak / 20, 1),
            "after_percent": None if wl_unk else aft_pct,
            "after_days_per_week": (
                None if (wl_unk or aft_pct is None) else round(aft_pct / 20, 1)
            ),
            "overloaded": ov,
            "needs_sprint_quota": need_sp,
        }
    my_dec, my_reason = next(
        (
            (a.decision, a.reason)
            for a in reversed(pout.approvals)
            if not a.is_redacted
            and (
                a.approver_user_id == principal.user_id
                or (
                    a.approval_role == cm.ApprovalRole.SELF_CONSENT
                    and a.subject_employee_id == principal.employee_id
                )
            )
        ),
        (None, None),
    )
    return InboxCollabInvitationDetail(
        patch_id=pout.id,
        goal_id=pout.goal_id,
        goal_title=pout.goal_title or (pout.new_goal.title if pout.new_goal else ""),
        proposer_name=pout.proposed_by_name or tr("同事"),
        patch_status=pout.status.value,
        fail_reason=pout.fail_reason,
        can_decide=bool(my_roles)
        and pout.status == cm.PatchStatus.PENDING
        and bool(items),
        is_self_consent=is_self,
        is_manager_approval=is_mgr,
        is_group=pout.patch_group_id is not None,
        allow_elastic=pout.allow_elastic,
        my_decision=my_dec,
        my_rejection_reason=my_reason,
        items=items,
        **load_kw,
    )


def request_patch_adjust(
    principal: Principal,
    session: Session,
    patch_id: UUID,
    body: PatchAdjustRequestInput,
) -> PatchOut:
    """Send a non-binding schedule/effort adjustment suggestion from the invitee to the proposer."""
    require_enabled(principal, session)
    commit_gate._require_web_user(
        principal, "web", "System accounts cannot request adjustments"
    )
    oid, CP_m, CG, PA = (
        principal.org_id,
        cm.CollabPatch,
        cm.CollabGoal,
        cm.CollabPatchApproval,
    )
    patch = session.exec(
        select(CP_m).where(CP_m.org_id == oid, CP_m.id == patch_id)
    ).one_or_none()
    if patch is None:
        raise commit_gate.CollabNotFound()
    if patch.status != cm.PatchStatus.PENDING:
        raise commit_gate.PatchConflict("仅待确认的邀请可发送时间调整建议")
    goal = (
        session.exec(
            select(CG).where(CG.org_id == oid, CG.id == patch.goal_id)
        ).one_or_none()
        if patch.goal_id
        else None
    )
    apps = list(
        session.exec(select(PA).where(PA.org_id == oid, PA.patch_id == patch.id)).all()
    )
    if cm.ApprovalRole.SELF_CONSENT not in _pending_roles_for(
        principal, session, patch, goal, apps, utc_now()
    ):
        raise cp.CollabForbidden("仅受邀本人可发起时间调整建议")
    _, u_map = _people(session, oid)
    sender = u_map.get(principal.user_id) if principal.user_id else None
    sender_name = sender.display_name if sender else tr("受邀成员")
    ng = patch.new_goal_payload
    g_title = (
        goal.title
        if goal
        else (
            commit_gate.NewGoalDraftInput.model_validate(ng).title
            if ng
            else tr("协作计划")
        )
    )
    d_zh, d_en = (
        bilingual("建议每周 {days:g} 天", days=body.suggested_days_per_week)
        if body.suggested_days_per_week is not None
        else ("", "")
    )
    rng = (
        f"{body.suggested_start or ''} → {body.suggested_end or ''}".strip(" →")
        if (body.suggested_start or body.suggested_end)
        else ""
    )
    ex_zh = "；".join(x for x in (d_zh, rng) if x)
    ex_en = "; ".join(x for x in (d_en, rng) if x)
    tmpl = "{sender} 希望调整「{title}」的时间或投入：{detail}"
    msg_zh, _ = bilingual(
        tmpl,
        sender=sender_name,
        title=g_title,
        detail=body.message + (f"（{ex_zh}）" if ex_zh else ""),
    )
    _, msg_en = bilingual(
        tmpl,
        sender=sender_name,
        title=g_title,
        detail=body.message + (f" ({ex_en})" if ex_en else ""),
    )
    add_item(
        session,
        InboxItem(
            org_id=oid,
            recipient_user_id=patch.proposed_by_user_id,
            kind=InboxKind.CAPACITY,
            target_type=InboxTargetType.COLLAB_PATCH_ADJUST,
            target_id=patch.id,
            message=msg_zh,
            message_en=msg_en,
        ),
    )
    record_audit(
        session,
        org_id=oid,
        actor_type=principal.actor_type,
        actor_id=str(principal.user_id) if principal.user_id else None,
        action="collab.patch_adjust_requested",
        target_type="collab_patch",
        target_id=str(patch.id),
        details={"goal_id": str(patch.goal_id) if patch.goal_id else None},
    )
    return get_patch_detail(principal, session, patch.id)


def get_inbox_patch_roles(
    principal: Principal, session: Session, patch_ids: Collection[UUID]
) -> dict[UUID, tuple[bool, bool]]:
    """Viewer's open roles per pending patch as (self_consent, any other approval).

    One batch of lookups for the whole page, however many patches it holds.
    """
    if (
        not patch_ids
        or principal.actor_type != ActorKind.USER
        or principal.user_id is None
    ):
        return {}
    oid, now, CP = principal.org_id, utc_now(), cm.CollabPatch
    patches = session.exec(
        select(CP).where(
            CP.org_id == oid,
            col(CP.id).in_(sorted(patch_ids)),
            CP.status == cm.PatchStatus.PENDING,
            CP.proposed_by_user_id != principal.user_id,
            col(CP.hold_expires_at).is_(None) | (col(CP.hold_expires_at) > now),
        )
    ).all()
    if not patches:
        return {}
    goal_ids = sorted({r.goal_id for r in patches if r.goal_id is not None})
    goals = (
        {
            g.id: g
            for g in session.exec(
                select(cm.CollabGoal).where(
                    cm.CollabGoal.org_id == oid, col(cm.CollabGoal.id).in_(goal_ids)
                )
            ).all()
        }
        if goal_ids
        else {}
    )
    amap: dict[UUID, list[cm.CollabPatchApproval]] = defaultdict(list)
    for a in session.exec(
        select(cm.CollabPatchApproval).where(
            cm.CollabPatchApproval.org_id == oid,
            col(cm.CollabPatchApproval.patch_id).in_([r.id for r in patches]),
        )
    ).all():
        amap[a.patch_id].append(a)
    # Draft-goal ids depend on a patch's position inside its group.
    group_ids = sorted({r.patch_group_id for r in patches if r.patch_group_id})
    group_pos: dict[UUID, int] = {}
    if group_ids:
        per_group: dict[UUID, int] = defaultdict(int)
        for pid, gid in session.exec(
            select(CP.id, CP.patch_group_id)
            .where(CP.org_id == oid, col(CP.patch_group_id).in_(group_ids))
            .order_by(col(CP.created_at), col(CP.id))
        ).all():
            assert gid is not None
            group_pos[pid] = per_group[gid]
            per_group[gid] += 1
    cand: list[_PatchCand] = []
    drafts: dict[UUID, commit_gate.NewGoalDraftInput] = {}
    for r in patches:
        apps = amap.get(r.id, [])
        if any(a.decision == cm.ApprovalDecision.REJECTED for a in apps):
            continue
        try:
            dec = patch_codec.decode_patch(r.ops)
            if r.goal_id is not None:
                if (goal := goals.get(r.goal_id)) is None:
                    continue
                patch_codec.validate_patch_scope(goal.id, dec)
                owner, window = goal.owner_user_id, (goal.target_start, goal.target_end)
            else:
                patch_codec.validate_patch_scope(None, dec)
                ng = commit_gate.NewGoalDraftInput.model_validate(r.new_goal_payload)
                dg = commit_gate._draft_goal_uuid(
                    oid,
                    ng,
                    salt=commit_gate._draft_goal_salt(
                        r.patch_group_id is not None, group_pos.get(r.id, 0)
                    ),
                )
                drafts[dg] = ng
                dec = commit_gate._rebind_patch_goal(dec, dg)
                owner, window = r.proposed_by_user_id, (ng.target_start, ng.target_end)
        except patch_codec.PatchInvalid, sc.PatchError, ValueError, cp.CollabForbidden:
            continue
        cand.append((r, owner, window, dec, apps))
    if not cand:
        return {}
    states = _evaluate_patches(
        session, oid, cand, goals, list(drafts.items()), now, principal
    )
    sc_role = cm.ApprovalRole.SELF_CONSENT
    return {
        pid: (sc_role in roles, any(x != sc_role for x in roles))
        for pid, (_, _, roles) in states.items()
    }


register_collab_invitation_provider(get_inbox_patch_invitation)
register_collab_roles_provider(get_inbox_patch_roles)
