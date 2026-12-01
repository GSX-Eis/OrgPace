"""Event-driven RT Feedback impact evaluation and redacted alerting service."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import replace
from datetime import date, timedelta
from typing import Any, Literal, cast
from uuid import UUID

from sqlmodel import Session, col, select

from app.authz.deps import get_org_principal
from app.domains import scheduling_core as sc
from app.domains.capacity.models import CapacitySetting
from app.domains.collab import graph_store
from app.domains.collab.models import CollabGoal, GoalStatus
from app.domains.collab.policy import VisibilityMode, VisibilityPolicy
from app.domains.inbox.models import InboxItem, InboxKind
from app.domains.inbox.service import add_item
from app.domains.org.models import Employee, EmploymentStatus, OrgMembership
from app.domains.review.routing import reviewers_for
from app.i18n import bilingual
from app.models import User

RT_FEEDBACK_TARGET_TYPE = "collab_rt_feedback"
_SRCS = frozenset({"confirmed", "manager_override", "agent_auto", "unconfirmed"})
_Src = Literal["confirmed", "manager_override", "agent_auto", "unconfirmed"]
_T_ANON_D = "协作目标「{goal}」受人员可用性或排期变化影响，预计顺延 {days} 天，请前往网页助手重排。"
_T_ANON_R = "协作目标「{goal}」受协作资源变化影响，当前排期存在超载或冲突风险，请前往网页助手重排。"
_T_OFF = "协作目标「{goal}」因 {names} 离职，相关工作需要重新安排，请前往网页助手重排。"
_T_OVR = "协作目标「{goal}」因 {names} 关联任务已逾期，预计顺延 {days} 天，请前往网页助手重排。"
_T_HND = "协作目标「{goal}」因 {names} 关联任务已转交，相关排期可能需要调整，请前往网页助手重排。"
_T_VIS_D = "协作目标「{goal}」因 {names} 可用性或负荷变化，预计顺延 {days} 天，请前往网页助手重排。"
_T_VIS_R = "协作目标「{goal}」因 {names} 可用性或负荷变化出现超载或冲突风险，请前往网页助手重排。"
_BY_K = {
    "person_offboard": _T_OFF,
    "tracking_overdue": _T_OVR,
    "tracking_handed_over": _T_HND,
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
        ex = by_ws.get(ws)
        c0 = _oi(snap, "capacity_percent")
        cap = c0 if c0 is not None else (ex.capacity_percent if ex else 100)
        oth = _oi(snap, "other_percent")
        fc = _oi(snap, "forecast_other_percent")
        sr = str(snap.get("source") or "unconfirmed")
        src = cast(_Src, sr if sr in _SRCS else "unconfirmed")
        if ex is None:
            by_ws[ws] = sc.WeeklyAvailability(ws, cap, rc, 100, oth, fc, src)
        else:
            kw: dict[str, Any] = {"other_percent": oth, "forecast_other_percent": fc}
            by_ws[ws] = replace(ex, capacity_percent=cap, source=src, **kw)
    wa = tuple(by_ws[w] for w in sorted(by_ws))
    return _wp(g, replace(p, weekly_availability=wa))


def _before_after(
    cur: sc.WorldGraph, kind: str, eid: UUID | None, pm: Mapping[str, Any], rc: int
) -> tuple[sc.WorldGraph, sc.WorldGraph] | None:
    p = cur.person(str(eid)) if eid is not None else None
    op: sc.InjectRTFeedback | None = None
    if kind in {"leave", "load_change"}:
        if p is None:
            return None
        if isinstance(bw := pm.get("before_weeks"), Mapping) and bw:
            return _restore_weeks(cur, p, bw, rc), cur
        if (ws := _dt(pm.get("week_start"))) is None:
            return None
        cut, oth = _oi(pm, "capacity_deduction_percent"), _oi(pm, "other_percent")
        if kind == "leave" and cut is not None:
            op = sc.InjectRTFeedback("leave", str(eid), None, ws, cut)
        elif kind == "load_change" and oth is not None:
            op = sc.InjectRTFeedback("load_change", str(eid), None, ws, None, oth)
    elif kind == "person_offboard":
        if p is None:
            return None
        if not p.active:
            return _wp(cur, replace(p, active=True)), cur
        op = sc.InjectRTFeedback("person_offboard", str(eid))
    elif kind in {"tracking_overdue", "tracking_handed_over", "work_delay"}:
        cid, wid = _uid(pm.get("commitment_id")), _uid(pm.get("work_id"))
        if cid is not None:
            if (c := cur.commitment(str(cid))) is None:
                return None
            wid = wid or _uid(c.work_id)
        if wid is None or cur.work(str(wid)) is None:
            return None
        days = d if (d := _oi(pm, "delay_days")) is not None else 1
        if kind == "work_delay" and days <= 0:
            return None
        if kind == "tracking_handed_over" and p is not None and not p.active:
            return _wp(cur, replace(p, active=True)), cur
        op = sc.InjectRTFeedback("work_delay", None, str(wid), delay_days=max(1, days))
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
    for r in diff.new_resource_conflict_chains:
        if r.overloaded and (wids & set(r.work_ids)):
            hits.add(r.person_id)
    hits.update(p for p, w in diff.inactive_assigned_works if w in wids)
    w_i = [w for w in diff.work_impacts if w.goal_id == gids]
    dw = {w.work_id for w in w_i if w.cascade_delay_days > 0}
    gd = next((g.delay_days for g in diff.goal_impacts if g.goal_id == gids), 0)
    max_d = max([gd, *(w_s[w] for w in dw)], default=0)
    blk = any(wids & set(c) for c in diff.new_logic_blocking_chains)
    if not (gd > 0 or dw or hits or blk):
        return None
    es = str(eid) if eid is not None else ""
    hits.update(c.person_id for c in gc if c.work_id in dw or c.person_id == es)
    return (gd or max_d), {u for pid in hits if (u := _uid(pid)) is not None}


def _vis(pr: Any, m: VisibilityMode, e: Employee) -> bool:
    kw: dict[str, Any] = {"employee_org_id": e.org_id, "employee_id": e.id}
    return VisibilityPolicy.can_view_person_detail(
        pr, mode=m, employee_department_id=e.department_id, **kw
    )


def evaluate_rt_feedback_for_org(
    session: Session,
    org_id: UUID,
    *,
    trigger_kind: str,
    employee_id: UUID | None = None,
    payload: Mapping[str, Any] | None = None,
) -> int:
    """Evaluate RT Feedback impact and dispatch redacted alerts."""
    CS, CG, E, OM, II = CapacitySetting, CollabGoal, Employee, OrgMembership, InboxItem
    st = session.exec(select(CS).where(CS.org_id == org_id)).one_or_none()
    if st is None or not st.enabled:
        return 0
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
    emps = {e.id: e for e in session.exec(select(E).where(E.org_id == org_id)).all()}
    uq = select(User, OM.employee_id).join(OM, col(OM.user_id) == User.id)
    rows = session.exec(uq.where(OM.org_id == org_id, User.is_active)).all()
    act = EmploymentStatus.ACTIVE
    users = {
        u.id: u
        for u, oe in rows
        if oe is None or (oe in emps and emps[oe].employment_status == act)
    }
    uq2 = select(II).where(II.org_id == org_id, II.kind == InboxKind.CAPACITY)
    uq2 = uq2.where(II.target_type == RT_FEEDBACK_TARGET_TYPE)
    uq2 = uq2.where(col(II.read_at).is_(None), col(II.done_at).is_(None))
    unr = {
        (r.recipient_user_id, r.target_id, r.message.rpartition("rt_event=")[2])
        for r in session.exec(uq2).all()
    }
    vis_mode, comms = VisibilityMode(st.visibility_mode), pair[1].all_commitments()
    w_s = {w.work_id: d for w in diff.work_impacts if (d := w.cascade_delay_days) > 0}
    tp, kc, created = RT_FEEDBACK_TARGET_TYPE, InboxKind.CAPACITY, 0
    for gid in sorted(goals, key=str):
        goal, gids = goals[gid], str(gid)
        wids = {w.work_id for w in pair[1].works if w.goal_id == gids}
        gc = [c for c in comms if c.work_id in wids]
        if (res := _goal_hits(diff, gids, wids, gc, w_s, employee_id)) is None:
            continue
        dd, imp_eids = res
        m_ids = {mu for eid in imp_eids for mu in reviewers_for(session, org_id, eid)}
        recips = ({goal.owner_user_id} | m_ids) & users.keys()
        pay = [str(org_id), trigger_kind, str(employee_id or ""), gids, pmap]
        raw = json.dumps(pay, sort_keys=True, default=str).encode()
        tok = hashlib.sha256(raw).hexdigest()[:16]
        link = f"/assistant?collab_goal={gid}&rt_event={tok}"
        imp_emps = [emps[eid] for eid in sorted(imp_eids, key=str) if eid in emps]
        for uid in sorted(recips, key=str):
            if (uid, gid, tok) in unr:
                continue
            pr = get_org_principal(org_id, users[uid], session)
            vis = [e.display_name for e in imp_emps if _vis(pr, vis_mode, e)]
            miss = not vis or len(vis) < len(imp_emps)
            fb = _T_VIS_D if dd > 0 else _T_VIS_R
            an = _T_ANON_D if dd > 0 else _T_ANON_R
            tmpl = an if miss else _BY_K.get(trigger_kind, fb)
            nm = "、".join(vis)
            zh, en = bilingual(tmpl, goal=goal.title, names=nm, days=max(1, dd))
            msg, men = f"{zh}\n{link}", f"{en}\n{link}"
            it = II(org_id=org_id, recipient_user_id=uid, kind=kc, message=msg)
            it.target_type, it.target_id, it.message_en = tp, gid, men
            add_item(session, it)
            created += 1
    return created
