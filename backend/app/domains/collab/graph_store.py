"""Read-only WorldGraph loader and deterministic fingerprint for collab."""

from __future__ import annotations

import hashlib
import heapq
import json
from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal, cast
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import Text, case, func, literal_column, true
from sqlalchemy import cast as sa_cast
from sqlalchemy import select as sa_select
from sqlmodel import Session, col, or_, select

from app.domains.base import utc_now
from app.domains.capability import models as capm
from app.domains.capacity import models as cap
from app.domains.collab import models as cm
from app.domains.evidence import models as em
from app.domains.org import models as om
from app.domains.profile import models as pm
from app.domains.scheduling_core import types as sc
from app.domains.scheduling_core.types import _AvailSrc, _RelKind, _WorkKind
from app.domains.work.models import WorkEvent

_CapSt = Literal["confirmed", "tentative", "unverified"]
_CAP_ST: dict[Any, _CapSt] = {"confirmed": "confirmed", "tentative": "tentative"}
_DEF_LVLS = sc.WorldGraph().capability_levels


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _anchor(db: Session, oid: UUID, now: datetime | None) -> date:
    from app.domains.capacity import calendar

    if now is None:
        return calendar.this_week(db, oid)
    tz_q = select(om.Organization.timezone).where(om.Organization.id == oid)
    tz = db.exec(tz_q).first() or "Asia/Shanghai"
    return sc.week_start(_utc(now).astimezone(ZoneInfo(tz)).date())


def _pdate(raw: object) -> date | None:
    if isinstance(raw, date) and not isinstance(raw, datetime):
        return raw
    try:
        return date.fromisoformat(raw) if isinstance(raw, str) else None
    except ValueError:
        return None


def _puuid(raw: object) -> UUID | None:
    try:
        return UUID(str(raw)) if raw is not None else None
    except ValueError:
        return None


def _win(q: Any, cs: Any, ce: Any, ws: date | None, we: date | None) -> Any:
    if ws is not None:
        q = q.where(ce >= ws)
    return q.where(cs <= we) if we is not None else q


def _pcomm(raw: object) -> sc.CommitmentEdge | None:
    if not isinstance(raw, Mapping):
        return None
    cid, wid = raw.get("commitment_id"), raw.get("work_id")
    pid = raw.get("person_id") or raw.get("employee_id")
    pct = raw.get("allocation_percent")
    sd, ed = _pdate(raw.get("start_date")), _pdate(raw.get("end_date"))
    if isinstance(cid, str) and isinstance(pid, str) and isinstance(wid, str):
        if type(pct) is int and sd is not None and ed is not None:
            r = raw.get("role_in_work")
            role = r if isinstance(r, str) and r else "execution"
            return sc.CommitmentEdge(cid, pid, wid, pct, sd, ed, role)
    return None


def _patch_holds(
    ops: Sequence[Mapping[str, object]],
    patch_gid: str | None,
    formal_commitments: Sequence[sc.CommitmentEdge] = (),
) -> tuple[list[sc.CommitmentEdge], set[str]]:
    state: dict[str, sc.CommitmentEdge] = {
        c.commitment_id: c for c in formal_commitments
    }
    emitted: set[str] = set()
    new_wids: set[str] = set()

    def _add_nw(raw: object) -> None:
        if isinstance(raw, Mapping):
            wid, gid = raw.get("work_id") or raw.get("id"), raw.get("goal_id")
            if (
                isinstance(wid, str)
                and wid
                and (patch_gid is None or gid is None or gid == patch_gid)
            ):
                new_wids.add(wid)

    def _drop_works(wids: set[str]) -> None:
        if not wids:
            return
        new_wids.difference_update(wids)
        for cid in [k for k, c in state.items() if c.work_id in wids]:
            state.pop(cid, None)
            emitted.discard(cid)

    def _shift_work(wid: object, days: object, shift_raw: object) -> None:
        shift_c = shift_raw if type(shift_raw) is bool else True
        if not isinstance(wid, str) or not wid or type(days) is not int or not shift_c:
            return
        if days == 0:
            return
        try:
            delta = timedelta(days=days)
        except OverflowError:
            return
        for cid, c in list(state.items()):
            if c.work_id != wid:
                continue
            try:
                sd, ed = c.start_date + delta, c.end_date + delta
            except OverflowError:
                continue
            state[cid] = replace(c, start_date=sd, end_date=ed)
            emitted.add(cid)

    def _add_nc(raw: object) -> None:
        for item in raw if isinstance(raw, list) else ():
            if e := _pcomm(item):
                state[e.commitment_id] = e
                emitted.add(e.commitment_id)

    for op in ops:
        k = str(op.get("op") or op.get("kind") or op.get("type") or "").lower()
        if k in {"add_work", "addwork"}:
            sub = op.get("work")
            _add_nw(sub if isinstance(sub, Mapping) else op)
        elif k in {"remove_work", "removework"}:
            if isinstance(wid := op.get("work_id"), str) and wid:
                _drop_works({wid})
        elif k in {"upsert_commitment", "upsertcommitment"}:
            sub = op.get("commitment")
            if e := _pcomm(sub if isinstance(sub, Mapping) else op):
                state[e.commitment_id] = e
                emitted.add(e.commitment_id)
        elif k in {"split_work", "splitwork"}:
            nw = op.get("new_works") or op.get("works")
            if isinstance(nw, list) and nw:
                if isinstance(swid := op.get("source_work_id"), str) and swid:
                    _drop_works({swid})
                for w in nw:
                    _add_nw(w)
                _add_nc(op.get("new_commitments") or op.get("commitments"))
        elif k in {"merge_works", "mergeworks"}:
            swids_raw = op.get("source_work_ids")
            if isinstance(swids_raw, list) and len(swids_raw) >= 2:
                _drop_works({w for w in swids_raw if isinstance(w, str) and w})
                _add_nw(op.get("merged_work") or op.get("work"))
                _add_nc(op.get("new_commitments") or op.get("commitments"))
        elif k in {"shift_work_window", "shiftworkwindow"}:
            _shift_work(
                op.get("work_id"),
                op.get("delta_days"),
                op.get("shift_commitments", True),
            )
        elif k in {"inject_rt_feedback", "injectrtfeedback"}:
            if str(op.get("kind") or "").lower() == "work_delay":
                days = op.get("delay_days")
                if type(days) is int and days >= 0:
                    _shift_work(
                        op.get("work_id"),
                        days,
                        op.get("shift_commitments", True),
                    )
        elif k in {"remove_commitment", "removecommitment"}:
            if isinstance(cid := op.get("commitment_id"), str):
                state.pop(cid, None)
                emitted.discard(cid)
    return [state[cid] for cid in state if cid in emitted], new_wids


pending_hold_edges = _patch_holds


def _merge_cap_levels(
    defs: Sequence[capm.CapabilityDefinition], sid: UUID | None
) -> tuple[str, ...]:
    order: dict[str, int] = {}
    adj: dict[str, set[str]] = defaultdict(set)
    indeg: dict[str, int] = {}
    for d in defs:
        rl = (d.level_rubric or {}).get("levels")
        if (sid is None or d.schema_version_id == sid) and isinstance(rl, list):
            ks = [
                k
                for x in rl
                if isinstance(x, dict) and isinstance(k := x.get("key"), str)
            ]
            for k in ks:
                order.setdefault(k, len(order))
                indeg.setdefault(k, 0)
            for uk, vk in zip(ks, ks[1:], strict=False):
                if uk != vk and vk not in adj[uk]:
                    adj[uk].add(vk)
                    indeg[vk] += 1
    if not order:
        return _DEF_LVLS
    heap = [(order[k], k) for k, deg in indeg.items() if deg == 0]
    heapq.heapify(heap)
    res: list[str] = []
    while heap:
        _, cur = heapq.heappop(heap)
        res.append(cur)
        for nxt in adj[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                heapq.heappush(heap, (order[nxt], nxt))
    if len(res) < len(order):
        raise ValueError(
            f"Incompatible capability level rubrics: {sorted(set(order) - set(res))}"
        )
    return tuple(res)


def _load_caps(
    db: Session,
    oid: UUID,
    eids: list[UUID],
    *,
    sources_out: dict[tuple[UUID, str], set[str]] | None = None,
) -> tuple[tuple[str, ...], dict[UUID, tuple[sc.CapabilityRecord, ...]]]:
    CS, CD = capm.CapabilitySchemaVersion, capm.CapabilityDefinition
    PV, CE, E = pm.ProfileVersion, pm.ClaimEvidence, em.Evidence
    q1 = select(CS.id).where(CS.org_id == oid, CS.status == capm.SchemaStatus.ACTIVE)
    q2 = select(CS.id).where(CS.org_id == oid).order_by(col(CS.version).desc())
    sid = db.exec(q1).first() or db.exec(q2).first()
    defs = db.exec(
        select(CD).where(CD.org_id == oid).order_by(col(CD.position), col(CD.id))
    ).all()
    kmap, cap_lvls = {d.id: d.key for d in defs}, _merge_cap_levels(defs, sid)
    if not eids:
        return cap_lvls, {}

    c_col = col(PV.snapshot).op("->")("claims")
    lpv = (
        select(col(PV.subject_employee_id).label("eid"), c_col.label("claims"))
        .where(PV.org_id == oid, col(PV.subject_employee_id).in_(eids))
        .distinct(col(PV.subject_employee_id))
        .order_by(col(PV.subject_employee_id), col(PV.revision).desc())
        .cte("lpv")
    )
    is_arr = func.jsonb_typeof(lpv.c.claims) == "array"
    safe_c = case((is_arr, lpv.c.claims), else_=func.jsonb_build_array())
    cl = func.jsonb_array_elements(safe_c).table_valued("value").alias("cl")
    cv = cl.c.value
    oj, pq, lc = cv.op("->>"), func.jsonb_path_query_array, literal_column
    q_cl = (
        sa_select(
            lpv.c.eid,
            oj("id"),
            oj("capability_definition_id"),
            oj("level"),
            oj("assessment_status"),
            pq(cv, lc("'$.evidence[*].id'::jsonpath")),
            pq(cv, lc("'$.evidence[*].evidence_id'::jsonpath")),
        )
        .select_from(lpv)
        .join(cl, true())
        .where(func.jsonb_typeof(cv) == "object")
    )
    claims: list[tuple[UUID, UUID | None, str, str, _CapSt, set[UUID]]] = []
    miss, ev_all = [], set()
    for emp_id, cid_s, did_s, lvl_s, st_s, ev1, ev2 in db.execute(q_cl).all():
        did = _puuid(did_s)
        if did is None or (ck := kmap.get(did)) is None:
            continue
        cid = _puuid(cid_s)
        ev_s = {i for r in (*(ev1 or ()), *(ev2 or ())) if (i := _puuid(r)) is not None}
        if not ev_s and cid is not None:
            miss.append(cid)
        ev_all.update(ev_s)
        st = _CAP_ST.get(st_s, "unverified")
        claims.append((emp_id, cid, ck, lvl_s if lvl_s is not None else "", st, ev_s))

    if miss:
        by_c: dict[UUID, set[UUID]] = defaultdict(set)
        q_ce = select(CE.claim_id, CE.evidence_id).where(CE.org_id == oid)
        for cid, eid in db.exec(q_ce.where(col(CE.claim_id).in_(miss))).all():
            by_c[cid].add(eid)
            ev_all.add(eid)
        for _, cid, _, _, _, ev_s in claims:
            if not ev_s and cid is not None:
                ev_s.update(by_c.get(cid, ()))

    ev_meta: dict[UUID, tuple[UUID, datetime | None, str]] = {}
    if ev_all:
        # Select only non-content columns to enforce zero-text read boundary.
        q_ev = select(E.id, E.subject_employee_id, E.occurred_at, E.source).where(
            E.org_id == oid,
            col(E.id).in_(ev_all),
            E.status == em.EvidenceStatus.ACTIVE,
            E.source != em.ASSIGNMENT_FEEDBACK_SOURCE,
        )
        for eid, subj, occ, src in db.exec(q_ev).all():
            ev_meta[eid] = (subj, _utc(occ) if occ is not None else None, src.strip())

    by_emp: dict[UUID, dict[str, sc.CapabilityRecord]] = defaultdict(dict)
    for eid_e, _, ck, lvl, st, ev_s in claims:
        act = {i for i in ev_s if (m := ev_meta.get(i)) and m[0] == eid_e}
        lat = max((o for i in act if (o := ev_meta[i][1]) is not None), default=None)
        by_emp[eid_e][ck] = sc.CapabilityRecord(ck, lvl, st, len(act), lat)
        if sources_out is not None:
            sources_out[(eid_e, ck)] = {s for i in act if (s := ev_meta[i][2])}
    return cap_lvls, {
        k: tuple(sorted(v.values(), key=lambda r: r.key)) for k, v in by_emp.items()
    }


def _load_history(
    db: Session, oid: UUID, *, employee_ids: Collection[UUID] | None = None
) -> dict[UUID, frozenset[str]]:
    if employee_ids is not None and not employee_ids:
        return {}
    grps: dict[tuple[str, UUID], set[UUID]] = defaultdict(set)
    q_we = select(WorkEvent.task_id, WorkEvent.actor_employee_id).where(
        WorkEvent.org_id == oid, col(WorkEvent.task_id).is_not(None)
    )
    if employee_ids is not None:
        tids = select(WorkEvent.task_id).where(
            WorkEvent.org_id == oid,
            col(WorkEvent.actor_employee_id).in_(list(employee_ids)),
            col(WorkEvent.task_id).is_not(None),
        )
        q_we = q_we.where(col(WorkEvent.task_id).in_(tids))
    for tid, aid in db.exec(q_we.distinct()).all():
        if tid is not None:
            grps[("t", tid)].add(aid)
    CC = cm.CollabCommitment
    q_cc = select(CC.goal_id, CC.work_id, CC.employee_id).where(
        CC.org_id == oid, CC.status != cm.CommitmentStatus.CANCELLED
    )
    if employee_ids is not None:
        gids_h = select(CC.goal_id).where(
            CC.org_id == oid,
            CC.status != cm.CommitmentStatus.CANCELLED,
            col(CC.employee_id).in_(list(employee_ids)),
        )
        q_cc = q_cc.where(col(CC.goal_id).in_(gids_h))
    for gid, wid, eid in db.exec(q_cc.distinct()).all():
        grps[("g", gid)].add(eid)
        grps[("w", wid)].add(eid)
    peers: dict[UUID, set[str]] = defaultdict(set)
    for grp in grps.values():
        if len(grp) >= 2:
            for eid in grp:
                peers[eid].update(str(o) for o in grp if o != eid)
    return {eid: frozenset(others) for eid, others in peers.items()}


def _load_avail(
    db: Session,
    oid: UUID,
    eids: list[UUID],
    ws_f: date | None,
    ws_c: date | None,
    gw: set[date],
    now: datetime | None,
) -> dict[UUID, tuple[sc.WeeklyAvailability, ...]]:
    if not eids:
        return {}
    CS, CW = cap.CapacitySetting, cap.CapacityWeek
    CF, CU = cap.CapacityWeekForecast, cap.CapacityUnavailability
    st = db.exec(select(CS).where(CS.org_id == oid)).one_or_none()
    reg = st.default_allocation_cap_percent if st is not None else 70
    av_f = min(ws_f, min(gw)) if ws_f and gw else ws_f
    av_c = max(ws_c, max(gw)) if ws_c and gw else ws_c
    av_end = av_c + timedelta(days=6) if av_c else None

    def _r(m: Any, cs: Any, ce: Any, end: date | None) -> list[Any]:
        q = select(m).where(m.org_id == oid, col(m.employee_id).in_(eids))
        return list(db.exec(_win(q, cs, ce, av_f, end)).all())

    conf: dict[tuple[UUID, date], int] = {}
    ew: dict[UUID, set[date]] = defaultdict(set)
    for r in _r(CW, CW.week_start, CW.week_start, av_c):
        conf[(r.employee_id, r.week_start)] = r.other_percent
        ew[r.employee_id].add(r.week_start)
    fc_map: dict[tuple[UUID, date], tuple[int, _AvailSrc]] = {}
    for fc in _r(CF, CF.week_start, CF.week_start, av_c):
        m = fc.source == cap.ForecastSource.MANAGER_OVERRIDE
        fs: _AvailSrc = "manager_override" if m else "agent_auto"
        fc_map[(fc.employee_id, fc.week_start)] = (fc.forecast_other_percent, fs)
        ew[fc.employee_id].add(fc.week_start)
    unav: dict[UUID, list[cap.CapacityUnavailability]] = defaultdict(list)
    for u in _r(CU, CU.start_date, CU.end_date, av_end):
        unav[u.employee_id].append(u)
        s = max(u.start_date, av_f) if av_f else u.start_date
        e = min(u.end_date, av_end) if av_end else u.end_date
        ew[u.employee_id].update(sc.iter_weeks(s, e))

    from app.domains.capacity import calendar

    anchor_w, mw = _anchor(db, oid, now), calendar.MAX_WORKLOAD_WEEKS
    st_w = ws_f or anchor_w
    if ws_c is not None:
        base_w = set(sc.iter_weeks(st_w, ws_c)) if st_w <= ws_c else set()
    else:
        base_w = {st_w + timedelta(weeks=i) for i in range(mw)}

    out: dict[UUID, tuple[sc.WeeklyAvailability, ...]] = {}
    for eid in eids:
        ur, items = unav[eid], []
        for ws in sorted(base_w | gw | ew[eid]):
            days = 0
            for d in range(5):
                dy = ws + timedelta(days=d)
                days += all(not u.start_date <= dy <= u.end_date for u in ur)
            other, fe = conf.get((eid, ws)), fc_map.get((eid, ws))
            src: _AvailSrc = (
                "confirmed" if other is not None else fe[1] if fe else "unconfirmed"
            )
            cp, fv = max(0, min(100, 100 * days // 5)), fe[0] if fe else None
            items.append(sc.WeeklyAvailability(ws, cp, reg, 100, other, fv, src))
        out[eid] = tuple(items)
    return out


def _work_node(w: cm.CollabWork) -> sc.WorkNode:
    reqs = tuple(
        sc.CapabilityRequirement(
            str(r["key"]), str(r["minimum_level"]), bool(r.get("required", True))
        )
        for r in w.required_capabilities or ()
        if isinstance(r, dict) and "key" in r and "minimum_level" in r
    )
    pw = str(w.parent_work_id) if w.parent_work_id else None
    wk, hc = cast(_WorkKind, str(w.work_kind)), w.headcount or 1
    ws, we, ap = w.window_start, w.window_end, w.allocation_percent
    h = (str(w.id), str(w.goal_id), w.title, w.deliverable)
    return sc.WorkNode(*h, ws, we, reqs, wk, pw, hc, ap)


def _rel_edge(r: cm.CollabRelation, wids: set[UUID]) -> sc.RelationEdge | None:
    rid = str(r.id)
    if r.relation_kind == cm.RelationKind.WORK_DEPENDENCY:
        sw, tw, dk = r.source_work_id, r.target_work_id, r.dependency_kind
        if sw in wids and tw in wids and dk:
            return sc.RelationEdge(
                rid, "work_dependency", str(sw), str(tw), cast(_RelKind, str(dk))
            )
    elif r.work_id in wids and r.collaboration_kind:
        se, te, ck = r.source_employee_id, r.target_employee_id, r.collaboration_kind
        if se and te:
            k = cast(_RelKind, str(ck))
            return sc.RelationEdge(
                rid, "person_collaboration", str(se), str(te), k, str(r.work_id)
            )
    return None


@dataclass(frozen=True, slots=True)
class PendingHoldEntry:
    patch: cm.CollabPatch
    edge: sc.CommitmentEdge


def ops_touch_employees(
    ops: Sequence[Mapping[str, Any]], emp_strs: Collection[str]
) -> bool:
    """Return True if any patch op references an employee ID in emp_strs."""
    for op in ops:
        for key in ("person_id", "employee_id", "source_id", "target_id"):
            if isinstance(v := op.get(key), str) and v in emp_strs:
                return True
        if isinstance(c := op.get("commitment"), Mapping):
            for key in ("person_id", "employee_id"):
                if isinstance(v := c.get(key), str) and v in emp_strs:
                    return True
        if isinstance(r := op.get("relation"), Mapping):
            for key in ("source_id", "target_id"):
                if isinstance(v := r.get(key), str) and v in emp_strs:
                    return True
        for arr_key in ("new_commitments", "commitments"):
            if isinstance(arr := op.get(arr_key), list):
                for item in arr:
                    if isinstance(item, Mapping) and any(
                        isinstance(v := item.get(k), str) and v in emp_strs
                        for k in ("person_id", "employee_id")
                    ):
                        return True
    return False


def load_pending_holds(
    session: Session,
    org_id: UUID,
    *,
    valid_employee_ids: Collection[UUID],
    window_start: date | None = None,
    window_end: date | None = None,
    now: datetime | None = None,
    exclude_patch_id: UUID | None = None,
    exclude_patch_ids: Collection[UUID] = (),
    exclude_draft_work_ids: Collection[UUID] = (),
    exclude_draft_commitment_ids: Collection[UUID] = (),
    formal_commitments: Sequence[cm.CollabCommitment] | None = None,
    goal_ids: Collection[UUID] | None = None,
    scoped_only: bool = False,
) -> list[PendingHoldEntry]:
    """Resolve unexpired PENDING CollabPatch hold deltas overlapping the window."""
    CP, CW, CC = cm.CollabPatch, cm.CollabWork, cm.CollabCommitment
    eff = _utc(now) if now is not None else utc_now()
    excl = set(exclude_patch_ids) | ({exclude_patch_id} if exclude_patch_id else set())
    vpids = {str(e) for e in valid_employee_ids}
    pq = select(CP).where(
        CP.org_id == org_id,
        CP.status == cm.PatchStatus.PENDING,
        col(CP.hold_expires_at).is_not(None),
        col(CP.hold_expires_at) > eff,
    )
    if excl:
        pq = pq.where(col(CP.id).notin_(sorted(excl)))
    rel_gids: set[UUID] = set()
    if scoped_only:
        rel_gids = set(goal_ids or ())
        if formal_commitments is not None:
            rel_gids.update(c.goal_id for c in formal_commitments)
        elif valid_employee_ids:
            rel_gids.update(
                session.exec(
                    select(col(CC.goal_id)).where(
                        CC.org_id == org_id,
                        CC.status == cm.CommitmentStatus.ACTIVE,
                        col(CC.employee_id).in_(sorted(set(valid_employee_ids))),
                    )
                ).all()
            )
        preds: list[Any] = []
        if rel_gids:
            preds.append(col(CP.goal_id).in_(sorted(rel_gids)))
        preds.extend(sa_cast(col(CP.ops), Text).contains(es) for es in sorted(vpids))
        if not preds:
            return []
        pq = pq.where(or_(*preds))

    pending = [
        p
        for p in session.exec(pq.order_by(col(CP.created_at), col(CP.id))).all()
        if p.hold_expires_at
        and _utc(p.hold_expires_at) > eff
        and (
            not scoped_only
            or p.goal_id in rel_gids
            or ops_touch_employees(p.ops, vpids)
        )
    ]
    if not pending:
        return []

    ex_dw, ex_dc = set(exclude_draft_work_ids), set(exclude_draft_commitment_ids)
    pgids = {p.goal_id for p in pending if p.goal_id is not None}
    op_wids: set[UUID] = set()
    for p in pending:
        for op in p.ops:
            w_obj = op.get("work")
            c_obj = op.get("commitment")
            for raw in (
                op.get("work_id"),
                w_obj.get("work_id") if isinstance(w_obj, dict) else None,
                c_obj.get("work_id") if isinstance(c_obj, dict) else None,
            ):
                if isinstance(raw, str) and (wu := _puuid(raw)) is not None:
                    op_wids.add(wu)
    wgs_q = select(CW.id, CW.goal_id).where(CW.org_id == org_id)
    skip_wgs = False
    if pgids and op_wids:
        wgs_q = wgs_q.where(
            or_(col(CW.goal_id).in_(sorted(pgids)), col(CW.id).in_(sorted(op_wids)))
        )
    elif pgids:
        wgs_q = wgs_q.where(col(CW.goal_id).in_(sorted(pgids)))
    elif op_wids:
        wgs_q = wgs_q.where(col(CW.id).in_(sorted(op_wids)))
    else:
        skip_wgs = True
    wgs = (
        {}
        if skip_wgs
        else {k: v for k, v in session.exec(wgs_q).all() if k not in ex_dw}
    )
    e_ids = sorted(set(valid_employee_ids))
    cgs_q = select(CC.id, CC.goal_id).where(CC.org_id == org_id)
    skip_cgs = False
    if pgids and e_ids:
        cgs_q = cgs_q.where(
            or_(col(CC.goal_id).in_(sorted(pgids)), col(CC.employee_id).in_(e_ids))
        )
    elif pgids:
        cgs_q = cgs_q.where(col(CC.goal_id).in_(sorted(pgids)))
    elif e_ids:
        cgs_q = cgs_q.where(col(CC.employee_id).in_(e_ids))
    else:
        skip_cgs = True
    cgs = (
        {}
        if skip_cgs
        else {k: v for k, v in session.exec(cgs_q).all() if k not in ex_dc}
    )
    if formal_commitments is not None:
        raw_f = [c for c in formal_commitments if c.goal_id in pgids]
    elif pgids:
        raw_f = list(
            session.exec(
                select(CC)
                .where(
                    CC.org_id == org_id,
                    CC.status == cm.CommitmentStatus.ACTIVE,
                    col(CC.goal_id).in_(sorted(pgids)),
                )
                .order_by(col(CC.id))
            ).all()
        )
    else:
        raw_f = []

    f_id: dict[tuple[UUID, str], sc.CommitmentEdge] = {}
    f_wks: dict[tuple[UUID, str], set[date]] = {}
    f_goal: dict[UUID, list[sc.CommitmentEdge]] = defaultdict(list)
    for c in raw_f:
        ce = sc.CommitmentEdge(
            str(c.id),
            str(c.employee_id),
            str(c.work_id),
            c.allocation_percent,
            c.start_date,
            c.end_date,
            c.role_in_work,
        )
        fk = (c.goal_id, ce.commitment_id)
        f_id[fk], f_wks[fk] = ce, set(sc.iter_weeks(ce.start_date, ce.end_date))
        f_goal[c.goal_id].append(ce)

    entries: list[PendingHoldEntry] = []
    for patch in pending:
        pg, pid = patch.goal_id, patch.id
        edges, new_w = _patch_holds(
            patch.ops, str(pg) if pg else None, f_goal.get(pg, ()) if pg else ()
        )
        for e in edges:
            wu, cu = _puuid(e.work_id), _puuid(e.commitment_id)
            wg = wgs.get(wu) if wu is not None else None
            cg = cgs.get(cu) if cu is not None else None
            ok_w = (
                (pg is not None and wg == pg) if wg is not None else e.work_id in new_w
            )
            if (
                e.person_id not in vpids
                or not ok_w
                or (cg is not None and cg != pg)
                or e.allocation_percent <= 0
                or e.end_date < e.start_date
            ):
                continue
            if (window_start and e.end_date < window_start) or (
                window_end and e.start_date > window_end
            ):
                continue
            if pg is None or (cf := f_id.get((pg, e.commitment_id))) is None:
                entries.append(
                    PendingHoldEntry(
                        patch,
                        replace(e, commitment_id=f"{e.commitment_id}::hold::{pid}"),
                    )
                )
                continue
            fw = f_wks[(pg, e.commitment_id)]
            for ws in sc.iter_weeks(e.start_date, e.end_date):
                f_pw = (
                    cf.allocation_percent
                    if (e.person_id == cf.person_id and ws in fw)
                    else 0
                )
                if (delta := e.allocation_percent - f_pw) > 0:
                    ce = sc.CommitmentEdge(
                        f"{e.commitment_id}::hold::{pid}::{ws.isoformat()}",
                        e.person_id,
                        e.work_id,
                        delta,
                        ws,
                        ws + timedelta(days=6),
                        e.role_in_work,
                    )
                    entries.append(PendingHoldEntry(patch, ce))
    return entries


def has_published_records(session: Session, org_id: UUID, goal_id: UUID) -> bool:
    """Return True if a goal already has formal commitments or committed patches."""
    return bool(published_draft_goal_ids(session, org_id, [goal_id]))


def published_draft_goal_ids(
    session: Session, org_id: UUID, draft_ids: Collection[UUID]
) -> set[UUID]:
    """Return subset of draft goal IDs that already have commitments or committed patches."""
    if not draft_ids:
        return set()
    CC, CP, d_ids = cm.CollabCommitment, cm.CollabPatch, list(draft_ids)
    out = set(
        session.exec(
            select(CC.goal_id).where(CC.org_id == org_id, col(CC.goal_id).in_(d_ids))
        ).all()
    )
    out.update(
        g
        for g in session.exec(
            select(CP.goal_id).where(
                CP.org_id == org_id,
                col(CP.goal_id).in_(d_ids),
                CP.status == cm.PatchStatus.COMMITTED,
            )
        ).all()
        if g is not None
    )
    return out


def load_world_graph(
    session: Session,
    org_id: UUID,
    *,
    goal_ids: Collection[UUID] | None = None,
    window_start: date | None = None,
    window_end: date | None = None,
    include_pending_holds: bool = True,
    exclude_patch_id: UUID | None = None,
    exclude_patch_ids: Collection[UUID] = (),
    now: datetime | None = None,
    cap_sources_out: dict[tuple[UUID, str], set[str]] | None = None,
    extra_goal_windows: Sequence[tuple[date, date]] = (),
    exclude_draft_work_ids: Collection[UUID] = (),
    exclude_draft_commitment_ids: Collection[UUID] = (),
    include_draft_goals: bool = True,
    employee_ids: Collection[UUID] | None = None,
) -> sc.WorldGraph:
    """Assemble an immutable WorldGraph from tenant-scoped read-only queries."""
    CG, CW, CR = cm.CollabGoal, cm.CollabWork, cm.CollabRelation
    CC = cm.CollabCommitment

    g_rows: list[cm.CollabGoal] = []
    if goal_ids is None or len(goal_ids) > 0:
        gq = select(CG).where(CG.org_id == org_id)
        gq = _win(gq, CG.target_start, CG.target_end, window_start, window_end)
        if goal_ids is not None:
            gq = gq.where(col(CG.id).in_(list(goal_ids)))
        cand_rows = list(session.exec(gq.order_by(col(CG.id))).all())
        if not include_draft_goals:
            pub_drafts = published_draft_goal_ids(
                session,
                org_id,
                [g.id for g in cand_rows if g.status == cm.GoalStatus.DRAFT],
            )
            g_rows = [
                g
                for g in cand_rows
                if g.status != cm.GoalStatus.DRAFT or g.id in pub_drafts
            ]
        else:
            g_rows = cand_rows
    gids = {g.id for g in g_rows}

    w_rows: list[cm.CollabWork] = []
    r_rows: list[cm.CollabRelation] = []
    if gids:
        wq = select(CW).where(CW.org_id == org_id, col(CW.goal_id).in_(gids))
        if not include_draft_goals:
            wq = wq.where(~col(CW.is_stage))
        wq = _win(wq, CW.window_start, CW.window_end, window_start, window_end)
        w_rows = list(session.exec(wq.order_by(col(CW.id))).all())
        rq = select(CR).where(CR.org_id == org_id, col(CR.goal_id).in_(gids))
        r_rows = list(session.exec(rq.order_by(col(CR.id))).all())
    wids = {w.id for w in w_rows}

    ws_f = sc.week_start(window_start) if window_start else None
    ws_c = sc.week_start(window_end) if window_end else None
    we_c = ws_c + timedelta(days=6) if ws_c else None

    seen_c: dict[str, sc.CommitmentEdge] = {}
    p_cmts: dict[str, list[sc.CommitmentEdge]] = defaultdict(list)
    g_cmts: dict[str, sc.CommitmentEdge] = {}

    def _rec(edge: sc.CommitmentEdge, gid: UUID | None) -> None:
        if edge.commitment_id not in seen_c:
            seen_c[edge.commitment_id] = edge
            p_cmts[edge.person_id].append(edge)
            if gid is not None and gid in gids:
                g_cmts[edge.commitment_id] = edge

    cq = select(CC).where(CC.org_id == org_id, CC.status == cm.CommitmentStatus.ACTIVE)
    scoped_seed: set[UUID] | None = None
    skip_cmts = False
    if employee_ids is not None:
        scoped_seed = set(employee_ids) | {
            u
            for rel in r_rows
            for u in (rel.source_employee_id, rel.target_employee_id)
            if u is not None
        }
        if gids:
            scoped_seed.update(
                session.exec(
                    select(col(CC.employee_id)).where(
                        CC.org_id == org_id,
                        CC.status == cm.CommitmentStatus.ACTIVE,
                        col(CC.goal_id).in_(sorted(gids)),
                    )
                ).all()
            )
        if scoped_seed:
            cq = cq.where(col(CC.employee_id).in_(sorted(scoped_seed)))
        else:
            skip_cmts = True
    loaded_cmts = (
        []
        if skip_cmts
        else list(
            session.exec(
                _win(cq, CC.start_date, CC.end_date, ws_f, we_c).order_by(col(CC.id))
            ).all()
        )
    )
    for c in loaded_cmts:
        a = (str(c.id), str(c.employee_id), str(c.work_id), c.allocation_percent)
        _rec(sc.CommitmentEdge(*a, c.start_date, c.end_date, c.role_in_work), c.goal_id)

    q_e = select(om.Employee).where(om.Employee.org_id == org_id)
    if scoped_seed is not None:
        s_eids = sorted(scoped_seed | {c.employee_id for c in loaded_cmts})
        emps = (
            list(
                session.exec(
                    q_e.where(col(om.Employee.id).in_(s_eids)).order_by(
                        col(om.Employee.id)
                    )
                ).all()
            )
            if s_eids
            else []
        )
    else:
        emps = list(session.exec(q_e.order_by(col(om.Employee.id))).all())
    eids = [e.id for e in emps]
    cap_lvls, caps_emp = _load_caps(session, org_id, eids, sources_out=cap_sources_out)
    hist = _load_history(
        session, org_id, employee_ids=eids if employee_ids is not None else None
    )

    if include_pending_holds:
        for entry in load_pending_holds(
            session,
            org_id,
            valid_employee_ids=eids,
            window_start=ws_f,
            window_end=we_c,
            now=now,
            exclude_patch_id=exclude_patch_id,
            exclude_patch_ids=exclude_patch_ids,
            exclude_draft_work_ids=exclude_draft_work_ids,
            exclude_draft_commitment_ids=exclude_draft_commitment_ids,
            formal_commitments=loaded_cmts if ws_f is None and we_c is None else None,
            goal_ids=gids,
            scoped_only=employee_ids is not None,
        ):
            _rec(replace(entry.edge, is_hold=True), entry.patch.goal_id)

    gw = {w for g in g_rows for w in sc.iter_weeks(g.target_start, g.target_end)}
    gw |= {w for ws_d, we_d in extra_goal_windows for w in sc.iter_weeks(ws_d, we_d)}
    gw |= {w for wk in w_rows for w in sc.iter_weeks(wk.window_start, wk.window_end)}
    gw |= {w for e in seen_c.values() for w in sc.iter_weeks(e.start_date, e.end_date)}
    avail = _load_avail(session, org_id, eids, ws_f, ws_c, gw, now)

    people = []
    for emp in emps:
        cs = tuple(sorted(p_cmts.get(str(emp.id), ()), key=lambda x: x.commitment_id))
        act = emp.employment_status == om.EmploymentStatus.ACTIVE
        meta = (("department_id", str(emp.department_id)),) if emp.department_id else ()
        ph = (str(emp.id), caps_emp.get(emp.id, ()), avail.get(emp.id, ()))
        people.append(sc.PersonNode(*ph, cs, hist.get(emp.id, frozenset()), act, meta))
    goals = tuple(
        sc.GoalNode(str(g.id), g.title, g.target_start, g.target_end, g.priority)
        for g in g_rows
    )
    works = tuple(_work_node(w) for w in w_rows)
    ext_works: tuple[sc.WorkNode, ...] = ()
    if goal_ids and gids:
        ext_wuids = sorted(
            {
                u
                for c in seen_c.values()
                if (u := _puuid(c.work_id)) is not None and u not in wids
            }
        )
        if ext_wuids:
            ext_rows = list(
                session.exec(
                    select(CW)
                    .where(
                        CW.org_id == org_id,
                        col(CW.id).in_(ext_wuids),
                        col(CW.goal_id).notin_(gids),
                    )
                    .order_by(col(CW.id))
                ).all()
            )
            ext_works = tuple(_work_node(w) for w in ext_rows)
    rels = tuple(edge for r in r_rows if (edge := _rel_edge(r, wids)) is not None)
    cmts = tuple(sorted(g_cmts.values(), key=lambda c: c.commitment_id))
    return sc.WorldGraph(tuple(people), goals, works, rels, cmts, cap_lvls, ext_works)


def _canon(v: object) -> Any:
    if isinstance(v, date):
        return _utc(v).isoformat() if isinstance(v, datetime) else v.isoformat()
    if isinstance(v, Mapping):
        # runtime-only CommitmentEdge.is_hold must not perturb graph fingerprints
        return {str(k): _canon(val) for k, val in sorted(v.items()) if k != "is_hold"}
    if isinstance(v, (frozenset, set, list, tuple)):
        return sorted(
            (_canon(x) for x in v), key=lambda x: json.dumps(x, sort_keys=True)
        )
    return v


def compute_graph_fingerprint(graph: sc.WorldGraph) -> str:
    """Compute an order-independent SHA-256 fingerprint of a WorldGraph."""
    data = cast(dict[str, Any], _canon(asdict(graph)))
    data["capability_levels"] = list(graph.capability_levels)
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
