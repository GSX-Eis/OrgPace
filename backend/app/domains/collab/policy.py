"""Dual-policy shell (VisibilityPolicy + ApprovalPolicy) around scheduling_core."""

from collections.abc import Collection, Mapping, Sequence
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


def _has_independent_sources(hidden: Sequence[CandidatePersonInput]) -> bool:
    by_emp: dict[UUID, set[str]] = {}
    for c in hidden:
        srcs = by_emp.setdefault(c.employee_id, set())
        srcs.update(
            clean for s in (c.independent_sources or ()) if (clean := s.strip())
        )
    sourced = {eid for eid, srcs in by_emp.items() if srcs}
    all_srcs = {s for srcs in by_emp.values() for s in srcs}
    return len(by_emp) >= 2 and len(sourced) >= 2 and len(all_srcs) >= 2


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
    rels = {r.relation_id: r for r in graph.relations}
    touched, within = set[UUID](), True

    def chk(s: date, e: date) -> None:
        nonlocal within
        within = within and (win is None or (win[0] <= s and e <= win[1]))

    def chk_w(wid: str | None) -> None:
        nonlocal within
        if wid is None or (w := works.get(wid)) is None:
            within = False
        else:
            chk(w.window_start, w.window_end)

    def chk_c(c: sc.CommitmentEdge) -> None:
        chk(c.start_date, c.end_date)
        chk_w(c.work_id)

    def touch_r(r: sc.RelationEdge, cw: bool = True) -> None:
        if r.relation_type == "person_collaboration":
            touched.update((_to_uuid(r.source_id), _to_uuid(r.target_id)))
            if cw:
                chk_w(r.work_id)
        elif cw:
            chk_w(r.source_id)
            chk_w(r.target_id)

    def drop_w(wids: set[str], keep: set[str] | None = None) -> None:
        for wid in wids:
            chk_w(wid)
            works.pop(wid, None)
        for cid in [k for k, c in comms.items() if c.work_id in wids]:
            c = comms.pop(cid)
            touched.add(_to_uuid(c.person_id))
            chk(c.start_date, c.end_date)
        for rid, r in list(rels.items()):
            wd = r.relation_type == "work_dependency"
            refs = (r.source_id, r.target_id) if wd else (r.work_id,)
            if any(x in wids for x in refs):
                removed = rels.pop(rid)
                touch_r(removed, cw=False)
                if wd:
                    for peer in (removed.source_id, removed.target_id):
                        if peer not in wids:
                            chk_w(peer)
        dangling = wids - (keep or set())
        for wid, w in list(works.items()):
            if w.parent_work_id in dangling:
                chk(w.window_start, w.window_end)
                works[wid] = replace(w, parent_work_id=None)

    def add_c(c: sc.CommitmentEdge) -> None:
        if (old := comms.get(c.commitment_id)) is not None:
            touched.add(_to_uuid(old.person_id))
            chk_c(old)
        touched.add(_to_uuid(c.person_id))
        comms[c.commitment_id] = c
        chk_c(c)

    def repl(
        sids: set[str], nw: tuple[sc.WorkNode, ...], op: sc.SplitWork | sc.MergeWorks
    ) -> None:
        drop_w(sids, {w.work_id for w in nw})
        for w in nw:
            works[w.work_id] = w
            chk(w.window_start, w.window_end)
        for r in op.new_relations:
            rels[r.relation_id] = r
            touch_r(r)
        for c in op.new_commitments:
            add_c(c)

    def shift(wid: str, days: int, shift_c: bool) -> None:
        try:
            d = timedelta(days=days)
        except OverflowError as exc:
            raise ValueError(f"Shift days overflow: {days}") from exc
        if (w := works.get(wid)) is None:
            chk_w(wid)
            return
        try:
            ws, we = w.window_start + d, w.window_end + d
        except OverflowError as exc:
            raise ValueError(f"Work window shift overflow: {days}") from exc
        chk(w.window_start, w.window_end)
        chk(ws, we)
        works[wid] = replace(w, window_start=ws, window_end=we)
        for cid, c in list(comms.items()):
            if c.work_id == wid:
                chk(c.start_date, c.end_date)
                if shift_c:
                    try:
                        sd, ed = c.start_date + d, c.end_date + d
                    except OverflowError as exc:
                        raise ValueError(f"Commitment shift overflow: {days}") from exc
                    comms[cid] = replace(c, start_date=sd, end_date=ed)
                    chk(sd, ed)
                    if days != 0:
                        touched.add(_to_uuid(c.person_id))
        for r in rels.values() if days != 0 else ():
            if r.relation_type == "person_collaboration" and r.work_id == wid:
                touch_r(r, cw=False)

    for op in patch.ops:
        if isinstance(op, sc.AddWork):
            works[op.work.work_id] = op.work
            chk(op.work.window_start, op.work.window_end)
        elif isinstance(op, sc.RemoveWork):
            drop_w({op.work_id})
        elif isinstance(op, sc.SplitWork) and op.new_works:
            repl({op.source_work_id}, op.new_works, op)
        elif isinstance(op, sc.MergeWorks) and len(op.source_work_ids) >= 2:
            repl(set(op.source_work_ids), (op.merged_work,), op)
        elif isinstance(op, sc.ShiftWorkWindow):
            shift(op.work_id, op.delta_days, op.shift_commitments)
        elif isinstance(op, sc.AddRelation):
            rels[op.relation.relation_id] = op.relation
            touch_r(op.relation)
        elif isinstance(op, sc.RemoveRelation) and op.relation_id in rels:
            touch_r(rels.pop(op.relation_id))
        elif isinstance(op, sc.UpsertCommitment):
            add_c(op.commitment)
        elif isinstance(op, sc.RemoveCommitment) and op.commitment_id in comms:
            old = comms.pop(op.commitment_id)
            touched.add(_to_uuid(old.person_id))
            chk_c(old)
        elif isinstance(op, sc.InjectRTFeedback):
            if op.person_id is not None:
                touched.add(_to_uuid(op.person_id))
            if op.kind == "work_delay" and op.work_id is not None:
                shift(op.work_id, op.delay_days or 0, op.shift_commitments)
            elif op.kind in ("leave", "load_change") and op.week_start is not None:
                try:
                    ws = sc.week_start(op.week_start)
                    chk(ws, ws + timedelta(days=6))
                except OverflowError as exc:
                    raise ValueError("Feedback week_start date overflow") from exc
            elif op.kind == "person_offboard" and op.person_id is not None:
                for c in comms.values():
                    if c.person_id == op.person_id:
                        chk_c(c)
            else:
                within = False
        else:
            within = False
    return frozenset(touched), within


def _load_emp_depts(
    session: Session, org_id: UUID, emp_ids: Sequence[UUID]
) -> dict[UUID, UUID | None]:
    if not emp_ids:
        return {}
    E = Employee
    q = select(E.id, E.department_id).where(
        E.org_id == org_id,
        col(E.id).in_(emp_ids),
        E.employment_status == EmploymentStatus.ACTIVE,
    )
    return dict(session.exec(q).all())


def _load_emp_users(
    session: Session, org_id: UUID, emp_ids: Sequence[UUID]
) -> dict[UUID, UUID]:
    if not emp_ids:
        return {}
    E, OM = Employee, OrgMembership
    q = (
        select(OM.employee_id, OM.user_id)
        .join(User, col(User.id) == OM.user_id)
        .join(E, (col(E.id) == OM.employee_id) & (col(E.org_id) == OM.org_id))
        .where(
            OM.org_id == org_id,
            col(OM.employee_id).in_(emp_ids),
            User.is_active,
            E.employment_status == EmploymentStatus.ACTIVE,
        )
    )
    return {eid: uid for eid, uid in session.exec(q).all() if eid is not None}


def _need(ok: bool, detail: str) -> None:
    if not ok:
        raise CollabForbidden(detail)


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
        vis, gp = VisibilityMode(mode), is_authorized_global_planner
        if employee_org_id != principal.org_id:
            return False
        if (
            vis == VisibilityMode.OPEN
            or principal.is_org_admin
            or gp
            or principal.employee_id == employee_id
        ):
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
    ) -> FeasibilityProjection:
        vis, gp = VisibilityMode(mode), is_authorized_global_planner
        _need(org_id == viewer.org_id, "跨租户访问被拒绝")
        same_org = [c for c in candidates if c.employee_org_id == viewer.org_id]
        vis_list: list[VisiblePersonDetail] = []
        hidden: list[CandidatePersonInput] = []
        for c in same_org:
            priv = vis == VisibilityMode.OPEN or viewer.is_org_admin or gp
            ok = (
                priv
                or viewer.employee_id == c.employee_id
                or (
                    c.employee_department_id is not None
                    and c.employee_department_id in viewer.managed_department_ids
                )
            )
            (
                vis_list.append(VisiblePersonDetail(**c.model_dump()))
                if ok
                else hidden.append(c)
            )
        phases = tuple(SchedulePhase(**p.model_dump()) for p in schedule_phases)
        scoped = vis == VisibilityMode.DEPARTMENT_SCOPED
        res = hidden and scoped
        if res:
            withheld, matched = not _has_independent_sources(hidden), None
        else:
            priv = viewer.is_org_admin or gp or bool(viewer.managed_department_ids)
            withheld = scoped and not same_org and not priv
            matched = None if withheld else len(vis_list)
        FP = FeasibilityProjection
        return FP(
            withheld=withheld,
            conclusion=None if withheld else conclusion,
            schedule_phases=() if withheld else phases,
            visible_people=tuple(vis_list),
            matched_count=matched,
            has_redacted_cross_department=bool(res),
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
        if org_id is not None:
            _need(org_id == viewer.org_id, "跨租户访问被拒绝")
        RAD = RedactedApprovalDecision
        if (
            decision == "rejected"
            and approval_role == ApprovalRole.SELF_CONSENT
            and viewer.employee_id != subject_employee_id
        ):
            return RAD(decision="not_reached", is_redacted=True)
        return RAD(decision=decision, reason=reason)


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
        employee_dept_map: Mapping[UUID, UUID | None] | None = None,
        review_participants_map: (
            Mapping[UUID, tuple[Sequence[UUID], Collection[UUID]]] | None
        ) = None,
    ) -> ApprovalPlan:
        _need(proposer.org_id == org_id, "跨租户操作被拒绝")
        app_mode, (touched_set, within) = (
            ApprovalMode(mode),
            _analyze_patch(graph, patch, goal_window),
        )
        touched = sorted(touched_set)
        emap = (
            dict(employee_user_map)
            if employee_user_map is not None
            else _load_emp_users(session, org_id, touched)
        )
        Req, Role = RequiredApproval, ApprovalRole

        def s_req(eid: UUID) -> RequiredApproval:
            uid = emap.get(eid)
            return Req(Role.SELF_CONSENT, eid, frozenset({uid}) if uid else frozenset())

        def m_req(eid: UUID) -> RequiredApproval:
            pri, dlg = (
                review_participants_map.get(eid, ((), ()))
                if review_participants_map is not None
                else routing.review_participants(session, org_id, eid)
            )
            return Req(Role.MANAGER_OF_PERSON, eid, frozenset(pri), frozenset(dlg))

        reqs: list[RequiredApproval] = []
        needs_owner = proposer.user_id != goal_owner_user_id
        if needs_owner:
            reqs.append(Req(Role.GOAL_OWNER, None, frozenset({goal_owner_user_id})))
        touches_self = proposer.employee_id in touched_set

        if app_mode == ApprovalMode.DIRECT_CONSENT:
            reqs.extend(s_req(eid) for eid in touched if eid != proposer.employee_id)
            if touches_self and not needs_owner:
                assert proposer.employee_id is not None
                reqs.append(m_req(proposer.employee_id))
            can_direct = not reqs and not touches_self and (within or not touched_set)
        else:
            can_direct = not needs_owner and not touched_set
            if touched:
                depts = (
                    dict(employee_dept_map)
                    if employee_dept_map is not None
                    else _load_emp_depts(session, org_id, touched)
                )
                mdepts = proposer.managed_department_ids

                def mgr(eid: UUID) -> bool:
                    return (d := depts.get(eid)) is not None and d in mdepts

                for eid in touched:
                    if eid == proposer.employee_id or not mgr(eid):
                        reqs.append(m_req(eid))
                    if eid != proposer.employee_id:
                        reqs.append(s_req(eid))

        return ApprovalPlan(app_mode, tuple(reqs), can_direct, touched_set, within)

    @staticmethod
    def verify_approver(
        session: Session,
        actor: Principal,
        requirement: RequiredApproval,
        *,
        org_id: UUID,
        proposed_by_user_id: UUID,
        can_review_emp_ids: Collection[UUID] | None = None,
    ) -> None:
        _need(actor.org_id == org_id, "跨租户审批被拒绝")
        _need(actor.user_id is not None, "系统账号不可执行人工审批")
        if actor.user_id == proposed_by_user_id:
            raise SelfApprovalForbidden()
        role, subj, elig = (
            requirement.approval_role,
            requirement.subject_employee_id,
            requirement.eligible_user_ids,
        )
        if (
            role == ApprovalRole.MANAGER_OF_PERSON
            and subj
            and actor.employee_id == subj
        ):
            raise SelfApprovalForbidden()
        if role == ApprovalRole.GOAL_OWNER:
            _need(actor.user_id in elig, "仅目标负责人可执行此审批")
        elif role == ApprovalRole.SELF_CONSENT:
            _need(
                subj is not None
                and actor.employee_id == subj
                and (not elig or actor.user_id in elig),
                "仅被协作员工本人可执行同意或拒绝",
            )
        elif role == ApprovalRole.MANAGER_OF_PERSON:
            _need(
                subj is not None
                and (
                    subj in can_review_emp_ids
                    if can_review_emp_ids is not None
                    else routing.can_review(session, actor, subj) is not None
                ),
                "仅管辖经理或授权代理可执行此审批",
            )
        else:
            raise CollabForbidden("未知审批角色")
