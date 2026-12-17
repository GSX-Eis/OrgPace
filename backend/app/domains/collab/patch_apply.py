"""GraphPatch DB persistence kernel and ADR-0046 forecast confirmation."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from pydantic import JsonValue
from sqlmodel import Session, col, select

from app.authz.principal import Principal
from app.domains.audit.service import record_audit
from app.domains.capacity.workload_weeks import set_week
from app.domains.collab import models as cm
from app.domains.collab.patch_codec import (
    PatchInvalid,
    extract_patch_meta,
    non_committable_op_codes,
    parse_collab_uuid,
    require_employee_uuid,
    validate_patch_scope,
)
from app.domains.org.models import Employee, EmploymentStatus
from app.domains.scheduling_core import patch as sp
from app.domains.scheduling_core import types as st


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _ok(cond: bool, msg: str) -> None:
    if not cond:
        raise PatchInvalid(msg)


def _or_in(ca: Any, va: set[UUID], cb: Any, vb: set[UUID]) -> Any:
    a, b = col(ca).in_(va) if va else None, col(cb).in_(vb) if vb else None
    if a is not None and b is not None:
        return a | b
    return a if a is not None else b


def _by_id(db: Session, m: Any, oid: UUID, rid: UUID) -> Any:
    return db.exec(select(m).where(m.org_id == oid, m.id == rid)).one_or_none()


def _grows(db: Session, m: Any, oid: UUID, gid: UUID, cond: Any) -> list[Any]:
    return list(db.exec(select(m).where(m.org_id == oid, m.goal_id == gid, cond)).all())


def extract_patch_refs(
    patch: sp.GraphPatch,
) -> tuple[set[UUID], set[UUID], set[UUID], set[UUID]]:
    """Employee, work, commitment and relation ids a patch names (no DB access)."""
    eids: set[UUID] = set()
    wids, cids, rids = set[UUID](), set[UUID](), set[UUID]()

    def _edges(
        rs: tuple[st.RelationEdge, ...], cs: tuple[st.CommitmentEdge, ...]
    ) -> None:
        for c in cs:
            eids.add(require_employee_uuid(c.person_id))
            if (cid := parse_collab_uuid(c.commitment_id)) is not None:
                cids.add(cid)
        for r in rs:
            if r.relation_type == "person_collaboration":
                eids.add(require_employee_uuid(r.source_id))
                eids.add(require_employee_uuid(r.target_id))

    for op in patch.ops:
        if isinstance(op, sp.UpsertCommitment):
            _edges((), (op.commitment,))
        elif isinstance(op, sp.RemoveCommitment):
            if (cid := parse_collab_uuid(op.commitment_id)) is not None:
                cids.add(cid)
        elif isinstance(op, sp.RemoveWork | sp.ShiftWorkWindow):
            if (wid := parse_collab_uuid(op.work_id)) is not None:
                wids.add(wid)
        elif isinstance(op, sp.SplitWork):
            if (wid := parse_collab_uuid(op.source_work_id)) is not None:
                wids.add(wid)
            _edges(op.new_relations, op.new_commitments)
        elif isinstance(op, sp.MergeWorks):
            wids.update(u for rw in op.source_work_ids if (u := parse_collab_uuid(rw)))
            _edges(op.new_relations, op.new_commitments)
        elif isinstance(op, sp.AddRelation):
            _edges((op.relation,), ())
        elif isinstance(op, sp.RemoveRelation):
            if (rid := parse_collab_uuid(op.relation_id)) is not None:
                rids.add(rid)
        elif isinstance(op, sp.InjectRTFeedback):
            if op.person_id is not None:
                eids.add(require_employee_uuid(op.person_id))
            if op.work_id is not None and (wid := parse_collab_uuid(op.work_id)):
                wids.add(wid)
    return eids, wids, cids, rids


def resolve_touched_employee_ids(
    session: Session,
    org_id: UUID,
    eids: set[UUID],
    wids: set[UUID],
    cids: set[UUID],
    rids: set[UUID],
) -> set[UUID]:
    """Add the employees behind the named works, commitments and relations."""
    eids = set(eids)
    CC, CR = cm.CollabCommitment, cm.CollabRelation
    if wids or cids:
        cond = _or_in(CC.work_id, wids, CC.id, cids)
        eids.update(
            session.exec(select(CC.employee_id).where(CC.org_id == org_id, cond)).all()
        )
    if wids or rids:
        cond = _or_in(CR.work_id, wids, CR.id, rids)
        rk = cm.RelationKind.PERSON_COLLABORATION
        q_cr = select(CR.source_employee_id, CR.target_employee_id).where(
            CR.org_id == org_id, CR.relation_kind == rk, cond
        )
        for se, te in session.exec(q_cr).all():
            eids.update(eid for eid in (se, te) if eid is not None)
    return eids


def collect_touched_employee_ids(
    session: Session, org_id: UUID, patch: sp.GraphPatch
) -> set[UUID]:
    """Collect directly and indirectly touched employee UUIDs for locking."""
    return resolve_touched_employee_ids(session, org_id, *extract_patch_refs(patch))


def apply_patch_to_db(
    session: Session,
    org_id: UUID,
    goal: cm.CollabGoal,
    patch_row: cm.CollabPatch,
    patch: sp.GraphPatch,
    now: datetime,
) -> dict[str, UUID]:
    """Persist all 10 GraphPatch primitives atomically inside caller tx."""
    _ok(
        goal.org_id == org_id and patch_row.org_id == org_id,
        "Tenant mismatch for goal or patch",
    )
    _ok(patch_row.goal_id == goal.id, "Patch does not belong to goal")
    validate_patch_scope(goal.id, patch)
    if non_committable := non_committable_op_codes(patch):
        _ok(False, f"Unsupported feedback operation: {', '.join(non_committable)}")
    eff_now = _utc(now)
    oid, gid, pid = org_id, goal.id, patch_row.id
    CW, CR, CC = cm.CollabWork, cm.CollabRelation, cm.CollabCommitment
    id_map: dict[str, UUID] = {}

    def _resolve(raw: str) -> UUID:
        u = parse_collab_uuid(raw)
        return u if u is not None else id_map.setdefault(raw, uuid4())

    def _lookup(raw: str) -> UUID | None:
        u = parse_collab_uuid(raw)
        return u if u is not None else id_map.get(raw)

    def _req_works(wids: set[UUID]) -> None:
        if not wids:
            return
        q = select(CW.id, CW.goal_id).where(CW.org_id == oid, col(CW.id).in_(wids))
        found = dict(session.exec(q).all())
        for wid in wids:
            _ok(wid in found, f"Unknown work node: {wid}")
            _ok(found[wid] == gid, "Cross-goal work modification is forbidden")

    def _work_id(raw: str) -> UUID:
        if (wid := _lookup(raw)) is None:
            raise PatchInvalid("Unknown work node")
        _req_works({wid})
        return wid

    def _add_work(w: st.WorkNode) -> None:
        _ok(
            w.goal_id == str(gid) and w.window_end >= w.window_start,
            "Invalid work goal or date window",
        )
        _ok(w.headcount >= 1, "Work headcount must be >= 1")
        _ok(
            w.allocation_percent is None or 1 <= w.allocation_percent <= 100,
            "Work allocation_percent must be between 1 and 100",
        )
        wid = _resolve(w.work_id)
        _ok(_by_id(session, CW, oid, wid) is None, f"Work node already exists: {wid}")
        parent_id = _work_id(w.parent_work_id) if w.parent_work_id else None
        _ok(parent_id != wid, "Work node cannot be its own parent")
        reqs: list[dict[str, JsonValue]] = [
            {"key": r.key, "minimum_level": r.minimum_level, "required": r.required}
            for r in w.required_capabilities
        ]
        d: dict[str, Any] = {"id": wid, "org_id": oid, "goal_id": gid}
        d |= {"parent_work_id": parent_id, "title": w.title}
        d |= {"deliverable": w.deliverable, "required_capabilities": reqs}
        d |= {"window_start": w.window_start, "window_end": w.window_end}
        d |= {"work_kind": cm.WorkKind(w.work_kind), "headcount": w.headcount}
        d |= {"allocation_percent": w.allocation_percent, "status": cm.WorkStatus.OPEN}
        session.add(CW(**d))
        session.flush()

    def _del_works(wids: set[UUID], keep: Collection[UUID] = ()) -> list[Any]:
        _req_works(wids)
        keep_set, reattach = set(keep), []
        # Detach child self-FKs before delete; reattach surviving children if reused.
        for ch in _grows(session, CW, oid, gid, col(CW.parent_work_id).in_(wids)):
            if ch.id not in wids and ch.parent_work_id in keep_set:
                reattach.append((ch, ch.parent_work_id))
            ch.parent_work_id = None
            session.add(ch)
        rc = col(CR.source_work_id).in_(wids) | col(CR.target_work_id).in_(wids)
        rc |= col(CR.work_id).in_(wids)
        for cmt in _grows(session, CC, oid, gid, col(CC.work_id).in_(wids)):
            session.delete(cmt)
        for rel in _grows(session, CR, oid, gid, rc):
            session.delete(rel)
        session.flush()
        for w in _grows(session, CW, oid, gid, col(CW.id).in_(wids)):
            session.delete(w)
        session.flush()
        return reattach

    def _add_rel(r: st.RelationEdge) -> None:
        rid = _resolve(r.relation_id)
        _ok(
            _by_id(session, CR, oid, rid) is None,
            f"Relation edge already exists: {rid}",
        )
        rk = cm.RelationKind(r.relation_type)
        d: dict[str, Any] = {"id": rid, "org_id": oid, "goal_id": gid}
        d["relation_kind"] = rk
        if rk == cm.RelationKind.WORK_DEPENDENCY:
            swid, twid = _work_id(r.source_id), _work_id(r.target_id)
            _ok(swid != twid, "Work dependency relation cannot self-loop")
            d |= {"source_work_id": swid, "target_work_id": twid}
            d["dependency_kind"] = cm.DependencyKind(r.kind)
        else:
            _ok(r.work_id is not None, "Person collaboration relation requires work_id")
            assert r.work_id is not None
            se = require_employee_uuid(r.source_id)
            te = require_employee_uuid(r.target_id)
            _ok(se != te, "Person collaboration relation cannot target same employee")
            d |= {"work_id": _work_id(r.work_id), "source_employee_id": se}
            d |= {"target_employee_id": te}
            d["collaboration_kind"] = cm.CollaborationKind(r.kind)
        session.add(CR(**d))
        session.flush()

    def _upsert_cmt(c: st.CommitmentEdge) -> None:
        cid = _resolve(c.commitment_id)
        wid, eid = _work_id(c.work_id), require_employee_uuid(c.person_id)
        _ok(
            1 <= c.allocation_percent <= 100 and c.end_date >= c.start_date,
            "Invalid commitment allocation or date range",
        )
        row = _by_id(session, CC, oid, cid)
        _ok(
            row is None or row.goal_id == gid,
            "Cross-goal commitment update is forbidden",
        )
        a: dict[str, Any] = {"work_id": wid, "employee_id": eid}
        a |= {
            "role_in_work": c.role_in_work,
            "allocation_percent": c.allocation_percent,
        }
        a |= {"start_date": c.start_date, "end_date": c.end_date}
        a |= {"status": cm.CommitmentStatus.ACTIVE, "source_patch_id": pid}
        a["closed_at"] = None
        row = CC(id=cid, org_id=oid, goal_id=gid, **a) if row is None else row
        for k, val in a.items():
            setattr(row, k, val)
        session.add(row)
        session.flush()

    def _shift_dates(s: date, e: date, days: int, msg: str) -> tuple[date, date]:
        try:
            delta = timedelta(days=days)
            return s + delta, e + delta
        except OverflowError as exc:
            raise PatchInvalid(msg) from exc

    def _shift(raw_wid: str, days: int, shift_c: bool) -> None:
        wid = _work_id(raw_wid)
        if days == 0:
            return
        work = _by_id(session, CW, oid, wid)
        ws, we = _shift_dates(
            work.window_start, work.window_end, days, "Work window shift date overflow"
        )
        work.window_start, work.window_end = ws, we
        session.add(work)
        if shift_c:
            cond = (col(CC.work_id) == wid) & (
                col(CC.status) == cm.CommitmentStatus.ACTIVE
            )
            for cmt in _grows(session, CC, oid, gid, cond):
                cs, ce = _shift_dates(
                    cmt.start_date, cmt.end_date, days, "Commitment shift date overflow"
                )
                cmt.start_date, cmt.end_date, cmt.source_patch_id = cs, ce, pid
                session.add(cmt)
        session.flush()

    def _replace(sids: set[UUID], nw: Any, nr: Any, nc: Any) -> None:
        reattach = _del_works(sids, {_resolve(w.work_id) for w in nw})
        for w in nw:
            _add_work(w)
        if reattach:
            for ch, old_pid in reattach:
                ch.parent_work_id = old_pid
                session.add(ch)
            session.flush()
        for r in nr:
            _add_rel(r)
        for c in nc:
            _upsert_cmt(c)

    meta = extract_patch_meta(patch_row.ops)
    if isinstance(raw_ec := meta.get("expected_commitments"), list):
        for ec in raw_ec:
            if not isinstance(ec, Mapping):
                continue
            cid = _lookup(str(ec["commitment_id"]))
            cmt = _by_id(session, CC, oid, cid) if cid is not None else None
            _ok(
                cmt is not None
                and cmt.goal_id == gid
                and cmt.status.value == ec["status"]
                and cmt.start_date.isoformat() == ec["start_date"]
                and cmt.end_date.isoformat() == ec["end_date"]
                and cmt.allocation_percent == ec["allocation_percent"],
                "Target commitment changed before approval",
            )
    if isinstance(raw_w_chk := meta.get("work_windows"), list):
        for item in raw_w_chk:
            if not isinstance(item, Mapping):
                continue
            if "expected_window_start" in item or "expected_window_end" in item:
                work = _by_id(session, CW, oid, _work_id(str(item["work_id"])))
                _ok(
                    work is not None
                    and (
                        "expected_window_start" not in item
                        or work.window_start.isoformat()
                        == item["expected_window_start"]
                    )
                    and (
                        "expected_window_end" not in item
                        or work.window_end.isoformat() == item["expected_window_end"]
                    ),
                    "Target work window changed before approval",
                )

    for op in patch.ops:
        if isinstance(op, sp.AddWork):
            _add_work(op.work)
        elif isinstance(op, sp.RemoveWork):
            _del_works({_work_id(op.work_id)})
        elif isinstance(op, sp.SplitWork):
            _ok(bool(op.new_works), "SplitWork.new_works must not be empty")
            sid = _work_id(op.source_work_id)
            _replace({sid}, op.new_works, op.new_relations, op.new_commitments)
        elif isinstance(op, sp.MergeWorks):
            sids = op.source_work_ids
            _ok(
                len(sids) >= 2 and len(set(sids)) == len(sids),
                "MergeWorks requires distinct source_work_ids (>= 2)",
            )
            ws = {_work_id(r) for r in sids}
            _replace(ws, (op.merged_work,), op.new_relations, op.new_commitments)
        elif isinstance(op, sp.ShiftWorkWindow):
            _shift(op.work_id, op.delta_days, op.shift_commitments)
        elif isinstance(op, sp.AddRelation):
            _add_rel(op.relation)
        elif isinstance(op, sp.RemoveRelation):
            rid = _lookup(op.relation_id)
            rel = _by_id(session, CR, oid, rid) if rid is not None else None
            if rel is None:
                raise PatchInvalid("Unknown relation edge")
            _ok(rel.goal_id == gid, "Cross-goal relation removal is forbidden")
            session.delete(rel)
            session.flush()
        elif isinstance(op, sp.UpsertCommitment):
            _upsert_cmt(op.commitment)
        elif isinstance(op, sp.RemoveCommitment):
            cid = _lookup(op.commitment_id)
            cmt = _by_id(session, CC, oid, cid) if cid is not None else None
            if cmt is None:
                raise PatchInvalid("Unknown commitment edge")
            _ok(cmt.goal_id == gid, "Cross-goal commitment removal is forbidden")
            cmt.status, cmt.closed_at = cm.CommitmentStatus.CANCELLED, eff_now
            cmt.source_patch_id = pid
            session.add(cmt)
            session.flush()
        elif isinstance(op, sp.InjectRTFeedback):
            ok_rt = op.kind == "work_delay" and op.work_id and op.delay_days is not None
            _ok(
                bool(ok_rt) and (op.delay_days or 0) >= 0,
                f"Unsupported feedback operation: {op.kind}",
            )
            assert op.work_id is not None and op.delay_days is not None
            _shift(op.work_id, op.delay_days, op.shift_commitments)
        else:
            raise PatchInvalid("Unsupported patch operation")
    if isinstance(raw_ts := meta.get("goal_target_start"), str):
        ts = date.fromisoformat(raw_ts)
        _ok(ts <= goal.target_end, "Goal target_start after target_end")
        if ts < goal.target_start:
            goal.target_start = ts
            session.add(goal)
    if isinstance(raw_te := meta.get("goal_target_end"), str):
        te = date.fromisoformat(raw_te)
        _ok(te >= goal.target_start, "Goal target_end before target_start")
        # Never roll back a later committed goal deadline while approving an older patch.
        if te > goal.target_end:
            goal.target_end = te
            session.add(goal)
    if isinstance(raw_w := meta.get("work_windows"), list):
        for item in raw_w:
            if isinstance(item, Mapping):
                work = _by_id(session, CW, oid, _work_id(str(item["work_id"])))
                w_s, w_e = (
                    date.fromisoformat(str(item["window_start"])),
                    date.fromisoformat(str(item["window_end"])),
                )
                _ok(
                    goal.target_start <= w_s <= w_e <= goal.target_end,
                    "Invalid work date window",
                )
                work.window_start, work.window_end = w_s, w_e
                session.add(work)
    if isinstance(raw_aw := meta.get("add_works"), list):
        for item in raw_aw:
            if not isinstance(item, Mapping):
                continue
            wid = _resolve(str(item["id"]))
            if _by_id(session, CW, oid, wid) is not None:
                continue
            w_s = date.fromisoformat(str(item["window_start"]))
            w_e = date.fromisoformat(str(item["window_end"]))
            _ok(
                goal.target_start <= w_s <= w_e <= goal.target_end,
                "Invalid work date window",
            )
            pid_r = item.get("parent_work_id")
            p_id = _work_id(str(pid_r)) if pid_r is not None else None
            if p_id is not None:
                p_row = _by_id(session, CW, oid, p_id)
                _ok(
                    p_row.goal_id == gid
                    and p_row.window_start <= w_s <= w_e <= p_row.window_end,
                    "Invalid work date window",
                )
            raw_pct = item.get("allocation_percent")
            session.add(
                CW(
                    id=wid,
                    org_id=oid,
                    goal_id=gid,
                    title=str(item["title"]),
                    deliverable="",
                    parent_work_id=p_id,
                    window_start=w_s,
                    window_end=w_e,
                    allocation_percent=raw_pct if isinstance(raw_pct, int) else 20,
                    status=cm.WorkStatus.OPEN,
                )
            )
    if isinstance(raw_c := meta.get("cancel_commitments"), list):
        for ci in raw_c:
            cid = _lookup(str(ci["commitment_id"] if isinstance(ci, Mapping) else ci))
            cmt = _by_id(session, CC, oid, cid) if cid is not None else None
            _ok(
                cmt is not None and cmt.goal_id == gid,
                "Invalid commitment cancellation",
            )
            assert cmt is not None
            cmt.status, cmt.closed_at, cmt.source_patch_id = (
                cm.CommitmentStatus.CANCELLED,
                eff_now,
                pid,
            )
            session.add(cmt)
    if meta:
        session.flush()
    return id_map


def confirm_manager_forecasts(
    session: Session,
    org_id: UUID,
    goal: cm.CollabGoal,
    patch_row: cm.CollabPatch,
    live_before: st.WorldGraph,
    live_after: st.WorldGraph,
    patch: sp.GraphPatch,
    actors: Sequence[Principal],
    locked_employees: Mapping[UUID, Employee],
    via: str,
) -> None:
    """Confirm forecast-backed weeks into capacity_week for managed subordinates.

    Must run after apply_patch_to_db flushes inside the same transaction so
    only persisted ACTIVE commitments stamped with patch_row.id trigger confirmation.
    """
    _ = (live_before, patch)
    _ok(
        goal.org_id == org_id and patch_row.org_id == org_id,
        "Tenant mismatch for goal or patch",
    )
    _ok(patch_row.goal_id == goal.id, "Patch does not belong to goal")
    mgrs = [
        a
        for a in actors
        if a.org_id == org_id and a.user_id and a.managed_department_ids
    ]
    if not mgrs:
        return
    CC = cm.CollabCommitment
    rows = session.exec(
        select(col(CC.employee_id), col(CC.start_date), col(CC.end_date)).where(
            CC.org_id == org_id,
            CC.goal_id == goal.id,
            CC.source_patch_id == patch_row.id,
            CC.status == cm.CommitmentStatus.ACTIVE,
        )
    ).all()
    touched: dict[UUID, set[date]] = {}
    for emp_id, start_date, end_date in rows:
        touched.setdefault(emp_id, set()).update(st.iter_weeks(start_date, end_date))

    for emp_id, weeks in sorted(touched.items()):
        # Confirm only for employees actually locked in this transaction.
        emp = locked_employees.get(emp_id)
        if emp is None or emp.org_id != org_id or emp.department_id is None:
            continue
        if emp.employment_status != EmploymentStatus.ACTIVE:
            continue
        mgr = next(
            (
                a
                for a in mgrs
                if a.employee_id != emp_id
                and emp.department_id in a.managed_department_ids
            ),
            None,
        )
        if mgr is None:
            continue
        for ws in sorted(weeks):
            wa = live_after.availability_for_week(str(emp_id), ws)
            if (
                wa is None
                or wa.other_percent is not None
                or wa.forecast_other_percent is None
            ):
                continue
            before_pct = set_week(mgr, session, emp_id, wa.forecast_other_percent, ws)
            d: dict[str, JsonValue] = {
                "goal_id": str(goal.id),
                "patch_id": str(patch_row.id),
                "week_start": ws.isoformat(),
                "before_percent": before_pct,
                "after_percent": wa.forecast_other_percent,
                "forecast_source": wa.source,
                "via": via,
            }
            record_audit(
                session,
                org_id=org_id,
                actor_type=mgr.actor_type,
                actor_id=str(mgr.user_id),
                action="capacity.workload_confirmed_from_forecast",
                target_type="employee",
                target_id=str(emp_id),
                details=d,
            )
