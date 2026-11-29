"""Dual-policy shell (VisibilityPolicy + ApprovalPolicy) around scheduling_core."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from enum import StrEnum
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict
from sqlmodel import Session, col, select

from app.authz.principal import Principal
from app.domains import scheduling_core as sc
from app.domains.org.models import Employee, EmploymentStatus, OrgMembership
from app.domains.review import routing
from app.models import User


class CollabForbidden(HTTPException):
    """Raised when a collaboration action violates tenant, visibility, or approval rules."""

    def __init__(self, detail: str = "无权执行此协作操作") -> None:
        super().__init__(status_code=403, detail=detail)


class SelfApprovalForbidden(CollabForbidden):
    """Raised when an actor attempts to approve their own proposal or request (E21/E39(2))."""

    def __init__(self, detail: str = "任何人都不能批准自己的请求") -> None:
        super().__init__(detail=detail)


class VisibilityMode(StrEnum):
    OPEN = "open"
    DEPARTMENT_SCOPED = "department_scoped"


class ApprovalMode(StrEnum):
    DIRECT_CONSENT = "direct_consent"
    MANAGER_ROUTED = "manager_routed"


class ApprovalRole(StrEnum):
    GOAL_OWNER = "goal_owner"
    SELF_CONSENT = "self_consent"
    MANAGER_OF_PERSON = "manager_of_person"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class SchedulePhase(_Frozen):
    start_date: date
    end_date: date
    label: str = ""


class VisiblePersonDetail(_Frozen):
    employee_id: UUID
    employee_department_id: UUID | None = None
    display_name: str
    matched_capabilities: tuple[str, ...] = ()
    weekly_loads: tuple[tuple[date, int], ...] = ()


class CandidatePersonInput(VisiblePersonDetail):
    employee_org_id: UUID
    independent_sources: tuple[str, ...] | None = None


class FeasibilityProjection(_Frozen):
    withheld: bool
    conclusion: str | None
    schedule_phases: tuple[SchedulePhase, ...] = ()
    visible_people: tuple[VisiblePersonDetail, ...] = ()
    matched_count: int | None = None
    has_redacted_cross_department: bool = False


class RedactedApprovalDecision(_Frozen):
    decision: str
    reason: str | None = None
    is_redacted: bool = False


@dataclass(frozen=True, slots=True)
class RequiredApproval:
    approval_role: ApprovalRole
    subject_employee_id: UUID | None
    eligible_user_ids: frozenset[UUID]
    delegated_user_ids: frozenset[UUID] = frozenset()


@dataclass(frozen=True, slots=True)
class ApprovalPlan:
    mode: ApprovalMode
    required_approvals: tuple[RequiredApproval, ...]
    can_direct_commit: bool
    touched_employee_ids: frozenset[UUID]
    within_goal_window: bool


def _src_keys(hidden: Sequence[CandidatePersonInput]) -> set[str]:
    return {
        s
        for c in hidden
        for s in (
            (f"p:{c.employee_id}",)
            if c.independent_sources is None
            else c.independent_sources
        )
    }


def _to_uuid(raw: str) -> UUID:
    try:
        return UUID(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid employee UUID in graph/patch: {raw!r}") from exc


def _analyze_patch(
    graph: sc.WorldGraph, patch: sc.GraphPatch, win: tuple[date, date] | None = None
) -> tuple[frozenset[UUID], bool]:
    works = {w.work_id: w for w in graph.works}
    comms = {c.commitment_id: c for c in graph.all_commitments()}
    touched, within = set[UUID](), True

    def chk(s: date, e: date) -> None:
        nonlocal within
        within = within and (win is None or (win[0] <= s and e <= win[1]))

    def drop(wid: str) -> None:
        for cid in [k for k, c in comms.items() if c.work_id == wid]:
            touched.add(_to_uuid(comms.pop(cid).person_id))
        works.pop(wid, None)

    def add_w(w: sc.WorkNode) -> None:
        works[w.work_id] = w
        chk(w.window_start, w.window_end)

    def add_c(c: sc.CommitmentEdge) -> None:
        if c.commitment_id in comms:
            touched.add(_to_uuid(comms[c.commitment_id].person_id))
        touched.add(_to_uuid(c.person_id))
        comms[c.commitment_id] = c
        chk(c.start_date, c.end_date)

    def shift(wid: str, days: int, shift_c: bool) -> None:
        d = timedelta(days=days)
        if (w := works.get(wid)) is not None:
            ws, we = w.window_start + d, w.window_end + d
            works[wid] = replace(w, window_start=ws, window_end=we)
            chk(ws, we)
        for cid, c in list(comms.items()) if shift_c else ():
            if c.work_id == wid:
                sd, ed = c.start_date + d, c.end_date + d
                comms[cid] = replace(c, start_date=sd, end_date=ed)
                if days != 0:
                    touched.add(_to_uuid(c.person_id))
                chk(sd, ed)

    for op in patch.ops:
        if isinstance(op, sc.AddWork):
            add_w(op.work)
        elif isinstance(op, sc.RemoveWork):
            drop(op.work_id)
        elif isinstance(op, sc.SplitWork):
            drop(op.source_work_id)
            for w in op.new_works:
                add_w(w)
            for c in op.new_commitments:
                add_c(c)
        elif isinstance(op, sc.MergeWorks):
            for sid in op.source_work_ids:
                drop(sid)
            add_w(op.merged_work)
            for c in op.new_commitments:
                add_c(c)
        elif isinstance(op, sc.ShiftWorkWindow):
            shift(op.work_id, op.delta_days, op.shift_commitments)
        elif isinstance(op, sc.UpsertCommitment):
            add_c(op.commitment)
        elif isinstance(op, sc.RemoveCommitment) and op.commitment_id in comms:
            touched.add(_to_uuid(comms.pop(op.commitment_id).person_id))
        elif isinstance(op, sc.InjectRTFeedback):
            if op.person_id is not None:
                touched.add(_to_uuid(op.person_id))
            if op.kind == "work_delay" and op.work_id is not None:
                shift(op.work_id, op.delay_days or 0, op.shift_commitments)
    return frozenset(touched), within


def _load_emp_users(
    session: Session, org_id: UUID, emp_ids: Sequence[UUID]
) -> dict[UUID, UUID]:
    if not emp_ids:
        return {}
    ej = (col(Employee.id) == OrgMembership.employee_id) & (
        col(Employee.org_id) == OrgMembership.org_id
    )
    rows = session.exec(
        select(OrgMembership.employee_id, OrgMembership.user_id)
        .join(User, col(User.id) == OrgMembership.user_id)
        .join(Employee, ej)
        .where(
            OrgMembership.org_id == org_id,
            col(OrgMembership.employee_id).in_(emp_ids),
            User.is_active,
            Employee.employment_status == EmploymentStatus.ACTIVE,
        )
    ).all()
    return {eid: uid for eid, uid in rows if eid is not None}


class VisibilityPolicy:
    """Server-side visibility, redaction, and small-sample anti-deanonymization policy."""

    @staticmethod
    def can_view_person_detail(
        principal: Principal,
        *,
        mode: VisibilityMode | str,
        employee_org_id: UUID,
        employee_id: UUID,
        employee_department_id: UUID | None,
        is_authorized_global_planner: bool = False,
    ) -> bool:
        vis = VisibilityMode(mode)
        if employee_org_id != principal.org_id:
            return False
        if (
            vis == VisibilityMode.OPEN
            or principal.is_org_admin
            or is_authorized_global_planner
        ):
            return True
        if principal.employee_id is not None and principal.employee_id == employee_id:
            return True
        d = employee_department_id
        return d is not None and d in principal.managed_department_ids

    @staticmethod
    def project_feasibility_for_viewer(
        viewer: Principal,
        *,
        org_id: UUID,
        mode: VisibilityMode | str,
        conclusion: str | None,
        schedule_phases: Sequence[SchedulePhase] = (),
        candidates: Sequence[CandidatePersonInput] = (),
        is_authorized_global_planner: bool = False,
        independent_source_count: int | None = None,
    ) -> FeasibilityProjection:
        vis = VisibilityMode(mode)
        if org_id != viewer.org_id:
            raise CollabForbidden("跨租户访问被拒绝")
        same_org = [c for c in candidates if c.employee_org_id == viewer.org_id]
        vis_list: list[VisiblePersonDetail] = []
        hidden: list[CandidatePersonInput] = []
        gp = is_authorized_global_planner
        for c in same_org:
            ok = VisibilityPolicy.can_view_person_detail(
                viewer,
                mode=vis,
                employee_org_id=c.employee_org_id,
                employee_id=c.employee_id,
                employee_department_id=c.employee_department_id,
                is_authorized_global_planner=gp,
            )
            vis_list.append(
                VisiblePersonDetail(**c.model_dump())
            ) if ok else hidden.append(c)

        phases = tuple(
            SchedulePhase(start_date=p.start_date, end_date=p.end_date, label=p.label)
            for p in schedule_phases
        )
        scoped = vis == VisibilityMode.DEPARTMENT_SCOPED
        has_red = scoped and bool(hidden)
        if has_red:
            n_src = (
                len(_src_keys(hidden))
                if independent_source_count is None
                else independent_source_count
            )
            withheld, matched = len(hidden) < 2 or n_src < 2, None
        else:
            priv = viewer.is_org_admin or gp or bool(viewer.managed_department_ids)
            withheld = scoped and not same_org and not priv
            matched = None if withheld else len(vis_list)
        return FeasibilityProjection(
            withheld=withheld,
            conclusion=None if withheld else conclusion,
            schedule_phases=() if withheld else phases,
            visible_people=tuple(vis_list),
            matched_count=matched,
            has_redacted_cross_department=has_red,
        )

    @staticmethod
    def redact_rejection_for_viewer(
        viewer: Principal,
        *,
        subject_employee_id: UUID,
        approval_role: str,
        decision: str,
        reason: str | None,
        org_id: UUID | None = None,
        mode: VisibilityMode | str | None = None,
    ) -> RedactedApprovalDecision:
        if mode is not None:
            VisibilityMode(mode)
        if org_id is not None and org_id != viewer.org_id:
            raise CollabForbidden("跨租户访问被拒绝")
        if (
            decision == "rejected"
            and approval_role == ApprovalRole.SELF_CONSENT
            and viewer.employee_id != subject_employee_id
        ):
            return RedactedApprovalDecision(
                decision="not_reached", reason=None, is_redacted=True
            )
        return RedactedApprovalDecision(
            decision=decision, reason=reason, is_redacted=False
        )


class ApprovalPolicy:
    """Dynamic approval routing and anti-self-approval gate over WorldGraph + GraphPatch."""

    @staticmethod
    def extract_touched_employee_ids(
        graph: sc.WorldGraph, patch: sc.GraphPatch
    ) -> frozenset[UUID]:
        return _analyze_patch(graph, patch)[0]

    @staticmethod
    def resolve_required_approvals(
        session: Session,
        *,
        org_id: UUID,
        mode: ApprovalMode | str,
        proposer: Principal,
        goal_owner_user_id: UUID,
        goal_window: tuple[date, date],
        graph: sc.WorldGraph,
        patch: sc.GraphPatch,
        employee_user_map: Mapping[UUID, UUID] | None = None,
    ) -> ApprovalPlan:
        if proposer.org_id != org_id:
            raise CollabForbidden("跨租户操作被拒绝")
        app_mode = ApprovalMode(mode)
        touched_set, within = _analyze_patch(graph, patch, goal_window)
        touched = sorted(touched_set)
        emap = (
            dict(employee_user_map)
            if employee_user_map is not None
            else _load_emp_users(session, org_id, touched)
        )
        go, sc_r, mp = (
            ApprovalRole.GOAL_OWNER,
            ApprovalRole.SELF_CONSENT,
            ApprovalRole.MANAGER_OF_PERSON,
        )

        def self_req(eid: UUID) -> RequiredApproval:
            uid = emap.get(eid)
            return RequiredApproval(sc_r, eid, frozenset({uid}) if uid else frozenset())

        reqs: list[RequiredApproval] = []
        needs_owner = proposer.user_id != goal_owner_user_id
        if needs_owner:
            reqs.append(RequiredApproval(go, None, frozenset({goal_owner_user_id})))
        touches_self = proposer.employee_id in touched_set

        if app_mode == ApprovalMode.DIRECT_CONSENT:
            reqs.extend(self_req(eid) for eid in touched)
            can_direct = not reqs and within and not touches_self
        else:
            rev = (
                routing.reviewable_employees(session, proposer, touched)
                if touched
                else {}
            )
            all_mgr = all(rev.get(eid) is not None for eid in touched)
            can_direct = not needs_owner and within and not touches_self and all_mgr
            if not can_direct:
                for eid in touched:
                    if eid == proposer.employee_id or rev.get(eid) is None:
                        pri, dlg = routing.review_participants(session, org_id, eid)
                        reqs.append(
                            RequiredApproval(mp, eid, frozenset(pri), frozenset(dlg))
                        )
                    if eid != proposer.employee_id:
                        reqs.append(self_req(eid))

        return ApprovalPlan(app_mode, tuple(reqs), can_direct, touched_set, within)

    @staticmethod
    def verify_approver(
        session: Session,
        actor: Principal,
        requirement: RequiredApproval,
        *,
        org_id: UUID,
        proposed_by_user_id: UUID,
    ) -> None:
        if actor.org_id != org_id:
            raise CollabForbidden("跨租户审批被拒绝")
        if actor.user_id is None:
            raise CollabForbidden("系统账号不可执行人工审批")
        if actor.user_id == proposed_by_user_id:
            raise SelfApprovalForbidden()
        role, subj = requirement.approval_role, requirement.subject_employee_id
        if (
            role == ApprovalRole.MANAGER_OF_PERSON
            and subj is not None
            and actor.employee_id == subj
        ):
            raise SelfApprovalForbidden()
        if role == ApprovalRole.GOAL_OWNER:
            if actor.user_id not in requirement.eligible_user_ids:
                raise CollabForbidden("仅目标负责人可执行此审批")
        elif role == ApprovalRole.SELF_CONSENT:
            elig = requirement.eligible_user_ids
            if (
                subj is None
                or actor.employee_id != subj
                or (elig and actor.user_id not in elig)
            ):
                raise CollabForbidden("仅被协作员工本人可执行同意或拒绝")
        elif role == ApprovalRole.MANAGER_OF_PERSON:
            if subj is None or routing.can_review(session, actor, subj) is None:
                raise CollabForbidden("仅管辖经理或授权代理可执行此审批")
        else:
            raise CollabForbidden("未知审批角色")
