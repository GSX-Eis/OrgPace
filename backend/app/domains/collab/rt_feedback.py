"""Event-driven RT Feedback impact evaluation and redacted alerting service."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import replace
from datetime import date, timedelta
from typing import Any, Literal, cast
from uuid import UUID

from sqlalchemy import text
from sqlmodel import Session, col, or_, select

from app.authz.principal import Principal
from app.domains import scheduling_core as sc
from app.domains.capacity.models import CapacitySetting
from app.domains.collab import graph_store
from app.domains.collab.models import CollabCommitment, CollabGoal, GoalStatus
from app.domains.collab.tracking import _load_task_owner_employees
from app.domains.inbox.models import InboxItem, InboxKind
from app.domains.inbox.service import add_item, register_collab_rt_projector
from app.domains.org.models import Employee, EmploymentStatus, OrgMembership
from app.domains.org.service import managed_scope
from app.domains.review.routing import reviewers_for
from app.domains.work.models import Task
from app.i18n import bilingual
from app.models import User

RT_FEEDBACK_TARGET_TYPE = "collab_rt_feedback"
_SRCS = frozenset({"confirmed", "manager_override", "agent_auto", "unconfirmed"})
_Src = Literal["confirmed", "manager_override", "agent_auto", "unconfirmed"]
_T_D = "协作目标「{goal}」受人员可用性或排期变化影响，预计顺延 {days} 天，请前往网页助手重排。"
_T_R = "协作目标「{goal}」受协作资源变化影响，当前排期存在超载或冲突风险，请前往网页助手重排。"
_T_OVR_D = (
    "协作目标「{goal}」存在关联任务逾期，预计顺延 {days} 天，请前往网页助手重排。"
)
_T_R_BY_K = {
    "person_offboard": "协作目标「{goal}」受协作成员停用影响，相关排期需要重新安排，请前往网页助手重排。",
    "tracking_overdue": "协作目标「{goal}」存在关联任务逾期，当前存在排期风险，请前往网页助手重排。",
    "tracking_handed_over": "协作目标「{goal}」存在关联任务转交且当前存在排期或负荷风险，请前往网页助手重排。",
}


def _uid(raw: object) -> UUID | None:
    try:
        return raw if isinstance(raw, UUID) else UUID(str(raw))
    except ValueError, TypeError:
        return None


def _dt(raw: object) -> date | None:
    try:
        return date.fromisoformat(str(raw))
    except ValueError:
        return None


def _oi(m: Mapping[str, Any], k: str) -> int | None:
    v = m.get(k)
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _wp(g: sc.WorldGraph, p: sc.PersonNode) -> sc.WorldGraph:
    ppl = tuple(p if x.person_id == p.person_id else x for x in g.people)
    return replace(g, people=ppl)


def _restore_weeks(
    g: sc.WorldGraph, p: sc.PersonNode, bws: Mapping[str, Any], rc: int
) -> sc.WorldGraph:
    by_ws = {wa.week_start: wa for wa in p.weekly_availability}
    for ws_iso, snap in bws.items():
        if not isinstance(snap, Mapping) or (ws := _dt(ws_iso)) is None:
            continue
        ex, c0 = by_ws.get(ws), _oi(snap, "capacity_percent")
        cap = c0 if c0 is not None else (ex.capacity_percent if ex else 100)
        oth, fc = _oi(snap, "other_percent"), _oi(snap, "forecast_other_percent")
        sr = str(snap.get("source") or "unconfirmed")
        src = cast(_Src, sr if sr in _SRCS else "unconfirmed")
        kw: dict[str, Any] = {"other_percent": oth, "forecast_other_percent": fc}
        by_ws[ws] = (
            replace(ex, capacity_percent=cap, source=src, **kw)
            if ex is not None
            else sc.WeeklyAvailability(ws, cap, rc, 100, oth, fc, src)
        )
    wa = tuple(by_ws[w] for w in sorted(by_ws))
    return _wp(g, replace(p, weekly_availability=wa))


def _before_after(
    cur: sc.WorldGraph, kind: str, eid: UUID | None, pm: Mapping[str, Any], rc: int
) -> tuple[sc.WorldGraph, sc.WorldGraph] | None:
    p = cur.person(str(eid)) if eid is not None else None
    op: sc.PatchOp | None = None
    if kind in {"leave", "load_change"}:
        if p is None or not p.active:
            return None
        if isinstance(bw := pm.get("before_weeks"), Mapping) and bw:
            aw = pm.get("after_weeks")
            ok_aw = isinstance(aw, Mapping) and bool(aw)
            af = _restore_weeks(cur, p, aw, rc) if ok_aw else cur  # type: ignore[arg-type]
            return _restore_weeks(cur, p, bw, rc), af
        if (ws := _dt(pm.get("week_start"))) is None:
            return None
        cut, oth = _oi(pm, "capacity_deduction_percent"), _oi(pm, "other_percent")
        if kind == "leave" and cut is not None:
            op = sc.InjectRTFeedback("leave", str(eid), None, ws, cut)
        elif kind == "load_change" and oth is not None:
            op = sc.InjectRTFeedback("load_change", str(eid), None, ws, None, oth)
    elif kind == "person_offboard" and p is not None:
        if not p.active:
            return _wp(cur, replace(p, active=True)), cur
        if not pm.get("require_inactive"):
            op = sc.InjectRTFeedback("person_offboard", str(eid))
    elif kind in {"tracking_overdue", "tracking_handed_over", "work_delay"}:
        cid, wid = _uid(pm.get("commitment_id")), _uid(pm.get("work_id"))
        c = cur.commitment(str(cid)) if cid is not None else None
        wid = wid or (_uid(c.work_id) if c is not None else None)
        if (cid is not None and c is None) or wid is None or cur.work(str(wid)) is None:
            return None
        days = _oi(pm, "delay_days")
        ops: list[sc.PatchOp] = []
        if kind == "tracking_handed_over" and c is not None:
            if (neid := _uid(pm.get("new_employee_id"))) and cur.person(str(neid)):
                ops.append(sc.UpsertCommitment(replace(c, person_id=str(neid))))
        if days is not None and days > 0:
            d_op = sc.InjectRTFeedback("work_delay", None, str(wid), delay_days=days)
            ops.append(d_op)
        if ops:
            return cur, sc.apply_patch(cur, sc.GraphPatch(tuple(ops)))
        if kind == "tracking_handed_over" and p is not None and not p.active:
            return _wp(cur, replace(p, active=True)), cur
    return (cur, sc.apply_patch(cur, sc.GraphPatch((op,)))) if op else None


def _goal_hits(
    diff: sc.ImpactDiff,
    gids: str,
    wids: set[str],
    gc: list[sc.CommitmentEdge],
    w_s: dict[str, int],
    eid: UUID | None,
) -> tuple[int, set[UUID]] | None:
    if not wids:
        return None
    gpw = {
        (c.person_id, ws)
        for c in gc
        for dt in (timedelta(0), timedelta(days=w_s.get(c.work_id, 0)))
        for ws in sc.iter_weeks(c.start_date + dt, c.end_date + dt)
    }
    hits = {p for p, ws in diff.new_overloaded_weeks if (p, ws) in gpw}
    rc, bc = diff.new_resource_conflict_chains, diff.new_logic_blocking_chains
    hits |= {r.person_id for r in rc if r.overloaded and (wids & set(r.work_ids))}
    hits |= {p for p, w in diff.inactive_assigned_works if w in wids}
    wi = diff.work_impacts
    dw = {w.work_id for w in wi if w.goal_id == gids and w.cascade_delay_days > 0}
    gd = next((g.delay_days for g in diff.goal_impacts if g.goal_id == gids), 0)
    if not (gd > 0 or dw or hits or any(wids & set(c) for c in bc)):
        return None
    es = str(eid) if eid is not None else ""
    hits.update(c.person_id for c in gc if c.work_id in dw or c.person_id == es)
    return gd, {u for pid in hits if (u := _uid(pid)) is not None}


def authorize_rt_feedback_item(
    session: Session, item: InboxItem, principal: Principal
) -> CollabGoal | None:
    """Authorize RT Feedback InboxItem against live org setting, goal, and scopes."""
    oid, gid = principal.org_id, item.target_id
    pu, pe = principal.user_id, principal.employee_id
    if item.org_id != oid or item.kind != InboxKind.CAPACITY or gid is None:
        return None
    ok_u = pu is not None and item.recipient_user_id == pu
    ok_e = pe is not None and item.recipient_employee_id == pe
    if item.target_type != RT_FEEDBACK_TARGET_TYPE or not (ok_u or ok_e):
        return None
    CS, CG, CC, E = CapacitySetting, CollabGoal, CollabCommitment, Employee
    st = session.exec(select(CS).where(CS.org_id == oid)).one_or_none()
    goal = session.exec(select(CG).where(CG.org_id == oid, CG.id == gid)).one_or_none()
    if st is None or not st.enabled or goal is None:
        return None
    if principal.is_org_admin or pu == goal.owner_user_id:
        return goal
    if not principal.managed_department_ids:
        return None
    q_c = select(CC.employee_id, CC.linked_task_id).where(CC.org_id == oid)
    c_rows = session.exec(q_c.where(CC.goal_id == gid)).all()
    eids = {ce for ce, _ in c_rows}
    if tids := sorted({tid for _, tid in c_rows if tid is not None}):
        tq = select(Task).where(Task.org_id == oid, col(Task.id).in_(tids))
        ts = {t.id: t for t in session.exec(tq).all()}
        eids.update(_load_task_owner_employees(session, oid, ts).values())
    if not eids:
        return None
    dq = select(E.department_id).where(E.org_id == oid, col(E.id).in_(eids))
    depts = {d for d in session.exec(dq).all() if d is not None}
    sc_d = managed_scope(session, oid, principal.managed_department_ids)
    return goal if (depts & sc_d) else None


register_collab_rt_projector(
    lambda pr, s, it: authorize_rt_feedback_item(s, it, pr) is not None
)


def evaluate_rt_feedback_for_org(
    session: Session,
    org_id: UUID,
    *,
    trigger_kind: str,
    employee_id: UUID | None = None,
    payload: Mapping[str, Any] | None = None,
) -> int:
    """Evaluate RT Feedback impact and dispatch anonymized alerts."""
    CS, CG, E, OM, II = CapacitySetting, CollabGoal, Employee, OrgMembership, InboxItem
    st = session.exec(select(CS).where(CS.org_id == org_id)).one_or_none()
    if st is None or not st.enabled:
        return 0
    lk = "SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"
    session.execute(text(lk), {"k": f"rt_fb:{org_id}"})
    cur = graph_store.load_world_graph(session, org_id, include_pending_holds=False)
    pmap = dict(payload) if payload is not None else {}
    rc = st.default_allocation_cap_percent
    if not cur.goals or not cur.all_commitments():
        return 0
    if (pair := _before_after(cur, trigger_kind, employee_id, pmap, rc)) is None:
        return 0
    diff = sc.diff_impact(pair[0], pair[1], sc.ProjectionScope(allow_elastic=False))
    done_s = (GoalStatus.COMPLETED, GoalStatus.CANCELLED)
    gq = select(CG).where(CG.org_id == org_id, col(CG.status).not_in(done_s))
    if not (goals := {g.id: g for g in session.exec(gq).all()}):
        return 0
    act, kc, tp = EmploymentStatus.ACTIVE, InboxKind.CAPACITY, RT_FEEDBACK_TARGET_TYPE
    uq = select(User.id).join(OM, col(OM.user_id) == User.id).outerjoin(E)
    ok_e = or_(col(OM.employee_id).is_(None), E.employment_status == act)
    users = set(session.exec(uq.where(OM.org_id == org_id, User.is_active, ok_e)).all())
    qu = select(II.recipient_user_id, II.target_id, II.message).where(
        II.org_id == org_id, II.kind == kc, II.target_type == tp
    )
    qu = qu.where(col(II.read_at).is_(None), col(II.done_at).is_(None))
    unr = {(u, g, m.rpartition("rt_event=")[2]) for u, g, m in session.exec(qu).all()}
    comms, created = pair[1].all_commitments(), 0
    w_s = {w.work_id: d for w in diff.work_impacts if (d := w.cascade_delay_days) > 0}
    for gid in sorted(goals, key=str):
        goal, gids = goals[gid], str(gid)
        wids = {w.work_id for w in pair[1].works if w.goal_id == gids}
        gc = [c for c in comms if c.work_id in wids]
        if (res := _goal_hits(diff, gids, wids, gc, w_s, employee_id)) is None:
            continue
        dd, imp_eids = res
        m_ids = {mu for eid in imp_eids for mu in reviewers_for(session, org_id, eid)}
        pay = [str(org_id), trigger_kind, str(employee_id or ""), gids, pmap]
        raw = json.dumps(pay, sort_keys=True, default=str).encode()
        tok = hashlib.sha256(raw).hexdigest()[:16]
        link = f"/assistant?collab_goal={gid}&rt_event={tok}"
        dt_t = _T_OVR_D if trigger_kind == "tracking_overdue" else _T_D
        tmpl = dt_t if dd > 0 else _T_R_BY_K.get(trigger_kind, _T_R)
        zh, en = bilingual(tmpl, goal=goal.title, days=dd)
        m, men = f"{zh}\n{link}", f"{en}\n{link}"
        for uid in sorted(({goal.owner_user_id} | m_ids) & users, key=str):
            if (uid, gid, tok) not in unr:
                it = II(org_id=org_id, recipient_user_id=uid, kind=kc, message=m)
                it.target_type, it.target_id, it.message_en = tp, gid, men
                add_item(session, it)
                unr.add((uid, gid, tok))
                created += 1
    if created:
        session.flush()
    return created
