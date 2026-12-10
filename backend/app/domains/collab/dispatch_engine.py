"""Deterministic Agent dispatch suggestion engine, whitelist auto-execution, and atomic audit/inbox closed loop."""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StrictBool
from sqlalchemy.dialects.postgresql import insert as pg_insert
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
from app.i18n import bilingual, current_locale, tr
from app.models import User

AUTO_EXECUTE_WHITELIST: frozenset[cm.DispatchSuggestionKind] = frozenset(
    {cm.DispatchSuggestionKind.WAKE_DOWNSTREAM}
)
_TERM_GOAL = (cm.GoalStatus.COMPLETED, cm.GoalStatus.CANCELLED)
_TERM_WORK = (cm.WorkStatus.DONE, cm.WorkStatus.CANCELLED)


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


@dataclass(frozen=True, slots=True)
class _Ctx:
    oid: UUID
    emps: Mapping[UUID, om.Employee]
    u_map: Mapping[UUID, om.Employee | None]
    emp_users: Mapping[UUID, UUID]
    now: datetime


@dataclass(frozen=True, slots=True)
class _Actor:
    kind: ActorKind
    id: str
    label: str
    uid: UUID | None


_AGENT_ACTOR = _Actor(ActorKind.AGENT, "agent-auto", "agent-auto", None)


def _user_actor(u_map: Mapping[UUID, om.Employee | None], uid: UUID) -> _Actor:
    emp = u_map.get(uid)
    lbl = emp.display_name if emp and emp.display_name else str(uid)
    return _Actor(ActorKind.USER, str(uid), lbl, uid)


def _load_ctx(db: Session, oid: UUID, now: datetime | None = None) -> _Ctx:
    emps, u_map = queries._people(db, oid)
    return _Ctx(oid, emps, u_map, _active_emp_users(db, oid), now or utc_now())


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


def _fp(kind: cm.DispatchSuggestionKind, *parts: object) -> str:
    raw = "|".join(str(p) for p in parts)
    return f"{kind.value}:{hashlib.sha256(raw.encode()).hexdigest()[:24]}"


def _require_user(p: Principal) -> UUID:
    if p.actor_type != ActorKind.USER or p.user_id is None:
        raise cp.CollabForbidden(tr("系统账号不可执行调度操作"))
    return p.user_id


def _can_manage(
    p: Principal, proj: cm.CollabGoal, u_map: Mapping[UUID, om.Employee | None]
) -> bool:
    if (
        p.is_org_admin
        or p.user_id == proj.owner_user_id
        or manages_department(p, proj.context_department_id)
    ):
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


def _record_audit_ev(
    db: Session,
    ctx: _Ctx,
    act_by: _Actor,
    *,
    is_toggle: bool,
    target_id: UUID,
    trigger: str,
    proj_ids: Sequence[UUID],
    people: Sequence[dict[str, JsonValue]],
    before: dict[str, JsonValue],
    after: dict[str, JsonValue],
) -> AuditEvent:
    is_auto = act_by.kind == ActorKind.AGENT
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
        "actor": act_by.label,
        "affected_projects": [str(p) for p in proj_ids],
        "affected_people": list(people),
        "before": before,
        "after": after,
        "timestamp": ctx.now.isoformat(),
        "mode": "auto" if is_auto else "suggest",
    }
    return record_audit(
        db,
        org_id=ctx.oid,
        actor_type=act_by.kind,
        actor_id=act_by.id,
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
    ctx: _Ctx,
    owner_uids: Sequence[UUID],
    emp_ids: Sequence[UUID],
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
    active_u = set(ctx.emp_users.values()) | {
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
        if (e_uid := ctx.emp_users.get(eid)) is not None:
            if e_uid not in seen_u:
                seen_u.add(e_uid)
                targets.append((e_uid, None))
        elif (
            (e := ctx.emps.get(eid)) is not None
            and e.employment_status == om.EmploymentStatus.ACTIVE
            and eid not in seen_e
        ):
            seen_e.add(eid)
            targets.append((None, eid))
    for r_uid, r_eid in targets:
        add_item(
            db,
            InboxItem(
                org_id=ctx.oid,
                recipient_user_id=r_uid,
                recipient_employee_id=r_eid,
                kind=InboxKind.CAPACITY,
                target_type=InboxTargetType.COLLAB_DISPATCH,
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
    wnode: sc.WorkNode | None,
    graph: sc.WorldGraph,
    ctx: _Ctx,
    by_pw: Mapping[tuple[str, date], sc.PersonWeekLoad],
    assigned: set[UUID],
    emp_projs: Mapping[UUID, list[UUID]],
    proj: cm.CollabGoal,
    sd: date,
    ed: date,
    *,
    other_only: bool = False,
    min_free: int = 1,
) -> tuple[om.Employee, int, UUID | None] | None:
    reqs = [r for r in (wnode.required_capabilities if wnode else ()) if r.required]
    best: tuple[tuple[int, int, int, str], om.Employee, int, UUID | None] | None = None
    for eid in sorted(ctx.emp_users, key=str):
        emp = ctx.emps.get(eid)
        if (
            eid in assigned
            or emp is None
            or emp.employment_status != om.EmploymentStatus.ACTIVE
        ):
            continue
        others = [p for p in emp_projs.get(eid, ()) if p != proj.id]
        if (other_only and not others) or (
            fp := _cand_free(by_pw, eid, sd, ed)
        ) < min_free:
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


def _parse_iso(val: JsonValue) -> date | None:
    if not isinstance(val, str):
        return None
    try:
        return date.fromisoformat(val)
    except ValueError:
        return None


def _is_int(val: JsonValue) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _match_opt_date(pay: Mapping[str, JsonValue], key: str, expected: date) -> bool:
    if key not in pay or pay[key] is None:
        return True
    return _parse_iso(pay[key]) == expected


def _commit_snaps(
    from_eid: UUID | None,
    before_alloc: int | None,
    cand_eid: UUID,
    alloc: int,
    sd: date,
    ed: date,
) -> tuple[list[JsonValue], list[JsonValue]]:
    sd_s, ed_s = sd.isoformat(), ed.isoformat()
    bs: list[JsonValue] = (
        [
            {
                "employee_id": str(from_eid),
                "allocation_percent": before_alloc,
                "start_date": sd_s,
                "end_date": ed_s,
            }
        ]
        if from_eid and before_alloc is not None
        else []
    )
    bs.append({"employee_id": str(cand_eid), "allocation_percent": 0})
    as_: list[JsonValue] = (
        [
            {
                "employee_id": str(from_eid),
                "allocation_percent": before_alloc - alloc,
                "start_date": sd_s,
                "end_date": ed_s,
            }
        ]
        if from_eid and before_alloc is not None and before_alloc > alloc
        else []
    )
    as_.append(
        {
            "employee_id": str(cand_eid),
            "allocation_percent": alloc,
            "start_date": sd_s,
            "end_date": ed_s,
        }
    )
    return bs, as_


def _i18n_dict(
    summary_en: str, reason_en: str, benefit_en: str
) -> dict[str, JsonValue]:
    return {
        "action_summary_en": summary_en,
        "reason_en": reason_en,
        "expected_benefit_en": benefit_en,
    }


def _staff_cand(
    proj: cm.CollabGoal,
    w: cm.CollabWork,
    kind: cm.DispatchSuggestionKind,
    fp_parts: tuple[object, ...],
    is_crit: bool,
    summary_pair: tuple[str, str],
    reason_pair: tuple[str, str],
    benefit_pair: tuple[str, str],
    ce: om.Employee,
    spid: UUID | None,
    ov_cmt: cm.CollabCommitment | None,
    alloc: int,
    sd: date,
    ed: date,
) -> _Cand:
    summary, summary_en = summary_pair
    reason, reason_en = reason_pair
    benefit, benefit_en = benefit_pair
    apids = [str(proj.id)] + ([str(spid)] if spid and spid != proj.id else [])
    aeids = [str(ce.id)] + ([str(ov_cmt.employee_id)] if ov_cmt else [])
    feid = ov_cmt.employee_id if ov_cmt else None
    balloc = ov_cmt.allocation_percent if ov_cmt else None
    bs_c, as_c = _commit_snaps(feid, balloc, ce.id, alloc, sd, ed)
    return _Cand(
        proj.id,
        w.id,
        kind,
        _fp(kind, *fp_parts),
        is_crit,
        summary,
        reason,
        benefit,
        apids,
        aeids,
        {"project_id": str(proj.id), "work_id": str(w.id), "commitments": bs_c},
        {"project_id": str(proj.id), "work_id": str(w.id), "commitments": as_c},
        {
            "work_id": str(w.id),
            "candidate_employee_id": str(ce.id),
            "from_employee_id": str(feid) if feid else None,
            "from_commitment_id": str(ov_cmt.id) if ov_cmt else None,
            "expected_from_alloc": balloc,
            "expected_from_start": ov_cmt.start_date.isoformat() if ov_cmt else None,
            "expected_from_end": ov_cmt.end_date.isoformat() if ov_cmt else None,
            "expected_work_start": w.window_start.isoformat(),
            "expected_work_end": w.window_end.isoformat(),
            "source_project_id": str(spid) if spid else None,
            "allocation_percent": alloc,
            "start_date": sd.isoformat(),
            "end_date": ed.isoformat(),
            "i18n": _i18n_dict(summary_en, reason_en, benefit_en),
        },
    )


def _work_dep_edges(
    work_id: UUID, rels: Sequence[cm.CollabRelation]
) -> list[tuple[UUID, cm.DependencyKind]]:
    return [
        (r.source_work_id, r.dependency_kind)
        for r in rels
        if r.relation_kind == cm.RelationKind.WORK_DEPENDENCY
        and r.target_work_id == work_id
        and r.source_work_id is not None
        and r.dependency_kind
        in (cm.DependencyKind.FINISH_TO_START, cm.DependencyKind.START_TO_START)
    ]


def _predecessors_satisfied(
    work_id: UUID,
    rels: Sequence[cm.CollabRelation],
    work_status_map: Mapping[UUID, cm.WorkStatus],
) -> bool:
    """Return True iff work_id has >= 1 dependency predecessor and every predecessor satisfies its edge kind."""
    edges = _work_dep_edges(work_id, rels)
    if not edges:
        return False
    for src_id, dep_kind in edges:
        st = work_status_map.get(src_id)
        if dep_kind == cm.DependencyKind.FINISH_TO_START:
            if st != cm.WorkStatus.DONE:
                return False
        elif dep_kind == cm.DependencyKind.START_TO_START:
            if st not in (cm.WorkStatus.IN_PROGRESS, cm.WorkStatus.DONE):
                return False
        else:
            return False
    return True


def _build_candidates(
    db: Session,
    ctx: _Ctx,
    projects: Sequence[cm.CollabGoal],
    works_by_g: Mapping[UUID, Sequence[cm.CollabWork]],
    rels_by_g: Mapping[UUID, Sequence[cm.CollabRelation]],
    cmts_by_g: Mapping[UUID, Sequence[cm.CollabCommitment]],
) -> tuple[list[_Cand], sc.WorldGraph, dict[tuple[str, date], sc.PersonWeekLoad]]:
    graph = graph_store.load_world_graph(db, ctx.oid, include_pending_holds=True)
    by_pw = {
        (r.person_id, r.week_start): r for r in sc.project_workload(graph).person_weeks
    }
    emp_projs: dict[UUID, list[UUID]] = defaultdict(list)
    CC = cm.CollabCommitment
    for eid, gid in db.exec(
        select(CC.employee_id, CC.goal_id)
        .where(CC.org_id == ctx.oid, CC.status == cm.CommitmentStatus.ACTIVE)
        .order_by(col(CC.goal_id))
    ).all():
        if gid not in emp_projs[eid]:
            emp_projs[eid].append(gid)

    def _pick(
        proj: cm.CollabGoal,
        wnode: sc.WorkNode | None,
        assigned: set[UUID],
        s_d: date,
        e_d: date,
        *,
        min_f: int,
        other: bool = False,
    ) -> tuple[om.Employee, int, UUID | None] | None:
        return _pick_cand(
            wnode,
            graph,
            ctx,
            by_pw,
            assigned,
            emp_projs,
            proj,
            s_d,
            e_d,
            other_only=other,
            min_free=min_f,
        )

    cands: list[_Cand] = []
    for proj in projects:
        works, rels = works_by_g.get(proj.id, ()), rels_by_g.get(proj.id, ())
        c_by_w = defaultdict(list)
        for c in cmts_by_g.get(proj.id, ()):
            c_by_w[c.work_id].append(c)
        w_status = {w.id: w.status for w in works}
        for w in works:
            if w.status == cm.WorkStatus.OPEN and _predecessors_satisfied(
                w.id, rels, w_status
            ):
                ups = {src for src, _ in _work_dep_edges(w.id, rels)}
                s_zh, s_en = bilingual(
                    "唤醒下游工作项「{title}」并推进为进行中", title=w.title
                )
                r_zh, r_en = bilingual(
                    "前置 {count} 项上游依赖条件已全部满足", count=len(ups)
                )
                b_zh, b_en = bilingual("消除等待空窗，下游可立即启动")
                cands.append(
                    _Cand(
                        proj.id,
                        w.id,
                        cm.DispatchSuggestionKind.WAKE_DOWNSTREAM,
                        _fp(cm.DispatchSuggestionKind.WAKE_DOWNSTREAM, w.id),
                        False,
                        s_zh,
                        r_zh,
                        b_zh,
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
                        {"work_id": str(w.id), "i18n": _i18n_dict(s_en, r_en, b_en)},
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
            if w.status in _TERM_WORK:
                continue
            wcs, wnode = c_by_w[w.id], graph.work(str(w.id))
            assigned = {c.employee_id for c in wcs}
            ov_cmt, ov_pk, ov_cap = None, 0, 70
            for c in wcs:
                if c.start_date > c.end_date:
                    continue
                for ws in sc.iter_weeks(c.start_date, c.end_date):
                    if (
                        (pwl := by_pw.get((str(c.employee_id), ws)))
                        and pwl.total_load_percent > pwl.regular_cap_percent
                        and pwl.total_load_percent > ov_pk
                    ):
                        ov_pk, ov_cap, ov_cmt = (
                            pwl.total_load_percent,
                            pwl.regular_cap_percent,
                            c,
                        )

            is_od = w.window_end > proj.target_end
            if str(w.id) in crit_wids and (is_od or str(w.id) in ov_wids):
                sd, ed = (
                    (ov_cmt.start_date, ov_cmt.end_date)
                    if ov_cmt is not None
                    else _clamp(w.window_start, w.window_end, proj)
                )
                need_offload = ov_cmt is not None and (ov_pk - ov_cap) > 0
                min_f = (
                    (ov_pk - ov_cap)
                    if need_offload
                    and ov_cmt
                    and ov_cmt.allocation_percent >= (ov_pk - ov_cap)
                    else 1
                )
                if (
                    sd <= ed
                    and (
                        not need_offload
                        or (ov_cmt and ov_cmt.allocation_percent >= (ov_pk - ov_cap))
                    )
                    and (hit := _pick(proj, wnode, assigned, sd, ed, min_f=min_f))
                    is not None
                ):
                    ce, fp, spid = hit
                    alloc = max(
                        min_f, min(ov_cmt.allocation_percent if ov_cmt else 30, fp, 50)
                    )
                    rsn = (
                        bilingual("关键路径工作项存在超期风险")
                        if is_od
                        else bilingual(
                            "关键路径负责人周负荷达 {peak}%（超常规上限 {cap}%）",
                            peak=ov_pk,
                            cap=ov_cap,
                        )
                    )
                    cands.append(
                        _staff_cand(
                            proj,
                            w,
                            cm.DispatchSuggestionKind.CRITICAL_PATH_BLOCKER,
                            (w.id,),
                            True,
                            bilingual(
                                "为关键路径工作项「{title}」增派协助成员 {member}（{alloc}%）",
                                title=w.title,
                                member=ce.display_name,
                                alloc=alloc,
                            ),
                            rsn,
                            bilingual(
                                "分担 {alloc}% 工作量并缓解关键路径延期风险",
                                alloc=alloc,
                            ),
                            ce,
                            spid,
                            ov_cmt,
                            alloc,
                            sd,
                            ed,
                        )
                    )
                    emitted.add(w.id)
            if ov_cmt is not None and w.id not in emitted:
                sd, ed = ov_cmt.start_date, ov_cmt.end_date
                excess = max(1, ov_pk - ov_cap)
                if (
                    sd <= ed
                    and ov_cmt.allocation_percent >= excess
                    and (
                        hit := _pick(
                            proj, wnode, assigned, sd, ed, min_f=excess, other=True
                        )
                    )
                    is not None
                ):
                    ce, fp, spid = hit
                    tr_pct = max(
                        excess, min(ov_cmt.allocation_percent, fp, max(excess, 20))
                    )
                    fe = ctx.emps.get(ov_cmt.employee_id)
                    fn = fe.display_name if fe else str(ov_cmt.employee_id)
                    cands.append(
                        _staff_cand(
                            proj,
                            w,
                            cm.DispatchSuggestionKind.LOAD_REBALANCE,
                            (w.id, ov_cmt.employee_id),
                            False,
                            bilingual(
                                "将「{title}」的 {alloc}% 负荷由 {from_member} 分流至 {to_member}",
                                title=w.title,
                                alloc=tr_pct,
                                from_member=fn,
                                to_member=ce.display_name,
                            ),
                            bilingual(
                                "{from_member} 峰值负荷 {peak}% 超过常规上限 {cap}%，{to_member} 具备 {free}% 空闲配额",
                                from_member=fn,
                                peak=ov_pk,
                                cap=ov_cap,
                                to_member=ce.display_name,
                                free=fp,
                            ),
                            bilingual(
                                "目标成员峰值负荷预计由 {peak}% 降至 {after}%",
                                peak=ov_pk,
                                after=max(0, ov_pk - tr_pct),
                            ),
                            ce,
                            spid,
                            ov_cmt,
                            tr_pct,
                            sd,
                            ed,
                        )
                    )
    return cands, graph, by_pw


def _pending_payload_still_valid(
    row: cm.CollabDispatchSuggestion,
    graph: sc.WorldGraph,
    by_pw: Mapping[tuple[str, date], sc.PersonWeekLoad],
    ctx: _Ctx,
) -> bool:
    if row.suggestion_kind == cm.DispatchSuggestionKind.WAKE_DOWNSTREAM:
        return True
    pay = row.action_payload
    cand_eid, raw_alloc = (
        parse_id(pay.get("candidate_employee_id")),
        pay.get("allocation_percent"),
    )
    if (
        cand_eid is None
        or cand_eid not in ctx.emp_users
        or (emp := ctx.emps.get(cand_eid)) is None
        or emp.employment_status != om.EmploymentStatus.ACTIVE
        or not _is_int(raw_alloc)
        or not isinstance(raw_alloc, int)
        or raw_alloc < 1
    ):
        return False
    sd, ed = _parse_iso(pay.get("start_date")), _parse_iso(pay.get("end_date"))
    if (
        sd is None
        or ed is None
        or sd > ed
        or _cand_free(by_pw, cand_eid, sd, ed) < raw_alloc
    ):
        return False
    wid = parse_id(pay.get("work_id")) or row.work_id
    if (
        wid is not None
        and (wn := graph.work(str(wid))) is not None
        and not (
            _match_opt_date(pay, "expected_work_start", wn.window_start)
            and _match_opt_date(pay, "expected_work_end", wn.window_end)
        )
    ):
        return False
    feid, fcid = (
        parse_id(pay.get("from_employee_id")),
        parse_id(pay.get("from_commitment_id")),
    )
    if feid is not None and fcid is None:
        return False
    if fcid is not None:
        c, exp = graph.commitment(str(fcid)), pay.get("expected_from_alloc")
        if (
            c is None
            or c.allocation_percent < raw_alloc
            or c.start_date != sd
            or c.end_date != ed
            or (feid is not None and c.person_id != str(feid))
            or (wid is not None and c.work_id != str(wid))
            or (exp is not None and (not _is_int(exp) or c.allocation_percent != exp))
            or not (
                _match_opt_date(pay, "expected_from_start", c.start_date)
                and _match_opt_date(pay, "expected_from_end", c.end_date)
            )
        ):
            return False
    return True


def _payload_without_i18n(
    payload: Mapping[str, JsonValue],
) -> dict[str, JsonValue]:
    return {k: v for k, v in payload.items() if k != "i18n"}


def _same_action_spec(row: cm.CollabDispatchSuggestion, c: _Cand) -> bool:
    return (
        row.work_id == c.work_id
        and row.is_critical == c.is_critical
        and row.affected_project_ids == c.affected_project_ids
        and row.affected_employee_ids == c.affected_employee_ids
        and row.before_snapshot == c.before_snapshot
        and row.after_snapshot == c.after_snapshot
        and isinstance(row.action_payload, Mapping)
        and _payload_without_i18n(row.action_payload)
        == _payload_without_i18n(c.action_payload)
    )


def _sync_suggestions(
    db: Session,
    ctx: _Ctx,
    pids: Sequence[UUID],
    cands: Sequence[_Cand],
    graph: sc.WorldGraph,
    by_pw: Mapping[tuple[str, date], sc.PersonWeekLoad],
) -> None:
    if not pids:
        return
    DS = cm.CollabDispatchSuggestion
    existing = list(
        db.exec(
            select(DS)
            .where(DS.org_id == ctx.oid, col(DS.project_id).in_(pids))
            .with_for_update()
        ).all()
    )
    by_fp = {(r.project_id, r.fingerprint): r for r in existing}
    live = {(c.project_id, c.fingerprint) for c in cands}
    for r in existing:
        if r.status == cm.DispatchSuggestionStatus.PENDING and (
            r.work_id is None
            or (r.project_id, r.fingerprint) not in live
            or not _pending_payload_still_valid(r, graph, by_pw, ctx)
        ):
            db.delete(r)
            by_fp.pop((r.project_id, r.fingerprint), None)
    db.flush()
    for c in cands:
        if (row := by_fp.get((c.project_id, c.fingerprint))) is not None:
            if row.status == cm.DispatchSuggestionStatus.PENDING and _same_action_spec(
                row, c
            ):
                c_i18n = c.action_payload.get("i18n")
                cur_i18n = row.action_payload.get("i18n")
                if (
                    row.action_summary != c.action_summary
                    or row.reason != c.reason
                    or row.expected_benefit != c.expected_benefit
                    or cur_i18n != c_i18n
                ):
                    row.action_summary = c.action_summary
                    row.reason = c.reason
                    row.expected_benefit = c.expected_benefit
                    if c_i18n is not None:
                        row.action_payload = {**row.action_payload, "i18n": c_i18n}
                    db.add(row)
            continue  # Never mutate ignored, resolved, or diverged valid pending rows.
        db.execute(
            pg_insert(DS)
            .values(
                id=uuid4(),
                org_id=ctx.oid,
                project_id=c.project_id,
                work_id=c.work_id,
                suggestion_kind=c.kind,
                fingerprint=c.fingerprint,
                status=cm.DispatchSuggestionStatus.PENDING,
                is_critical=c.is_critical,
                action_summary=c.action_summary,
                reason=c.reason,
                expected_benefit=c.expected_benefit,
                affected_project_ids=c.affected_project_ids,
                affected_employee_ids=c.affected_employee_ids,
                before_snapshot=c.before_snapshot,
                after_snapshot=c.after_snapshot,
                action_payload=c.action_payload,
            )
            .on_conflict_do_nothing(
                constraint="uq_collab_dispatch_suggestion_fingerprint"
            )
        )
    db.flush()


def _finalize_applied(
    db: Session,
    ctx: _Ctx,
    act_by: _Actor,
    row: cm.CollabDispatchSuggestion,
    proj_ids: Sequence[UUID],
    people_refs: Sequence[dict[str, JsonValue]],
    owner_uids: Sequence[UUID],
    notif_eids: Sequence[UUID],
    before: dict[str, JsonValue],
    after: dict[str, JsonValue],
    summary_zh: str,
    summary_en: str,
    extra_payload: dict[str, JsonValue] | None = None,
) -> None:
    is_auto = act_by.kind == ActorKind.AGENT
    ev = _record_audit_ev(
        db,
        ctx,
        act_by,
        is_toggle=False,
        target_id=row.id,
        trigger=row.suggestion_kind.value,
        proj_ids=proj_ids,
        people=people_refs,
        before=before,
        after=after,
    )
    row.status = (
        cm.DispatchSuggestionStatus.AUTO_EXECUTED
        if is_auto
        else cm.DispatchSuggestionStatus.ADOPTED
    )
    row.audit_event_id, row.resolved_by_user_id, row.resolved_at = (
        ev.id,
        act_by.uid,
        ctx.now,
    )
    row.before_snapshot, row.after_snapshot = before, after
    if extra_payload:
        row.action_payload = {**row.action_payload, **extra_payload}
    db.add(row)
    _send_inbox(db, ctx, owner_uids, notif_eids, ev.id, summary_zh, summary_en, is_auto)
    db.flush()


def _exec_wake(
    db: Session,
    ctx: _Ctx,
    act_by: _Actor,
    row: cm.CollabDispatchSuggestion,
    proj: cm.CollabGoal,
) -> None:
    oid = ctx.oid
    if row.work_id is None:
        raise commit_gate.PatchConflict(tr("关联工作项已删除，该建议已失效"))
    work = commit_gate._lock_opt(db, cm.CollabWork, oid, row.work_id)
    if work is None or work.goal_id != proj.id or work.status != cm.WorkStatus.OPEN:
        raise commit_gate.PatchConflict(tr("工作项当前状态非待开始，无法执行唤醒"))
    CR, CW = cm.CollabRelation, cm.CollabWork
    rels = list(
        db.exec(
            select(CR).where(
                CR.org_id == oid,
                CR.relation_kind == cm.RelationKind.WORK_DEPENDENCY,
                CR.target_work_id == work.id,
            )
        ).all()
    )
    ups = sorted({r.source_work_id for r in rels if r.source_work_id is not None})
    sts: dict[UUID, cm.WorkStatus] = (
        {
            wid: cm.WorkStatus(st)
            for wid, st in db.exec(
                select(CW.id, CW.status).where(CW.org_id == oid, col(CW.id).in_(ups))
            ).all()
        }
        if ups
        else {}
    )
    if not _predecessors_satisfied(work.id, rels, sts):
        raise commit_gate.PatchConflict(tr("上游依赖条件尚未全部满足，不能提前唤醒"))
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
    summary_zh, summary_en = bilingual(
        "工作项「{title}」已推进为进行中", title=work.title
    )
    _finalize_applied(
        db,
        ctx,
        act_by,
        row,
        [proj.id],
        _people_refs(
            [(proj.owner_user_id, "project_owner")],
            [(e, "assignee") for e in w_eids],
            ctx.u_map,
        ),
        [proj.owner_user_id],
        w_eids,
        {"project_id": str(proj.id), "work_id": str(work.id), "status": "open"},
        {"project_id": str(proj.id), "work_id": str(work.id), "status": "in_progress"},
        summary_zh,
        summary_en,
    )


def _exec_staffing(
    principal: Principal,
    db: Session,
    ctx: _Ctx,
    uid: UUID,
    row: cm.CollabDispatchSuggestion,
    proj: cm.CollabGoal,
) -> None:
    oid, pay = ctx.oid, row.action_payload
    wid, cand_eid = (
        parse_id(pay.get("work_id")) or row.work_id,
        parse_id(pay.get("candidate_employee_id")),
    )
    if wid is None or cand_eid is None:
        raise commit_gate.PatchConflict(tr("调度建议参数不完整，无法采纳"))
    work = commit_gate._lock_opt(db, cm.CollabWork, oid, wid)
    if work is None or work.goal_id != proj.id:
        raise commit_gate.PatchConflict(tr("关联工作项不存在或已失效"))
    if work.status in _TERM_WORK:
        raise commit_gate.PatchConflict(tr("已完工或已取消的工作项不可执行调度调整"))
    from_eid, from_cid, src_pid = (
        parse_id(pay.get("from_employee_id")),
        parse_id(pay.get("from_commitment_id")),
        parse_id(pay.get("source_project_id")),
    )
    raw_alloc, exp_from_alloc = (
        pay.get("allocation_percent"),
        pay.get("expected_from_alloc"),
    )
    sd, ed = _parse_iso(pay.get("start_date")), _parse_iso(pay.get("end_date"))
    if (
        not _is_int(raw_alloc)
        or not isinstance(raw_alloc, int)
        or not 1 <= raw_alloc <= 100
        or sd is None
        or ed is None
        or sd > ed
    ):
        raise commit_gate.PatchConflict(tr("调度建议参数不完整，无法采纳"))
    if not (
        _match_opt_date(pay, "expected_work_start", work.window_start)
        and _match_opt_date(pay, "expected_work_end", work.window_end)
    ):
        raise commit_gate.PatchConflict(tr("关联工作项时间窗已变更，请刷新建议后再试"))
    alloc = raw_alloc

    graph = graph_store.load_world_graph(db, oid, include_pending_holds=True)
    by_pw = {
        (r.person_id, r.week_start): r for r in sc.project_workload(graph).person_weeks
    }
    if (
        cand_eid not in ctx.emp_users
        or (ce := ctx.emps.get(cand_eid)) is None
        or ce.employment_status != om.EmploymentStatus.ACTIVE
        or _cand_free(by_pw, cand_eid, sd, ed) < alloc
    ):
        raise commit_gate.PatchConflict(
            tr("候选成员当前可用配额已不足，请刷新建议后再试")
        )

    ops: list[sc.PatchOp] = []
    before_alloc: int | None = None
    if from_cid is not None or from_eid is not None:
        fc = (
            commit_gate._lock_opt(db, cm.CollabCommitment, oid, from_cid)
            if from_cid
            else None
        )
        if (
            fc is None
            or fc.status != cm.CommitmentStatus.ACTIVE
            or fc.goal_id != proj.id
            or fc.work_id != work.id
            or fc.employee_id != from_eid
            or fc.allocation_percent < alloc
            or fc.start_date != sd
            or fc.end_date != ed
            or (
                exp_from_alloc is not None
                and (
                    not _is_int(exp_from_alloc)
                    or fc.allocation_percent != exp_from_alloc
                )
            )
            or not (
                _match_opt_date(pay, "expected_from_start", fc.start_date)
                and _match_opt_date(pay, "expected_from_end", fc.end_date)
            )
        ):
            raise commit_gate.PatchConflict(tr("源协作承诺已变更，请刷新建议后再试"))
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
    safe_note = f"调度建议分流：工作项「{work.title}」（{alloc}%）"
    pr = commit_gate.propose_patch(
        principal,
        db,
        proj.id,
        sc.GraphPatch(tuple(ops), note=safe_note),
        allow_elastic=False,
        via="web",
        now=ctx.now,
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
    bs_c, as_c = _commit_snaps(from_eid, before_alloc, cand_eid, alloc, sd, ed)
    patch_st: Literal["pending", "active"] = (
        "pending" if pr.status == cm.PatchStatus.PENDING else "active"
    )
    summary_zh, summary_en = bilingual(
        "已提交「{title}」跨项目人员调度方案（{alloc}%）",
        title=work.title,
        alloc=alloc,
    )
    _finalize_applied(
        db,
        ctx,
        _user_actor(ctx.u_map, uid),
        row,
        apids,
        _people_refs(owner_refs, emp_roles, ctx.u_map),
        owner_uids,
        notif_eids,
        {"project_id": str(proj.id), "work_id": str(work.id), "commitments": bs_c},
        {
            "project_id": str(proj.id),
            "work_id": str(work.id),
            "status": patch_st,
            "commitments": as_c,
        },
        summary_zh,
        summary_en,
        {"patch_id": str(pr.id), "patch_status": pr.status.value},
    )


def _auto_exec_project(db: Session, ctx: _Ctx, proj: cm.CollabGoal) -> list[UUID]:
    if not proj.auto_execute_enabled or proj.status in _TERM_GOAL:
        return []
    DS = cm.CollabDispatchSuggestion
    rows = list(
        db.exec(
            select(DS)
            .where(
                DS.org_id == ctx.oid,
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
            _exec_wake(db, ctx, _AGENT_ACTOR, r, proj)
            done_ids.append(r.id)
        except commit_gate.PatchConflict:
            continue
    return done_ids


def _blocked_work_ids(
    works: Sequence[cm.CollabWork],
    rels: Sequence[cm.CollabRelation],
    today: date,
) -> set[UUID]:
    w_status = {w.id: w.status for w in works}
    return {
        w.id
        for w in works
        if (w.status not in _TERM_WORK and w.window_end < today)
        or (
            w.status == cm.WorkStatus.OPEN
            and bool(_work_dep_edges(w.id, rels))
            and not _predecessors_satisfied(w.id, rels, w_status)
        )
    }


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
    by_pw: Mapping[tuple[str, date], sc.PersonWeekLoad] | None,
    today: date,
) -> tuple[ProjectLoadSummaryOut, ...]:
    out: list[ProjectLoadSummaryOut] = []
    for p in projects:
        puid, pname, _ = queries._vis_u(principal, vis, p.owner_user_id, u_map, gp)
        works = works_by_g.get(p.id, ())
        blk_wids = _blocked_work_ids(works, rels_by_g.get(p.id, ()), today)
        red, e_cmts = False, defaultdict(list)
        for c in cmts_by_g.get(p.id, ()):
            if not queries._can(principal, vis, emps.get(c.employee_id), gp):
                red = True
                continue
            e_cmts[c.employee_id].append(c)
        dots: list[ProjectMemberLoadDotOut] = []
        fn = bn = 0
        for eid in sorted(e_cmts, key=str):
            cs = e_cmts[eid]
            is_blk = any(
                c.tracking_state == cm.CommitmentTrackingState.OVERDUE
                or c.work_id in blk_wids
                for c in cs
            )
            is_full, pk = False, 0
            if by_pw is None:
                wl: dict[date, int] = defaultdict(int)
                for c in cs:
                    for ws in sc.iter_weeks(c.start_date, c.end_date):
                        wl[ws] += c.allocation_percent
                pk = max(wl.values(), default=0)
                is_full = pk >= sc.DEFAULT_WORK_ALLOCATION_PERCENT
            for c in cs if by_pw is not None else ():
                for ws in sc.iter_weeks(c.start_date, c.end_date):
                    pwl = by_pw.get((str(eid), ws))  # type: ignore[union-attr]
                    if pwl is None or pwl.is_insufficient_data:
                        is_blk = True
                        pk = max(pk, c.allocation_percent)
                    else:
                        pk = max(pk, pwl.total_load_percent)
                        if (
                            pwl.is_overloaded
                            or pwl.total_load_percent >= pwl.regular_cap_percent
                            or pwl.free_regular_percent <= 0
                        ):
                            is_full = True
            st: Literal["full", "blocked", "free"] = (
                "blocked" if is_blk else "full" if is_full else "free"
            )
            bn, fn = bn + (st == "blocked"), fn + (st == "full")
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


def _localized_suggestion_copy(
    row: cm.CollabDispatchSuggestion,
) -> tuple[str, str, str]:
    if current_locale.get() == "en" and isinstance(row.action_payload, Mapping):
        raw = row.action_payload.get("i18n")
        if isinstance(raw, Mapping):
            s_en = raw.get("action_summary_en")
            r_en = raw.get("reason_en")
            b_en = raw.get("expected_benefit_en")
            return (
                s_en if isinstance(s_en, str) and s_en else row.action_summary,
                r_en if isinstance(r_en, str) and r_en else row.reason,
                b_en if isinstance(b_en, str) else row.expected_benefit,
            )
    return row.action_summary, row.reason, row.expected_benefit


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
    safe_fp = (
        f"{row.suggestion_kind.value}:{hashlib.sha256(row.fingerprint.encode()).hexdigest()[:16]}"
        if red
        else row.fingerprint
    )
    summary, reason, benefit = (
        (
            tr("跨部门协作调度建议（已脱敏）"),
            tr("涉及跨部门成员，受当前可见范围限制暂不展示明细"),
            "",
        )
        if red
        else _localized_suggestion_copy(row)
    )
    return DispatchSuggestionOut(
        id=row.id,
        project_id=row.project_id,
        project_title=pt.get(row.project_id, ""),
        work_id=row.work_id,
        suggestion_kind=row.suggestion_kind,
        fingerprint=safe_fp,
        status=row.status,
        is_critical=row.is_critical,
        auto_executable=row.suggestion_kind in AUTO_EXECUTE_WHITELIST,
        action_summary=summary,
        reason=reason,
        expected_benefit=benefit,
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
    if not pids:
        return defaultdict(list), defaultdict(list), defaultdict(list)

    def _q[T: (cm.CollabWork, cm.CollabRelation, cm.CollabCommitment)](
        m: type[T], active_only: bool = False
    ) -> dict[UUID, list[T]]:
        out: dict[UUID, list[T]] = defaultdict(list)
        q = select(m).where(m.org_id == oid, col(m.goal_id).in_(pids))
        if active_only:
            q = q.where(cm.CollabCommitment.status == cm.CommitmentStatus.ACTIVE)
        for item in db.exec(q.order_by(col(m.id))).all():
            out[item.goal_id].append(item)
        return out

    return _q(cm.CollabWork), _q(cm.CollabRelation), _q(cm.CollabCommitment, True)


def get_dispatch_overview(
    principal: Principal,
    session: Session,
    *,
    plan_goal_id: UUID | None = None,
    project_id: UUID | None = None,
    is_authorized_global_planner: bool = False,
    org_id: UUID | None = None,
) -> DispatchOverviewOut:
    """Refresh canonical suggestions under project locks, auto-execute whitelisted items, and return redacted overview."""
    vis = queries._setup(principal, session, org_id)
    oid, gp, now = principal.org_id, is_authorized_global_planner, utc_now()
    CG = cm.CollabGoal
    pq = select(CG.id).where(CG.org_id == oid, col(CG.status).not_in(_TERM_GOAL))
    if plan_goal_id is not None:
        pq = pq.where(CG.plan_goal_id == plan_goal_id)
    if project_id is not None:
        pq = pq.where(CG.id == project_id)
    cand_pids = list(session.exec(pq.order_by(col(CG.id))).all())
    if not cand_pids:
        return DispatchOverviewOut()
    # Lock goals in deterministic ID order before reading auto_execute_enabled or syncing suggestions.
    locked = list(
        session.exec(
            select(CG)
            .where(CG.org_id == oid, col(CG.id).in_(cand_pids))
            .order_by(col(CG.id))
            .with_for_update()
        ).all()
    )
    projs = sorted(
        [p for p in locked if p.status not in _TERM_GOAL],
        key=lambda p: (p.created_at, p.id),
        reverse=True,
    )
    if not projs:
        return DispatchOverviewOut()
    ctx = _load_ctx(session, oid, now)
    wbg, rbg, cbg = _load_data(session, oid, projs)
    cands, graph, by_pw = _build_candidates(session, ctx, projs, wbg, rbg, cbg)
    pids = [p.id for p in projs]
    _sync_suggestions(session, ctx, pids, cands, graph, by_pw)
    for proj in sorted(projs, key=lambda p: p.id):
        if proj.auto_execute_enabled:
            _auto_exec_project(session, ctx, proj)
    DS = cm.CollabDispatchSuggestion
    rows = list(
        session.exec(
            select(DS)
            .where(DS.org_id == oid, col(DS.project_id).in_(pids))
            .order_by(col(DS.is_critical).desc(), col(DS.created_at).desc(), col(DS.id))
        ).all()
    )
    loads = _proj_loads(
        principal, vis, gp, projs, wbg, rbg, cbg, ctx.emps, ctx.u_map, by_pw, now.date()
    )
    all_pids = {p.id for p in projs} | {
        u for r in rows for raw in r.affected_project_ids if (u := parse_id(raw))
    }
    pt = planning._proj_titles(session, oid, all_pids)
    vw = frozenset(w.id for ws in wbg.values() for w in ws)
    av = planning._build_audit_vis(
        principal, vis, ctx.emps, ctx.u_map, gp, tr("跨部门协作成员（已脱敏）")
    )
    return DispatchOverviewOut(
        project_loads=loads,
        suggestions=tuple(
            _sug_out(r, principal, vis, ctx.u_map, gp, pt, av, vw) for r in rows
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
    proj_id = db.exec(
        select(DS.project_id).where(DS.org_id == oid, DS.id == suggestion_id)
    ).one_or_none()
    if proj_id is None:
        raise commit_gate.CollabNotFound(tr("未找到该调度建议"))
    # Unified lock order: CollabGoal -> CollabDispatchSuggestion.
    proj = commit_gate._lock_opt(db, cm.CollabGoal, oid, proj_id)
    if proj is None:
        raise commit_gate.CollabNotFound(tr("未找到该协作项目"))
    row = db.exec(
        select(DS).where(DS.org_id == oid, DS.id == suggestion_id).with_for_update()
    ).one_or_none()
    if row is None:
        raise commit_gate.CollabNotFound(tr("未找到该调度建议"))
    emps, u_map = queries._people(db, oid)
    if not _can_manage(principal, proj, u_map):
        raise cp.CollabForbidden(tr("无权操作该项目的调度建议"))
    if proj.status in _TERM_GOAL:
        raise commit_gate.PatchConflict(tr("已结束或已取消的项目不可执行调度操作"))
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
    ctx = _Ctx(
        principal.org_id,
        emps,
        u_map,
        _active_emp_users(session, principal.org_id),
        utc_now(),
    )
    if row.suggestion_kind == cm.DispatchSuggestionKind.WAKE_DOWNSTREAM:
        _exec_wake(session, ctx, _user_actor(u_map, uid), row, proj)
    else:
        _exec_staffing(principal, session, ctx, uid, row, proj)
    return _one_out(session, row, principal, vis, emps, u_map)


def _flip_pending(
    principal: Principal,
    session: Session,
    suggestion_id: UUID,
    from_st: cm.DispatchSuggestionStatus,
    to_st: cm.DispatchSuggestionStatus,
    err_msg: str,
) -> DispatchSuggestionOut:
    uid, vis, row, _, emps, u_map = _load_for_action(principal, session, suggestion_id)
    if row.status in (
        cm.DispatchSuggestionStatus.ADOPTED,
        cm.DispatchSuggestionStatus.AUTO_EXECUTED,
    ):
        raise commit_gate.PatchConflict(tr(err_msg))
    if row.status == from_st:
        row.status = to_st
        row.resolved_by_user_id, row.resolved_at = (
            (uid, utc_now())
            if to_st == cm.DispatchSuggestionStatus.IGNORED
            else (None, None)
        )
        session.add(row)
        session.flush()
    return _one_out(session, row, principal, vis, emps, u_map)


def ignore_suggestion(
    principal: Principal, session: Session, suggestion_id: UUID
) -> DispatchSuggestionOut:
    """Ignore a pending dispatch suggestion and suppress duplicate regeneration."""
    return _flip_pending(
        principal,
        session,
        suggestion_id,
        cm.DispatchSuggestionStatus.PENDING,
        cm.DispatchSuggestionStatus.IGNORED,
        "已生效的调度建议不可忽略",
    )


def restore_suggestion(
    principal: Principal, session: Session, suggestion_id: UUID
) -> DispatchSuggestionOut:
    """Restore an ignored dispatch suggestion back to pending."""
    return _flip_pending(
        principal,
        session,
        suggestion_id,
        cm.DispatchSuggestionStatus.IGNORED,
        cm.DispatchSuggestionStatus.PENDING,
        "已生效的调度建议无需恢复",
    )


def _eval_auto_exec(db: Session, ctx: _Ctx, proj: cm.CollabGoal) -> list[UUID]:
    wbg, rbg, cbg = _load_data(db, ctx.oid, [proj])
    cands, graph, by_pw = _build_candidates(db, ctx, [proj], wbg, rbg, cbg)
    _sync_suggestions(db, ctx, [proj.id], cands, graph, by_pw)
    return _auto_exec_project(db, ctx, proj)


def complete_work(
    principal: Principal, session: Session, work_id: UUID
) -> queries.GoalWorkOut:
    """Mark an OPEN/IN_PROGRESS CollabWork DONE and auto-execute whitelisted downstream wakeups if enabled."""
    queries._setup(principal, session, None)
    uid, oid = _require_user(principal), principal.org_id
    CW = cm.CollabWork
    goal_id = session.exec(
        select(CW.goal_id).where(CW.org_id == oid, CW.id == work_id)
    ).one_or_none()
    if goal_id is None:
        raise commit_gate.CollabNotFound(tr("未找到该协作工作项"))
    # Unified lock order: CollabGoal -> CollabWork.
    proj = commit_gate._lock_opt(session, cm.CollabGoal, oid, goal_id)
    if proj is None:
        raise commit_gate.CollabNotFound(tr("未找到该协作项目"))
    work = commit_gate._lock_opt(session, CW, oid, work_id)
    if work is None or work.goal_id != proj.id:
        raise commit_gate.CollabNotFound(tr("未找到该协作工作项"))
    emps, u_map = queries._people(session, oid)
    if not _can_manage(principal, proj, u_map):
        raise cp.CollabForbidden(tr("无权标记该工作项完工"))
    if proj.status in _TERM_GOAL or work.status not in (
        cm.WorkStatus.OPEN,
        cm.WorkStatus.IN_PROGRESS,
    ):
        raise commit_gate.PatchConflict(
            tr("已结束的项目或已完工/已取消的工作项不可标记完工")
        )
    prev_status = work.status.value
    work.status = cm.WorkStatus.DONE
    session.add(work)
    session.flush()
    record_audit(
        session,
        org_id=oid,
        actor_type=principal.actor_type,
        actor_id=str(uid),
        action="collab.work_completed",
        target_type="collab_work",
        target_id=str(work.id),
        details={
            "goal_id": str(proj.id),
            "work_id": str(work.id),
            "previous_status": prev_status,
            "status": cm.WorkStatus.DONE.value,
        },
        flush=True,
    )
    if proj.auto_execute_enabled:
        ctx = _Ctx(oid, emps, u_map, _active_emp_users(session, oid), utc_now())
        _eval_auto_exec(session, ctx, proj)
    return queries.GoalWorkOut.model_validate(work)


def toggle_project_auto_execute(
    principal: Principal,
    session: Session,
    project_id: UUID,
    body: AutoExecuteToggleInput,
) -> AutoExecuteToggleOut:
    """Toggle per-project auto_execute_enabled; when enabled, auto-execute whitelisted wakeups."""
    queries._setup(principal, session, None)
    uid, oid, now = _require_user(principal), principal.org_id, utc_now()
    proj = commit_gate._lock_opt(session, cm.CollabGoal, oid, project_id)
    if proj is None:
        raise commit_gate.CollabNotFound(tr("未找到该协作项目"))
    if not (principal.is_org_admin or proj.owner_user_id == uid):
        raise cp.CollabForbidden(tr("仅项目负责人或企业管理员可切换自动执行开关"))
    if proj.status in _TERM_GOAL:
        raise commit_gate.PatchConflict(tr("已结束或已取消的项目不可执行调度操作"))
    ctx = _load_ctx(session, oid, now)
    old_val, new_val = proj.auto_execute_enabled, bool(body.enabled)
    proj.auto_execute_enabled = new_val
    session.add(proj)
    session.flush()
    _record_audit_ev(
        session,
        ctx,
        _user_actor(ctx.u_map, uid),
        is_toggle=True,
        target_id=proj.id,
        trigger="auto_execute_toggle",
        proj_ids=[proj.id],
        people=_people_refs([(proj.owner_user_id, "project_owner")], (), ctx.u_map),
        before={"project_id": str(proj.id), "auto_execute_enabled": old_val},
        after={"project_id": str(proj.id), "auto_execute_enabled": new_val},
    )
    done_ids = _eval_auto_exec(session, ctx, proj) if new_val else []
    return AutoExecuteToggleOut(
        project_id=proj.id,
        auto_execute_enabled=proj.auto_execute_enabled,
        auto_executed_count=len(done_ids),
        auto_executed_suggestion_ids=tuple(done_ids),
    )
