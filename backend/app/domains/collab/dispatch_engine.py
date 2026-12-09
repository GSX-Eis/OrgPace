"""Deterministic Agent dispatch suggestion engine, whitelist auto-execution, and atomic audit/inbox closed loop."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StrictBool
from sqlmodel import Session, col, select

from app.authz.policies import manages_department
from app.authz.principal import Principal
from app.domains import scheduling_core as sc
from app.domains.audit.models import ActorKind, AuditEvent
from app.domains.audit.service import parse_id, record_audit
from app.domains.base import utc_now
from app.domains.collab import commit_gate, graph_store, planning, queries
from app.domains.collab import models as cm
from app.domains.collab import policy as cp
from app.domains.inbox.models import InboxItem, InboxKind, InboxTargetType
from app.domains.inbox.service import add_item
from app.domains.org import models as om
from app.domains.review import routing
from app.i18n import bilingual, tr
from app.models import User

AUTO_EXECUTE_WHITELIST: frozenset[cm.DispatchSuggestionKind] = frozenset(
    {cm.DispatchSuggestionKind.WAKE_DOWNSTREAM}
)


class AutoExecuteToggleInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


class _Out(BaseModel):
    model_config = ConfigDict(frozen=True, from_attributes=True)


class ProjectMemberLoadDotOut(_Out):
    employee_id: UUID
    display_name: str
    status: Literal["full", "blocked", "free"]
    load_percent: int


class ProjectLoadSummaryOut(_Out):
    project_id: UUID
    title: str
    plan_goal_id: UUID | None = None
    owner_user_id: UUID | None = None
    owner_name: str | None = None
    auto_execute_enabled: bool = False
    visible_member_count: int = 0
    full_percent: int = 0
    blocked_percent: int = 0
    free_percent: int = 0
    member_dots: tuple[ProjectMemberLoadDotOut, ...] = ()
    has_redacted_cross_department: bool = False


class DispatchSuggestionOut(_Out):
    id: UUID
    project_id: UUID
    project_title: str = ""
    work_id: UUID | None = None
    suggestion_kind: cm.DispatchSuggestionKind
    fingerprint: str
    status: cm.DispatchSuggestionStatus
    is_critical: bool = False
    auto_executable: bool = False
    action_summary: str
    reason: str = ""
    expected_benefit: str = ""
    affected_projects: tuple[planning.DispatchAuditProjectOut, ...] = ()
    affected_people: tuple[planning.DispatchAuditPersonOut, ...] = ()
    before_snapshot: dict[str, JsonValue] = Field(default_factory=dict)
    after_snapshot: dict[str, JsonValue] = Field(default_factory=dict)
    audit_event_id: UUID | None = None
    resolved_by_user_id: UUID | None = None
    resolved_at: datetime | None = None
    has_redacted_cross_department: bool = False
    created_at: datetime


class DispatchOverviewOut(_Out):
    project_loads: tuple[ProjectLoadSummaryOut, ...] = ()
    suggestions: tuple[DispatchSuggestionOut, ...] = ()


class AutoExecuteToggleOut(_Out):
    project_id: UUID
    auto_execute_enabled: bool
    auto_executed_count: int = 0
    auto_executed_suggestion_ids: tuple[UUID, ...] = ()


@dataclass(slots=True)
class _Cand:
    project_id: UUID
    work_id: UUID
    kind: cm.DispatchSuggestionKind
    fingerprint: str
    is_critical: bool
    action_summary: str
    reason: str
    expected_benefit: str
    affected_project_ids: list[str]
    affected_employee_ids: list[str]
    before_snapshot: dict[str, JsonValue]
    after_snapshot: dict[str, JsonValue]
    action_payload: dict[str, JsonValue]


def _require_user(p: Principal) -> UUID:
    if p.actor_type != ActorKind.USER or p.user_id is None:
        raise cp.CollabForbidden(tr("系统账号不可执行调度操作"))
    return p.user_id


def _can_manage(
    p: Principal, proj: cm.CollabGoal, u_map: Mapping[UUID, om.Employee | None]
) -> bool:
    if p.is_org_admin or p.user_id == proj.owner_user_id:
        return True
    if manages_department(p, proj.context_department_id):
        return True
    emp = u_map.get(proj.owner_user_id)
    return emp is not None and manages_department(p, emp.department_id)


def _active_emp_users(db: Session, oid: UUID) -> dict[UUID, UUID]:
    E, OM = om.Employee, om.OrgMembership
    q = (
        select(OM.employee_id, OM.user_id)
        .join(User, col(User.id) == OM.user_id)
        .join(E, (col(E.id) == OM.employee_id) & (col(E.org_id) == OM.org_id))
        .where(
            OM.org_id == oid,
            col(OM.employee_id).is_not(None),
            User.is_active,
            E.employment_status == om.EmploymentStatus.ACTIVE,
        )
    )
    return {eid: uid for eid, uid in db.exec(q).all() if eid is not None}


def _actor_label(u_map: Mapping[UUID, om.Employee | None], uid: UUID) -> str:
    emp = u_map.get(uid)
    return emp.display_name if emp and emp.display_name else str(uid)


def _record_audit_ev(
    db: Session,
    *,
    oid: UUID,
    actor_type: ActorKind,
    actor_id: str,
    actor_label: str,
    is_auto: bool,
    is_toggle: bool,
    target_id: UUID,
    trigger: str,
    proj_ids: Sequence[UUID],
    people: Sequence[dict[str, JsonValue]],
    before: dict[str, JsonValue],
    after: dict[str, JsonValue],
    now: datetime,
) -> AuditEvent:
    act = (
        "collab.dispatch_auto_toggled"
        if is_toggle
        else "collab.dispatch_auto_executed"
        if is_auto
        else "collab.dispatch_adopted"
    )
    det: dict[str, JsonValue] = {
        "action": act,
        "trigger": trigger,
        "actor": actor_label,
        "affected_projects": [str(p) for p in proj_ids],
        "affected_people": list(people),
        "before": before,
        "after": after,
        "timestamp": now.isoformat(),
        "mode": "auto" if is_auto else "suggest",
    }
    return record_audit(
        db,
        org_id=oid,
        actor_type=actor_type,
        actor_id=actor_id,
        action=(
            "collab.dispatch_auto_toggled"
            if is_toggle
            else "collab.dispatch_auto_executed"
            if is_auto
            else "collab.dispatch_adopted"
        ),
        target_type="collab_goal" if is_toggle else "collab_dispatch_suggestion",
        target_id=str(target_id),
        details=det,
        flush=True,
    )


def _send_inbox(
    db: Session,
    *,
    oid: UUID,
    owner_uids: Sequence[UUID],
    emp_ids: Sequence[UUID],
    emp_users: Mapping[UUID, UUID],
    emps: Mapping[UUID, om.Employee],
    audit_id: UUID,
    summary_zh: str,
    summary_en: str,
    is_auto: bool,
) -> None:
    tmpl = (
        "[自动执行] 调度建议已生效：{summary}（审计ID：{audit_id}）"
        if is_auto
        else "调度建议已采纳：{summary}（审计ID：{audit_id}）"
    )
    m_zh, _ = bilingual(tmpl, summary=summary_zh, audit_id=audit_id)
    _, m_en = bilingual(tmpl, summary=summary_en, audit_id=audit_id)
    active_u = set(emp_users.values()) | {
        u
        for u in owner_uids
        if db.exec(select(User.id).where(User.id == u, User.is_active)).first()
        is not None
    }
    targets: list[tuple[UUID | None, UUID | None]] = []
    seen_u, seen_e = set[UUID](), set[UUID]()
    for uid in owner_uids:
        if uid in active_u and uid not in seen_u:
            seen_u.add(uid)
            targets.append((uid, None))
    for eid in emp_ids:
        if (e_uid := emp_users.get(eid)) is not None:
            if e_uid not in seen_u:
                seen_u.add(e_uid)
                targets.append((e_uid, None))
        elif (
            (e := emps.get(eid)) is not None
            and e.employment_status == om.EmploymentStatus.ACTIVE
            and eid not in seen_e
        ):
            seen_e.add(eid)
            targets.append((None, eid))
    for r_uid, r_eid in targets:
        add_item(
            db,
            InboxItem(
                org_id=oid,
                recipient_user_id=r_uid,
                recipient_employee_id=r_eid,
                kind=InboxKind.CAPACITY,
                target_type=InboxTargetType.CAPACITY,
                target_id=audit_id,
                message=m_zh,
                message_en=m_en,
            ),
        )


def _people_refs(
    owners: Sequence[tuple[UUID, str]],
    emp_roles: Sequence[tuple[UUID, str]],
    u_map: Mapping[UUID, om.Employee | None],
) -> list[dict[str, JsonValue]]:
    refs: list[dict[str, JsonValue]] = []
    seen_e, seen_u = set[UUID](), set[UUID]()
    for uid, role in owners:
        if (emp := u_map.get(uid)) is not None:
            if emp.id not in seen_e:
                seen_e.add(emp.id)
                refs.append({"employee_id": str(emp.id), "role": role})
        elif uid not in seen_u:
            seen_u.add(uid)
            refs.append({"user_id": str(uid), "role": role})
    for eid, role in emp_roles:
        if eid not in seen_e:
            seen_e.add(eid)
            refs.append({"employee_id": str(eid), "role": role})
    return refs


def _clamp(ws: date, we: date, proj: cm.CollabGoal) -> tuple[date, date]:
    s, e = max(ws, proj.target_start), min(we, proj.target_end)
    return (s, e) if s <= e else (ws, we)


def _cand_free(
    by_pw: Mapping[tuple[str, date], sc.PersonWeekLoad], eid: UUID, sd: date, ed: date
) -> int:
    wks = sc.iter_weeks(sd, ed)
    if not wks:
        return 0
    vals = []
    for ws in wks:
        pwl = by_pw.get((str(eid), ws))
        if pwl is None or pwl.is_insufficient_data or pwl.free_regular_percent <= 0:
            return 0
        vals.append(pwl.free_regular_percent)
    return min(vals, default=0)


def _pick_cand(
    principal: Principal,
    vis: cp.VisibilityMode,
    gp: bool,
    work: cm.CollabWork,
    wnode: sc.WorkNode | None,
    graph: sc.WorldGraph,
    emps: Mapping[UUID, om.Employee],
    emp_users: Mapping[UUID, UUID],
    by_pw: Mapping[tuple[str, date], sc.PersonWeekLoad],
    assigned: set[UUID],
    emp_projs: Mapping[UUID, list[UUID]],
    proj: cm.CollabGoal,
    *,
    other_only: bool = False,
) -> tuple[om.Employee, int, UUID | None] | None:
    sd, ed = _clamp(work.window_start, work.window_end, proj)
    reqs = [r for r in (wnode.required_capabilities if wnode else ()) if r.required]
    best: tuple[tuple[int, int, int, str], om.Employee, int, UUID | None] | None = None
    for eid in sorted(emp_users, key=str):
        emp = emps.get(eid)
        if (
            eid in assigned
            or emp is None
            or emp.employment_status != om.EmploymentStatus.ACTIVE
            or not queries._can(principal, vis, emp, gp)
        ):
            continue
        others = [p for p in emp_projs.get(eid, ()) if p != proj.id]
        if (other_only and not others) or (fp := _cand_free(by_pw, eid, sd, ed)) <= 0:
            continue
        pnode = graph.person(str(eid))
        cap_ok = int(
            bool(
                reqs
                and pnode
                and all(graph.person_satisfies_requirement(pnode, r) for r in reqs)
            )
        )
        rk = (cap_ok, int(bool(others)), fp, str(eid))
        if best is None or rk > best[0]:
            best = (rk, emp, fp, others[0] if others else None)
    return (best[1], best[2], best[3]) if best else None


def _build_candidates(
    principal: Principal,
    db: Session,
    vis: cp.VisibilityMode,
    gp: bool,
    projects: Sequence[cm.CollabGoal],
    works_by_g: Mapping[UUID, Sequence[cm.CollabWork]],
    rels_by_g: Mapping[UUID, Sequence[cm.CollabRelation]],
    cmts_by_g: Mapping[UUID, Sequence[cm.CollabCommitment]],
    emps: Mapping[UUID, om.Employee],
    emp_users: Mapping[UUID, UUID],
) -> tuple[list[_Cand], dict[tuple[str, date], sc.PersonWeekLoad]]:
    oid = principal.org_id
    graph = graph_store.load_world_graph(db, oid, include_pending_holds=True)
    by_pw = {
        (r.person_id, r.week_start): r for r in sc.project_workload(graph).person_weeks
    }
    emp_projs: dict[UUID, list[UUID]] = defaultdict(list)
    for eid, gid in db.exec(
        select(cm.CollabCommitment.employee_id, cm.CollabCommitment.goal_id)
        .where(
            cm.CollabCommitment.org_id == oid,
            cm.CollabCommitment.status == cm.CommitmentStatus.ACTIVE,
        )
        .order_by(col(cm.CollabCommitment.goal_id))
    ).all():
        if gid not in emp_projs[eid]:
            emp_projs[eid].append(gid)

    cands: list[_Cand] = []
    for proj in projects:
        works, rels = works_by_g.get(proj.id, ()), rels_by_g.get(proj.id, ())
        wmap, c_by_w = {w.id: w for w in works}, defaultdict(list)
        for c in cmts_by_g.get(proj.id, ()):
            c_by_w[c.work_id].append(c)
        up_map: dict[UUID, list[UUID]] = defaultdict(list)
        for r in rels:
            if (
                r.relation_kind == cm.RelationKind.WORK_DEPENDENCY
                and r.dependency_kind == cm.DependencyKind.FINISH_TO_START
                and r.source_work_id
                and r.target_work_id
            ):
                up_map[r.target_work_id].append(r.source_work_id)
        for w in works:
            ups = up_map.get(w.id, ())
            if (
                w.status == cm.WorkStatus.OPEN
                and ups
                and all(
                    (uw := wmap.get(u)) is not None and uw.status == cm.WorkStatus.DONE
                    for u in ups
                )
            ):
                cands.append(
                    _Cand(
                        proj.id,
                        w.id,
                        cm.DispatchSuggestionKind.WAKE_DOWNSTREAM,
                        f"wake_downstream:{w.id}",
                        False,
                        f"唤醒下游工作项「{w.title}」并推进为进行中",
                        f"前置 {len(ups)} 项 finish-to-start 依赖已全部完成",
                        "消除等待空窗，下游可立即启动",
                        [str(proj.id)],
                        sorted({str(c.employee_id) for c in c_by_w[w.id]}),
                        {
                            "project_id": str(proj.id),
                            "work_id": str(w.id),
                            "status": "open",
                        },
                        {
                            "project_id": str(proj.id),
                            "work_id": str(w.id),
                            "status": "in_progress",
                        },
                        {"work_id": str(w.id)},
                    )
                )

        dep = sc.project_dependency(
            graph, sc.ProjectionScope(goal_ids=frozenset({str(proj.id)}))
        )
        ov_wids = {
            wid
            for op in sc.diagnose_bottlenecks(graph, str(proj.id)).overloaded_people
            for wid in op.work_ids
        }
        crit_wids, emitted = set(dep.logic_critical_path), set[UUID]()
        for w in works:
            if w.status in (cm.WorkStatus.DONE, cm.WorkStatus.CANCELLED):
                continue
            wcs, wnode = c_by_w[w.id], graph.work(str(w.id))
            assigned = {c.employee_id for c in wcs}
            ov_cmt, ov_pk, ov_cap = None, 0, 70
            for c in wcs:
                for ws in sc.iter_weeks(c.start_date, c.end_date):
                    if (
                        pwl := by_pw.get((str(c.employee_id), ws))
                    ) and pwl.total_load_percent > pwl.regular_cap_percent:
                        if pwl.total_load_percent > ov_pk:
                            ov_pk, ov_cap, ov_cmt = (
                                pwl.total_load_percent,
                                pwl.regular_cap_percent,
                                c,
                            )
            is_od = w.window_end > proj.target_end
            if str(w.id) in crit_wids and (is_od or str(w.id) in ov_wids):
                if hit := _pick_cand(
                    principal,
                    vis,
                    gp,
                    w,
                    wnode,
                    graph,
                    emps,
                    emp_users,
                    by_pw,
                    assigned,
                    emp_projs,
                    proj,
                ):
                    ce, fp, spid = hit
                    sd, ed = _clamp(w.window_start, w.window_end, proj)
                    alloc = max(
                        1, min(ov_cmt.allocation_percent if ov_cmt else 30, fp, 50)
                    )
                    apids = [str(proj.id)] + (
                        [str(spid)] if spid and spid != proj.id else []
                    )
                    aeids = [str(ce.id)] + ([str(ov_cmt.employee_id)] if ov_cmt else [])
                    bs: dict[str, JsonValue] = {
                        "project_id": str(proj.id),
                        "work_id": str(w.id),
                        "window_end": w.window_end.isoformat(),
                    }
                    if ov_cmt:
                        bs |= {
                            "employee_id": str(ov_cmt.employee_id),
                            "allocation_percent": ov_cmt.allocation_percent,
                        }
                    as_: dict[str, JsonValue] = {
                        "project_id": str(proj.id),
                        "work_id": str(w.id),
                        "employee_id": str(ce.id),
                        "allocation_percent": alloc,
                        "start_date": sd.isoformat(),
                        "end_date": ed.isoformat(),
                    }
                    cands.append(
                        _Cand(
                            proj.id,
                            w.id,
                            cm.DispatchSuggestionKind.CRITICAL_PATH_BLOCKER,
                            f"critical_path_blocker:{w.id}",
                            True,
                            f"为关键路径工作项「{w.title}」增派协助成员 {ce.display_name}（{alloc}%）",
                            "关键路径工作项存在超期风险"
                            if is_od
                            else f"关键路径负责人周负荷达 {ov_pk}%（超常规上限 {ov_cap}%）",
                            f"分担 {alloc}% 工作量并缓解关键路径延期风险",
                            apids,
                            aeids,
                            bs,
                            as_,
                            {
                                "work_id": str(w.id),
                                "candidate_employee_id": str(ce.id),
                                "from_employee_id": str(ov_cmt.employee_id)
                                if ov_cmt
                                else None,
                                "from_commitment_id": str(ov_cmt.id)
                                if ov_cmt
                                else None,
                                "source_project_id": str(spid) if spid else None,
                                "allocation_percent": alloc,
                                "start_date": sd.isoformat(),
                                "end_date": ed.isoformat(),
                            },
                        )
                    )
                    emitted.add(w.id)
            if ov_cmt is not None and w.id not in emitted:
                hit = _pick_cand(
                    principal,
                    vis,
                    gp,
                    w,
                    wnode,
                    graph,
                    emps,
                    emp_users,
                    by_pw,
                    assigned,
                    emp_projs,
                    proj,
                    other_only=True,
                ) or _pick_cand(
                    principal,
                    vis,
                    gp,
                    w,
                    wnode,
                    graph,
                    emps,
                    emp_users,
                    by_pw,
                    assigned,
                    emp_projs,
                    proj,
                )
                if hit:
                    ce, fp, spid = hit
                    sd, ed = _clamp(ov_cmt.start_date, ov_cmt.end_date, proj)
                    tr_pct = max(
                        1,
                        min(ov_cmt.allocation_percent, fp, max(1, ov_pk - ov_cap, 20)),
                    )
                    fe = emps.get(ov_cmt.employee_id)
                    fn = fe.display_name if fe else str(ov_cmt.employee_id)
                    apids = [str(proj.id)] + (
                        [str(spid)] if spid and spid != proj.id else []
                    )
                    cands.append(
                        _Cand(
                            proj.id,
                            w.id,
                            cm.DispatchSuggestionKind.LOAD_REBALANCE,
                            f"load_rebalance:{w.id}:{ov_cmt.employee_id}",
                            False,
                            f"将「{w.title}」的 {tr_pct}% 负荷由 {fn} 分流至 {ce.display_name}",
                            f"{fn} 峰值负荷 {ov_pk}% 超过常规上限 {ov_cap}%，{ce.display_name} 具备 {fp}% 空闲配额",
                            f"目标成员峰值负荷预计由 {ov_pk}% 降至 {max(0, ov_pk - tr_pct)}%",
                            apids,
                            [str(ov_cmt.employee_id), str(ce.id)],
                            {
                                "project_id": str(proj.id),
                                "work_id": str(w.id),
                                "employee_id": str(ov_cmt.employee_id),
                                "allocation_percent": ov_cmt.allocation_percent,
                            },
                            {
                                "project_id": str(proj.id),
                                "work_id": str(w.id),
                                "employee_id": str(ce.id),
                                "allocation_percent": tr_pct,
                                "start_date": sd.isoformat(),
                                "end_date": ed.isoformat(),
                            },
                            {
                                "work_id": str(w.id),
                                "candidate_employee_id": str(ce.id),
                                "from_employee_id": str(ov_cmt.employee_id),
                                "from_commitment_id": str(ov_cmt.id),
                                "source_project_id": str(spid) if spid else None,
                                "allocation_percent": tr_pct,
                                "start_date": sd.isoformat(),
                                "end_date": ed.isoformat(),
                            },
                        )
                    )
    return cands, by_pw


def _sync_suggestions(
    db: Session, oid: UUID, pids: Sequence[UUID], cands: Sequence[_Cand]
) -> None:
    if not pids:
        return
    DS = cm.CollabDispatchSuggestion
    existing = list(
        db.exec(select(DS).where(DS.org_id == oid, col(DS.project_id).in_(pids))).all()
    )
    by_fp = {(r.project_id, r.fingerprint): r for r in existing}
    live = {(c.project_id, c.fingerprint) for c in cands}
    for r in existing:
        if r.status == cm.DispatchSuggestionStatus.PENDING and (
            r.work_id is None or (r.project_id, r.fingerprint) not in live
        ):
            db.delete(r)
    for c in cands:
        row = by_fp.get((c.project_id, c.fingerprint))
        attrs: dict[str, Any] = {
            "work_id": c.work_id,
            "is_critical": c.is_critical,
            "action_summary": c.action_summary,
            "reason": c.reason,
            "expected_benefit": c.expected_benefit,
            "affected_project_ids": c.affected_project_ids,
            "affected_employee_ids": c.affected_employee_ids,
            "before_snapshot": c.before_snapshot,
            "after_snapshot": c.after_snapshot,
            "action_payload": c.action_payload,
        }
        if row is None:
            db.add(
                DS(
                    org_id=oid,
                    project_id=c.project_id,
                    suggestion_kind=c.kind,
                    fingerprint=c.fingerprint,
                    **attrs,
                )
            )
        elif row.status == cm.DispatchSuggestionStatus.PENDING:
            for k, v in attrs.items():
                setattr(row, k, v)
            db.add(row)
    db.flush()


def _exec_wake(
    db: Session,
    *,
    oid: UUID,
    row: cm.CollabDispatchSuggestion,
    proj: cm.CollabGoal,
    actor_type: ActorKind,
    actor_id: str,
    actor_label: str,
    resolved_uid: UUID | None,
    emps: Mapping[UUID, om.Employee],
    u_map: Mapping[UUID, om.Employee | None],
    emp_users: Mapping[UUID, UUID],
    now: datetime,
) -> None:
    if row.work_id is None:
        raise commit_gate.PatchConflict(tr("关联工作项已删除，该建议已失效"))
    work = commit_gate._lock_opt(db, cm.CollabWork, oid, row.work_id)
    if work is None or work.goal_id != proj.id or work.status != cm.WorkStatus.OPEN:
        raise commit_gate.PatchConflict(tr("工作项当前状态非待开始，无法执行唤醒"))
    CR, CW = cm.CollabRelation, cm.CollabWork
    ups = [
        u
        for u in db.exec(
            select(CR.source_work_id).where(
                CR.org_id == oid,
                CR.relation_kind == cm.RelationKind.WORK_DEPENDENCY,
                CR.dependency_kind == cm.DependencyKind.FINISH_TO_START,
                CR.target_work_id == work.id,
            )
        ).all()
        if u is not None
    ]
    sts = (
        dict(
            db.exec(
                select(CW.id, CW.status).where(CW.org_id == oid, col(CW.id).in_(ups))
            ).all()
        )
        if ups
        else {}
    )
    if (
        not ups
        or len(sts) != len(ups)
        or any(s != cm.WorkStatus.DONE for s in sts.values())
    ):
        raise commit_gate.PatchConflict(tr("上游依赖尚未全部完成，不能提前唤醒"))
    work.status = cm.WorkStatus.IN_PROGRESS
    db.add(work)
    w_eids = list(
        db.exec(
            select(cm.CollabCommitment.employee_id).where(
                cm.CollabCommitment.org_id == oid,
                cm.CollabCommitment.work_id == work.id,
                cm.CollabCommitment.status == cm.CommitmentStatus.ACTIVE,
            )
        ).all()
    )
    before: dict[str, JsonValue] = {
        "project_id": str(proj.id),
        "work_id": str(work.id),
        "status": "open",
    }
    after: dict[str, JsonValue] = {
        "project_id": str(proj.id),
        "work_id": str(work.id),
        "status": "in_progress",
    }
    is_auto = actor_type == ActorKind.AGENT
    ev = _record_audit_ev(
        db,
        oid=oid,
        actor_type=actor_type,
        actor_id=actor_id,
        actor_label=actor_label,
        is_auto=is_auto,
        is_toggle=False,
        target_id=row.id,
        trigger=row.suggestion_kind.value,
        proj_ids=[proj.id],
        people=_people_refs(
            [(proj.owner_user_id, "project_owner")],
            [(e, "assignee") for e in w_eids],
            u_map,
        ),
        before=before,
        after=after,
        now=now,
    )
    row.status = (
        cm.DispatchSuggestionStatus.AUTO_EXECUTED
        if is_auto
        else cm.DispatchSuggestionStatus.ADOPTED
    )
    row.audit_event_id, row.resolved_by_user_id, row.resolved_at = (
        ev.id,
        resolved_uid,
        now,
    )
    row.before_snapshot, row.after_snapshot = before, after
    db.add(row)
    _send_inbox(
        db,
        oid=oid,
        owner_uids=[proj.owner_user_id],
        emp_ids=w_eids,
        emp_users=emp_users,
        emps=emps,
        audit_id=ev.id,
        summary_zh=f"工作项「{work.title}」已推进为进行中",
        summary_en=f'Work item "{work.title}" moved to in_progress',
        is_auto=is_auto,
    )
    db.flush()


def _exec_staffing(
    principal: Principal,
    db: Session,
    *,
    uid: UUID,
    row: cm.CollabDispatchSuggestion,
    proj: cm.CollabGoal,
    emps: Mapping[UUID, om.Employee],
    u_map: Mapping[UUID, om.Employee | None],
    emp_users: Mapping[UUID, UUID],
    now: datetime,
) -> None:
    oid, pay = principal.org_id, row.action_payload
    wid, cand_eid = (
        parse_id(pay.get("work_id")) or row.work_id,
        parse_id(pay.get("candidate_employee_id")),
    )
    if wid is None or cand_eid is None:
        raise commit_gate.PatchConflict(tr("调度建议参数不完整，无法采纳"))
    work = commit_gate._lock_opt(db, cm.CollabWork, oid, wid)
    if work is None or work.goal_id != proj.id:
        raise commit_gate.PatchConflict(tr("关联工作项不存在或已失效"))
    from_eid, from_cid, src_pid = (
        parse_id(pay.get("from_employee_id")),
        parse_id(pay.get("from_commitment_id")),
        parse_id(pay.get("source_project_id")),
    )
    raw_alloc = pay.get("allocation_percent")
    alloc = raw_alloc if isinstance(raw_alloc, int) and 1 <= raw_alloc <= 100 else 20
    try:
        sd, ed = (
            date.fromisoformat(str(pay.get("start_date"))),
            date.fromisoformat(str(pay.get("end_date"))),
        )
    except ValueError:
        sd, ed = _clamp(work.window_start, work.window_end, proj)
    ops: list[sc.PatchOp] = []
    before_alloc: int | None = None
    if (
        from_cid
        and from_eid
        and (emp_users.get(from_eid) not in (None, uid))
        and bool(
            (
                set(routing.review_participants(db, oid, from_eid)[0])
                | set(routing.review_participants(db, oid, from_eid)[1])
            )
            - {uid}
        )
    ):
        fc = commit_gate._lock_opt(db, cm.CollabCommitment, oid, from_cid)
        if fc is not None and fc.status == cm.CommitmentStatus.ACTIVE:
            before_alloc = fc.allocation_percent
            rem = fc.allocation_percent - alloc
            ops.append(
                sc.UpsertCommitment(
                    sc.CommitmentEdge(
                        str(fc.id),
                        str(fc.employee_id),
                        str(fc.work_id),
                        rem,
                        fc.start_date,
                        fc.end_date,
                        fc.role_in_work,
                    )
                )
                if rem > 0
                else sc.RemoveCommitment(str(fc.id))
            )
    ops.append(
        sc.UpsertCommitment(
            sc.CommitmentEdge(
                str(uuid4()), str(cand_eid), str(work.id), alloc, sd, ed, "execution"
            )
        )
    )
    try:
        pr = commit_gate.propose_patch(
            principal,
            db,
            proj.id,
            sc.GraphPatch(tuple(ops), note=row.action_summary),
            allow_elastic=False,
            via="web",
            now=now,
        )
    except commit_gate.PatchValidationFailed:
        pr = commit_gate.propose_patch(
            principal,
            db,
            proj.id,
            sc.GraphPatch(tuple(ops), note=row.action_summary),
            allow_elastic=True,
            via="web",
            now=now,
        )

    apids, owner_refs, owner_uids = (
        [proj.id],
        [(proj.owner_user_id, "project_owner")],
        [proj.owner_user_id],
    )
    if (
        src_pid
        and src_pid != proj.id
        and (
            sp := db.exec(
                select(cm.CollabGoal).where(
                    cm.CollabGoal.org_id == oid, cm.CollabGoal.id == src_pid
                )
            ).one_or_none()
        )
    ):
        apids.append(sp.id)
        owner_refs.append((sp.owner_user_id, "source_owner"))
        owner_uids.append(sp.owner_user_id)
    emp_roles = [(cand_eid, "moved_member")] + (
        [(from_eid, "affected_member")] if from_eid and from_eid != cand_eid else []
    )
    notif_eids = [cand_eid] + ([from_eid] if from_eid and from_eid != cand_eid else [])
    before: dict[str, JsonValue] = {"project_id": str(proj.id), "work_id": str(work.id)}
    if from_eid:
        before["employee_id"] = str(from_eid)
    if before_alloc is not None:
        before["allocation_percent"] = before_alloc
    after: dict[str, JsonValue] = {
        "project_id": str(proj.id),
        "work_id": str(work.id),
        "employee_id": str(cand_eid),
        "allocation_percent": alloc,
        "start_date": sd.isoformat(),
        "end_date": ed.isoformat(),
    }
    ev = _record_audit_ev(
        db,
        oid=oid,
        actor_type=ActorKind.USER,
        actor_id=str(uid),
        actor_label=_actor_label(u_map, uid),
        is_auto=False,
        is_toggle=False,
        target_id=row.id,
        trigger=row.suggestion_kind.value,
        proj_ids=apids,
        people=_people_refs(owner_refs, emp_roles, u_map),
        before=before,
        after=after,
        now=now,
    )
    row.status, row.audit_event_id, row.resolved_by_user_id, row.resolved_at = (
        cm.DispatchSuggestionStatus.ADOPTED,
        ev.id,
        uid,
        now,
    )
    row.action_payload = {
        **pay,
        "patch_id": str(pr.id),
        "patch_status": pr.status.value,
    }
    row.before_snapshot, row.after_snapshot = before, after
    db.add(row)
    _send_inbox(
        db,
        oid=oid,
        owner_uids=owner_uids,
        emp_ids=notif_eids,
        emp_users=emp_users,
        emps=emps,
        audit_id=ev.id,
        summary_zh=f"已提交「{work.title}」跨项目人员调度方案（{alloc}%）",
        summary_en=f'Submitted staffing rebalance for "{work.title}" ({alloc}%)',
        is_auto=False,
    )
    db.flush()


def _auto_exec_project(
    db: Session,
    *,
    oid: UUID,
    proj: cm.CollabGoal,
    emps: Mapping[UUID, om.Employee],
    u_map: Mapping[UUID, om.Employee | None],
    emp_users: Mapping[UUID, UUID],
    now: datetime,
) -> list[UUID]:
    if not proj.auto_execute_enabled:
        return []
    DS = cm.CollabDispatchSuggestion
    rows = list(
        db.exec(
            select(DS)
            .where(
                DS.org_id == oid,
                DS.project_id == proj.id,
                DS.status == cm.DispatchSuggestionStatus.PENDING,
            )
            .order_by(col(DS.created_at), col(DS.id))
            .with_for_update()
        ).all()
    )
    done_ids: list[UUID] = []
    for r in rows:
        if r.suggestion_kind not in AUTO_EXECUTE_WHITELIST:
            continue
        try:
            _exec_wake(
                db,
                oid=oid,
                row=r,
                proj=proj,
                actor_type=ActorKind.AGENT,
                actor_id="agent-auto",
                actor_label="agent-auto",
                resolved_uid=None,
                emps=emps,
                u_map=u_map,
                emp_users=emp_users,
                now=now,
            )
            done_ids.append(r.id)
        except commit_gate.PatchConflict:
            continue
    return done_ids


def _proj_loads(
    principal: Principal,
    vis: cp.VisibilityMode,
    gp: bool,
    projects: Sequence[cm.CollabGoal],
    works_by_g: Mapping[UUID, Sequence[cm.CollabWork]],
    rels_by_g: Mapping[UUID, Sequence[cm.CollabRelation]],
    cmts_by_g: Mapping[UUID, Sequence[cm.CollabCommitment]],
    emps: Mapping[UUID, om.Employee],
    u_map: Mapping[UUID, om.Employee | None],
    by_pw: Mapping[tuple[str, date], sc.PersonWeekLoad],
    today: date,
) -> tuple[ProjectLoadSummaryOut, ...]:
    out: list[ProjectLoadSummaryOut] = []
    for p in projects:
        puid, pname, _ = queries._vis_u(principal, vis, p.owner_user_id, u_map, gp)
        works = works_by_g.get(p.id, ())
        wmap, up_t = {w.id: w for w in works}, defaultdict(list)
        for r in rels_by_g.get(p.id, ()):
            if (
                r.relation_kind == cm.RelationKind.WORK_DEPENDENCY
                and r.dependency_kind == cm.DependencyKind.FINISH_TO_START
                and r.source_work_id
                and r.target_work_id
            ):
                up_t[r.target_work_id].append(r.source_work_id)
        blk_wids = {
            w.id
            for w in works
            if (w.status != cm.WorkStatus.DONE and w.window_end < today)
            or (
                w.status == cm.WorkStatus.OPEN
                and any(
                    (uw := wmap.get(u)) is not None and uw.status != cm.WorkStatus.DONE
                    for u in up_t.get(w.id, ())
                )
            )
        }
        red, e_cmts = False, defaultdict(list)
        for c in cmts_by_g.get(p.id, ()):
            if not queries._can(principal, vis, emps.get(c.employee_id), gp):
                red = True
                continue
            e_cmts[c.employee_id].append(c)
        dots: list[ProjectMemberLoadDotOut] = []
        fn = bn = frn = 0
        for eid in sorted(e_cmts, key=str):
            cs = e_cmts[eid]
            is_blk = any(
                c.tracking_state == cm.CommitmentTrackingState.OVERDUE
                or c.work_id in blk_wids
                for c in cs
            )
            pk, cap = 0, 70
            for c in cs:
                for ws in sc.iter_weeks(c.start_date, c.end_date):
                    if pwl := by_pw.get((str(eid), ws)):
                        pk, cap = (
                            max(pk, pwl.total_load_percent),
                            pwl.regular_cap_percent or cap,
                        )
                    else:
                        pk = max(pk, c.allocation_percent)
            st: Literal["full", "blocked", "free"] = (
                "blocked" if is_blk else "full" if pk >= cap else "free"
            )
            bn, fn, frn = (
                bn + (st == "blocked"),
                fn + (st == "full"),
                frn + (st == "free"),
            )
            dots.append(
                ProjectMemberLoadDotOut(
                    employee_id=eid,
                    display_name=emps[eid].display_name,
                    status=st,
                    load_percent=pk,
                )
            )
        n = len(dots)
        bp = round(100 * bn / n) if n else 0
        fp = min(100 - bp, round(100 * fn / n)) if n else 0
        out.append(
            ProjectLoadSummaryOut(
                project_id=p.id,
                title=p.title,
                plan_goal_id=p.plan_goal_id,
                owner_user_id=puid,
                owner_name=pname,
                auto_execute_enabled=p.auto_execute_enabled,
                visible_member_count=n,
                full_percent=fp,
                blocked_percent=bp,
                free_percent=max(0, 100 - bp - fp) if n else 0,
                member_dots=tuple(dots),
                has_redacted_cross_department=red,
            )
        )
    return tuple(out)


def _sug_out(
    row: cm.CollabDispatchSuggestion,
    principal: Principal,
    vis: cp.VisibilityMode,
    u_map: Mapping[UUID, om.Employee | None],
    gp: bool,
    pt: Mapping[UUID, str],
    av: planning._AuditVis,
    valid_wids: frozenset[UUID],
) -> DispatchSuggestionOut:
    ppl, p_red = planning._resolve_audit_people(
        [{"employee_id": eid} for eid in row.affected_employee_ids], av
    )
    aps = tuple(
        planning.DispatchAuditProjectOut(
            project_id=pid, title=pt.get(pid, tr("已归档项目"))
        )
        for raw in row.affected_project_ids
        if (pid := parse_id(raw))
    )
    bs, b_red = planning._project_val(
        row.before_snapshot, av, pt, valid_work_ids=valid_wids
    )
    as_, a_red = planning._project_val(
        row.after_snapshot, av, pt, valid_work_ids=valid_wids
    )
    vruid, _, r_red = (
        queries._vis_u(principal, vis, row.resolved_by_user_id, u_map, gp)
        if row.resolved_by_user_id
        else (None, None, False)
    )
    red = p_red or b_red or a_red or r_red
    return DispatchSuggestionOut(
        id=row.id,
        project_id=row.project_id,
        project_title=pt.get(row.project_id, ""),
        work_id=row.work_id,
        suggestion_kind=row.suggestion_kind,
        fingerprint=row.fingerprint,
        status=row.status,
        is_critical=row.is_critical,
        auto_executable=row.suggestion_kind in AUTO_EXECUTE_WHITELIST,
        action_summary=tr("跨部门协作调度建议（已脱敏）")
        if red
        else row.action_summary,
        reason=tr("涉及跨部门成员，受当前可见范围限制暂不展示明细")
        if red
        else row.reason,
        expected_benefit="" if red else row.expected_benefit,
        affected_projects=aps,
        affected_people=tuple(ppl),
        before_snapshot=bs if isinstance(bs, dict) else {},
        after_snapshot=as_ if isinstance(as_, dict) else {},
        audit_event_id=row.audit_event_id,
        resolved_by_user_id=vruid,
        resolved_at=row.resolved_at,
        has_redacted_cross_department=red,
        created_at=row.created_at,
    )


def _load_data(
    db: Session, oid: UUID, projs: Sequence[cm.CollabGoal]
) -> tuple[
    dict[UUID, list[cm.CollabWork]],
    dict[UUID, list[cm.CollabRelation]],
    dict[UUID, list[cm.CollabCommitment]],
]:
    pids = [p.id for p in projs]
    wbg: dict[UUID, list[cm.CollabWork]] = defaultdict(list)
    rbg: dict[UUID, list[cm.CollabRelation]] = defaultdict(list)
    cbg: dict[UUID, list[cm.CollabCommitment]] = defaultdict(list)
    if not pids:
        return wbg, rbg, cbg
    CW, CR, CC = cm.CollabWork, cm.CollabRelation, cm.CollabCommitment
    for w in db.exec(
        select(CW)
        .where(CW.org_id == oid, col(CW.goal_id).in_(pids))
        .order_by(col(CW.id))
    ).all():
        wbg[w.goal_id].append(w)
    for r in db.exec(
        select(CR)
        .where(CR.org_id == oid, col(CR.goal_id).in_(pids))
        .order_by(col(CR.id))
    ).all():
        rbg[r.goal_id].append(r)
    for c in db.exec(
        select(CC)
        .where(
            CC.org_id == oid,
            col(CC.goal_id).in_(pids),
            CC.status == cm.CommitmentStatus.ACTIVE,
        )
        .order_by(col(CC.id))
    ).all():
        cbg[c.goal_id].append(c)
    return wbg, rbg, cbg


def get_dispatch_overview(
    principal: Principal,
    session: Session,
    *,
    plan_goal_id: UUID | None = None,
    project_id: UUID | None = None,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
) -> DispatchOverviewOut:
    """Refresh deterministic suggestions, auto-execute whitelisted items, and return redacted overview."""
    vis = queries._setup(principal, session, org_id)
    oid, gp, now = principal.org_id, is_authorized_global_planner, utc_now()
    CG = cm.CollabGoal
    pq = select(CG).where(
        CG.org_id == oid,
        col(CG.status).not_in((cm.GoalStatus.COMPLETED, cm.GoalStatus.CANCELLED)),
    )
    if plan_goal_id is not None:
        pq = pq.where(CG.plan_goal_id == plan_goal_id)
    if project_id is not None:
        pq = pq.where(CG.id == project_id)
    projs = list(session.exec(pq.order_by(col(CG.created_at).desc(), col(CG.id))).all())
    if not projs:
        return DispatchOverviewOut()
    emps, u_map = queries._people(session, oid)
    emp_users = _active_emp_users(session, oid)
    wbg, rbg, cbg = _load_data(session, oid, projs)
    cands, by_pw = _build_candidates(
        principal, session, vis, gp, projs, wbg, rbg, cbg, emps, emp_users
    )
    pids = [p.id for p in projs]
    _sync_suggestions(session, oid, pids, cands)
    for proj in projs:
        if proj.auto_execute_enabled:
            _auto_exec_project(
                session,
                oid=oid,
                proj=proj,
                emps=emps,
                u_map=u_map,
                emp_users=emp_users,
                now=now,
            )
    DS = cm.CollabDispatchSuggestion
    rows = list(
        session.exec(
            select(DS)
            .where(DS.org_id == oid, col(DS.project_id).in_(pids))
            .order_by(col(DS.is_critical).desc(), col(DS.created_at).desc(), col(DS.id))
        ).all()
    )
    loads = _proj_loads(
        principal, vis, gp, projs, wbg, rbg, cbg, emps, u_map, by_pw, now.date()
    )
    all_pids = {p.id for p in projs} | {
        u for r in rows for raw in r.affected_project_ids if (u := parse_id(raw))
    }
    pt = planning._proj_titles(session, oid, all_pids)
    vw = frozenset(w.id for ws in wbg.values() for w in ws)
    av = planning._build_audit_vis(
        principal, vis, emps, u_map, gp, tr("跨部门协作成员（已脱敏）")
    )
    return DispatchOverviewOut(
        project_loads=loads,
        suggestions=tuple(
            _sug_out(r, principal, vis, u_map, gp, pt, av, vw) for r in rows
        ),
    )


def _load_for_action(
    principal: Principal, db: Session, suggestion_id: UUID
) -> tuple[
    UUID,
    cp.VisibilityMode,
    cm.CollabDispatchSuggestion,
    cm.CollabGoal,
    dict[UUID, om.Employee],
    dict[UUID, om.Employee | None],
]:
    vis = queries._setup(principal, db, None)
    uid, oid = _require_user(principal), principal.org_id
    DS = cm.CollabDispatchSuggestion
    row = db.exec(
        select(DS).where(DS.org_id == oid, DS.id == suggestion_id).with_for_update()
    ).one_or_none()
    if row is None:
        raise commit_gate.CollabNotFound(tr("未找到该调度建议"))
    proj = commit_gate._lock_opt(db, cm.CollabGoal, oid, row.project_id)
    if proj is None:
        raise commit_gate.CollabNotFound(tr("未找到该协作项目"))
    emps, u_map = queries._people(db, oid)
    if not _can_manage(principal, proj, u_map):
        raise cp.CollabForbidden(tr("无权操作该项目的调度建议"))
    return uid, vis, row, proj, emps, u_map


def _one_out(
    db: Session,
    row: cm.CollabDispatchSuggestion,
    principal: Principal,
    vis: cp.VisibilityMode,
    emps: Mapping[UUID, om.Employee],
    u_map: Mapping[UUID, om.Employee | None],
) -> DispatchSuggestionOut:
    oid = principal.org_id
    pids = {row.project_id} | {
        u for raw in row.affected_project_ids if (u := parse_id(raw))
    }
    pt = planning._proj_titles(db, oid, pids)
    vw = planning._existing_ids(
        db, cm.CollabWork, oid, {row.work_id} if row.work_id else set()
    )
    av = planning._build_audit_vis(
        principal, vis, emps, u_map, False, tr("跨部门协作成员（已脱敏）")
    )
    return _sug_out(row, principal, vis, u_map, False, pt, av, vw)


def adopt_suggestion(
    principal: Principal, session: Session, suggestion_id: UUID
) -> DispatchSuggestionOut:
    """Adopt a pending dispatch suggestion atomically with InboxItem and AuditEvent."""
    uid, vis, row, proj, emps, u_map = _load_for_action(
        principal, session, suggestion_id
    )
    if row.status != cm.DispatchSuggestionStatus.PENDING:
        raise commit_gate.PatchConflict(tr("该调度建议已处理或已忽略，无法重复采纳"))
    oid, now = principal.org_id, utc_now()
    emp_users = _active_emp_users(session, oid)
    if row.suggestion_kind == cm.DispatchSuggestionKind.WAKE_DOWNSTREAM:
        _exec_wake(
            session,
            oid=oid,
            row=row,
            proj=proj,
            actor_type=ActorKind.USER,
            actor_id=str(uid),
            actor_label=_actor_label(u_map, uid),
            resolved_uid=uid,
            emps=emps,
            u_map=u_map,
            emp_users=emp_users,
            now=now,
        )
    else:
        _exec_staffing(
            principal,
            session,
            uid=uid,
            row=row,
            proj=proj,
            emps=emps,
            u_map=u_map,
            emp_users=emp_users,
            now=now,
        )
    return _one_out(session, row, principal, vis, emps, u_map)


def ignore_suggestion(
    principal: Principal, session: Session, suggestion_id: UUID
) -> DispatchSuggestionOut:
    """Ignore a pending dispatch suggestion and suppress duplicate regeneration."""
    uid, vis, row, _, emps, u_map = _load_for_action(principal, session, suggestion_id)
    if row.status in (
        cm.DispatchSuggestionStatus.ADOPTED,
        cm.DispatchSuggestionStatus.AUTO_EXECUTED,
    ):
        raise commit_gate.PatchConflict(tr("已生效的调度建议不可忽略"))
    if row.status == cm.DispatchSuggestionStatus.PENDING:
        row.status, row.resolved_by_user_id, row.resolved_at = (
            cm.DispatchSuggestionStatus.IGNORED,
            uid,
            utc_now(),
        )
        session.add(row)
        session.flush()
    return _one_out(session, row, principal, vis, emps, u_map)


def restore_suggestion(
    principal: Principal, session: Session, suggestion_id: UUID
) -> DispatchSuggestionOut:
    """Restore an ignored dispatch suggestion back to pending."""
    _, vis, row, _, emps, u_map = _load_for_action(principal, session, suggestion_id)
    if row.status in (
        cm.DispatchSuggestionStatus.ADOPTED,
        cm.DispatchSuggestionStatus.AUTO_EXECUTED,
    ):
        raise commit_gate.PatchConflict(tr("已生效的调度建议无需恢复"))
    if row.status == cm.DispatchSuggestionStatus.IGNORED:
        row.status, row.resolved_by_user_id, row.resolved_at = (
            cm.DispatchSuggestionStatus.PENDING,
            None,
            None,
        )
        session.add(row)
        session.flush()
    return _one_out(session, row, principal, vis, emps, u_map)


def toggle_project_auto_execute(
    principal: Principal,
    session: Session,
    project_id: UUID,
    body: AutoExecuteToggleInput,
) -> AutoExecuteToggleOut:
    """Toggle per-project auto_execute_enabled; when enabled, auto-execute whitelisted wakeups."""
    vis = queries._setup(principal, session, None)
    uid, oid, now = _require_user(principal), principal.org_id, utc_now()
    proj = commit_gate._lock_opt(session, cm.CollabGoal, oid, project_id)
    if proj is None:
        raise commit_gate.CollabNotFound(tr("未找到该协作项目"))
    if not (principal.is_org_admin or proj.owner_user_id == uid):
        raise cp.CollabForbidden(tr("仅项目负责人或企业管理员可切换自动执行开关"))
    emps, u_map = queries._people(session, oid)
    emp_users = _active_emp_users(session, oid)
    old_val, new_val = proj.auto_execute_enabled, bool(body.enabled)
    proj.auto_execute_enabled = new_val
    session.add(proj)
    session.flush()
    _record_audit_ev(
        session,
        oid=oid,
        actor_type=ActorKind.USER,
        actor_id=str(uid),
        actor_label=_actor_label(u_map, uid),
        is_auto=False,
        is_toggle=True,
        target_id=proj.id,
        trigger="auto_execute_toggle",
        proj_ids=[proj.id],
        people=_people_refs([(proj.owner_user_id, "project_owner")], (), u_map),
        before={"project_id": str(proj.id), "auto_execute_enabled": old_val},
        after={"project_id": str(proj.id), "auto_execute_enabled": new_val},
        now=now,
    )
    done_ids: list[UUID] = []
    if new_val:
        wbg, rbg, cbg = _load_data(session, oid, [proj])
        cands, _ = _build_candidates(
            principal, session, vis, False, [proj], wbg, rbg, cbg, emps, emp_users
        )
        _sync_suggestions(session, oid, [proj.id], cands)
        done_ids = _auto_exec_project(
            session,
            oid=oid,
            proj=proj,
            emps=emps,
            u_map=u_map,
            emp_users=emp_users,
            now=now,
        )
    return AutoExecuteToggleOut(
        project_id=proj.id,
        auto_execute_enabled=proj.auto_execute_enabled,
        auto_executed_count=len(done_ids),
        auto_executed_suggestion_ids=tuple(done_ids),
    )
