"""Spec-first adversarial and property-based tests for collab Policy Shell."""

import random
from datetime import date
from uuid import UUID, uuid4

import pytest
from sqlmodel import Session

from app.authz.principal import Principal
from app.domains import scheduling_core as sc
from app.domains.audit.models import ActorKind
from app.domains.collab import policy as cp
from app.domains.org import models as om
from app.models import User

VP, AP = cp.VisibilityPolicy, cp.ApprovalPolicy
VM, AM, AR = cp.VisibilityMode, cp.ApprovalMode, cp.ApprovalRole
WS, WE = date(2026, 12, 1), date(2026, 12, 31)
D1, D2, DO = date(2026, 12, 7), date(2026, 12, 18), date(2027, 1, 10)
u = uuid4


class _Dummy:
    """Guardrail session for pure no-DB unit tests."""


def _p(o: UUID, eid: UUID | None = None, **kw: object) -> Principal:
    uid, adm, d = kw.get("uid") or u(), bool(kw.get("adm")), kw.get("d", frozenset())
    return Principal(ActorKind.USER, o, uid, eid, adm, d)  # type: ignore[arg-type]


def _c(
    o: UUID,
    d: UUID | None,
    nm: str,
    src: tuple[str, ...] | None = None,
    eid: UUID | None = None,
) -> cp.CandidatePersonInput:
    return cp.CandidatePersonInput(
        employee_id=eid or u(),
        employee_org_id=o,
        employee_department_id=d,
        display_name=nm,
        matched_capabilities=("be",),
        weekly_loads=((D1, 40),),
        independent_sources=src,
    )


def _g(
    eids: tuple[UUID, ...],
    comms: tuple[sc.CommitmentEdge, ...] = (),
    works: tuple[sc.WorkNode, ...] | None = None,
) -> sc.WorldGraph:
    gid, wid = str(u()), str(u())
    ws = works or (sc.WorkNode(wid, gid, "W", "D", D1, D2),)
    ps = tuple(sc.PersonNode(str(e)) for e in eids)
    return sc.WorldGraph(ps, (sc.GoalNode(gid, "G", WS, WE),), ws, commitments=comms)


def _cp(eid: UUID, wid: str, s: date = D1, e: date = D2) -> sc.GraphPatch:
    return sc.GraphPatch(
        (sc.UpsertCommitment(sc.CommitmentEdge(str(u()), str(eid), wid, 30, s, e)),)
    )


def _pj(
    v: Principal, o: UUID, m: VM | str, cs: list[cp.CandidatePersonInput], **kw: object
) -> cp.FeasibilityProjection:
    return VP.project_feasibility_for_viewer(
        v,
        org_id=o,
        mode=m,
        conclusion="can_do",
        candidates=cs,
        schedule_phases=kw.get("ph", ()),
        is_authorized_global_planner=bool(kw.get("gp")),
        independent_source_count=kw.get("src"),  # type: ignore[arg-type]
    )


def _pl(
    db: Session,
    o: UUID,
    m: AM | str,
    pr: Principal,
    ow: UUID,
    g: sc.WorldGraph,
    p: sc.GraphPatch,
    em: dict[UUID, UUID] | None = None,
) -> cp.ApprovalPlan:
    return AP.resolve_required_approvals(
        db,
        org_id=o,
        mode=m,
        proposer=pr,
        goal_owner_user_id=ow,
        goal_window=(WS, WE),
        graph=g,
        patch=p,
        employee_user_map=em,
    )


def _vf(db: Session, a: Principal, r: cp.RequiredApproval, o: UUID, pu: UUID) -> None:
    AP.verify_approver(db, a, r, org_id=o, proposed_by_user_id=pu)


def _rd(v: Principal, eid: UUID, rs: str, m: VM) -> cp.RedactedApprovalDecision:
    return VP.redact_rejection_for_viewer(
        v,
        subject_employee_id=eid,
        approval_role="self_consent",
        decision="rejected",
        reason=rs,
        mode=m,
    )


def _cv(p: Principal, m: VM, eo: UUID, eid: UUID, d: UUID) -> bool:
    return VP.can_view_person_detail(
        p, mode=m, employee_org_id=eo, employee_id=eid, employee_department_id=d
    )


@pytest.mark.unit
def test_p1_p2_p3_p4_visibility_and_small_sample_withheld() -> None:
    oa, ob, da, db_ = u(), u(), u(), u()
    ca = _c(oa, da, "部门A", ("sa",))
    cb1, cb2 = _c(oa, db_, "张敏", ("sb1",)), _c(oa, db_, "李雷", ("sb2",))
    ph = [cp.SchedulePhase(start_date=D1, end_date=D2, label="Phase 1")]
    init, mgr_a = _p(oa, u()), _p(oa, u(), d=frozenset({da}))
    adm, gp, b_adm = _p(oa, adm=True), _p(oa, u()), _p(ob, adm=True)

    p1 = _pj(init, oa, VM.DEPARTMENT_SCOPED, [cb1, cb2], ph=ph)
    raw = p1.model_dump_json()
    assert not p1.withheld and p1.conclusion == "can_do"
    assert (p1.schedule_phases, p1.visible_people, p1.matched_count) == (
        tuple(ph),
        (),
        None,
    )
    leaks = ("张敏", "李雷", str(cb1.employee_id), str(cb2.employee_id), "40")
    assert all(s not in raw for s in leaks)

    s1 = [_c(oa, db_, "甲", ("x",)), _c(oa, db_, "乙", ("x",))]
    for cs, src in (([cb1], None), (s1, None), ([cb1, cb2], 1)):
        p2 = _pj(init, oa, "department_scoped", cs, ph=ph, src=src)
        assert (p2.withheld, p2.conclusion, p2.schedule_phases, p2.matched_count) == (
            True,
            None,
            (),
            None,
        )

    p3m = _pj(mgr_a, oa, VM.DEPARTMENT_SCOPED, [ca, cb1, cb2])
    assert [p.employee_id for p in p3m.visible_people] == [ca.employee_id]
    assert p3m.matched_count is None and p3m.has_redacted_cross_department
    for priv, is_gp in ((adm, False), (gp, True)):
        p3f = _pj(priv, oa, VM.DEPARTMENT_SCOPED, [ca, cb1, cb2], gp=is_gp)
        assert (len(p3f.visible_people), p3f.matched_count, p3f.withheld) == (
            3,
            3,
            False,
        )

    cb = _c(ob, u(), "跨租户李工")
    assert _cv(init, VM.OPEN, oa, ca.employee_id, da)
    assert not _cv(b_adm, VM.OPEN, oa, ca.employee_id, da)
    assert [p.employee_id for p in _pj(init, oa, "open", [ca, cb]).visible_people] == [
        ca.employee_id
    ]
    with pytest.raises(cp.CollabForbidden):
        _pj(b_adm, oa, VM.OPEN, [ca])


@pytest.mark.unit
@pytest.mark.parametrize("mode", [VM.OPEN, VM.DEPARTMENT_SCOPED])
def test_p5_employee_rejection_reason_privacy_redline(mode: VM) -> None:
    oa, de, ee, rs = u(), u(), u(), "个人健康原因不便出差"
    own = _rd(_p(oa, ee), ee, rs, mode)
    assert own.decision == "rejected" and own.reason == rs and not own.is_redacted
    for oth in (
        _p(oa, u()),
        _p(oa, u(), d=frozenset({de})),
        _p(oa, adm=True),
        Principal.system_worker(oa),
    ):
        red = _rd(oth, ee, rs, mode)
        assert red.decision == "not_reached" and red.reason is None and red.is_redacted


@pytest.mark.unit
def test_p6_p9_direct_consent_anti_self_approval_and_cross_tenant() -> None:
    oa, ob, ee, uid_e, up, uo = u(), u(), u(), u(), u(), u()
    pe, pp, po = _p(oa, ee, uid=uid_e), _p(oa, u(), uid=up), _p(oa, uid=uo)
    b_adm, p3 = _p(ob, adm=True), _p(oa, u())
    g = _g((ee,))
    pt, ds = _cp(ee, g.works[0].work_id), _Dummy()
    sess: Session = ds  # type: ignore[assignment]

    sp = _pl(sess, oa, AM.DIRECT_CONSENT, pe, uo, g, pt, {ee: uid_e})
    assert not sp.can_direct_commit
    req_e = next(r for r in sp.required_approvals if r.approval_role == AR.SELF_CONSENT)
    with pytest.raises(cp.SelfApprovalForbidden):
        _vf(sess, pe, req_e, oa, uid_e)

    op = _pl(sess, oa, "direct_consent", pp, uo, g, pt, {ee: uid_e})
    r_o = next(r for r in op.required_approvals if r.approval_role == AR.GOAL_OWNER)
    r_s = next(r for r in op.required_approvals if r.approval_role == AR.SELF_CONSENT)
    _vf(sess, pe, r_s, oa, up)
    _vf(sess, po, r_o, oa, up)
    with pytest.raises(cp.SelfApprovalForbidden):
        _vf(sess, pp, r_s, oa, up)
    req_m = cp.RequiredApproval(AR.MANAGER_OF_PERSON, ee, frozenset({uo}))
    for bad, req in ((p3, r_s), (p3, r_o), (b_adm, r_o), (b_adm, r_s), (b_adm, req_m)):
        with pytest.raises(cp.CollabForbidden):
            _vf(sess, bad, req, oa, up)


@pytest.mark.unit
def test_p10_extract_touched_employee_ids_all_ops() -> None:
    eids = tuple(u() for _ in range(5))
    gid, wids = str(u()), tuple(str(u()) for _ in range(4))
    ws = tuple(sc.WorkNode(w, gid, w, "D", D1, D2) for w in wids)
    ce = sc.CommitmentEdge
    cs = tuple(ce(f"c{i}", str(eids[i]), wids[i], 20, D1, D2) for i in range(3))
    wn = sc.WorkNode(str(u()), gid, "N", "D", D1, D2)
    c4 = ce("c4", str(eids[3]), wn.work_id, 25, D1, D2)
    rt = sc.InjectRTFeedback("leave", str(eids[4]), None, D1, 20)
    ops = (
        sc.RemoveWork(wids[0]),
        sc.RemoveCommitment("c1"),
        sc.ShiftWorkWindow(wids[2], 3),
        sc.SplitWork(wids[1], (wn,), new_commitments=(c4,)),
        rt,
    )
    got = AP.extract_touched_employee_ids(_g(eids, cs, ws), sc.GraphPatch(ops))
    assert got == frozenset(eids)


def _seed(
    db: Session, org: UUID, nm: str, dept: UUID, mgr_d: UUID | None = None
) -> tuple[UUID, UUID, Principal]:
    em = f"{nm}-{u().hex[:8]}@org.test"
    usr = User(username=em, email=em, hashed_password="x")
    emp = om.Employee(org_id=org, department_id=dept, display_name=nm, work_email=em)
    db.add_all([usr, emp])
    db.flush()
    mem = om.OrgMembership(org_id=org, user_id=usr.id, employee_id=emp.id)
    db.add(mem)
    db.flush()
    if mgr_d is not None:
        db.add(
            om.RoleGrant(
                org_id=org,
                membership_id=mem.id,
                role=om.Role.DEPT_MANAGER,
                department_id=mgr_d,
            )
        )
        db.flush()
    ds = frozenset({mgr_d}) if mgr_d else frozenset()
    return usr.id, emp.id, Principal(ActorKind.USER, org, usr.id, emp.id, False, ds)


def test_p7_p8_manager_routed_with_real_org_hierarchy(db: Session) -> None:
    oid, pid = u(), u()
    org = om.Organization(id=oid, slug=f"collab-{u().hex[:6]}", name="Collab Org")
    db.add(org)
    db.flush()
    db.add(om.Department(id=pid, org_id=oid, name="中心"))
    db.flush()
    da, db_ = [
        om.Department(org_id=oid, name=n, parent_department_id=pid) for n in ("A", "B")
    ]
    db.add_all([da, db_])
    db.flush()

    ud, ed, pd = _seed(db, oid, "Dir", pid, pid)
    um, em, pm = _seed(db, oid, "MgrA", da.id, da.id)
    _, es, _ = _seed(db, oid, "SubA", da.id)
    umb, _, pmb = _seed(db, oid, "MgrB", db_.id, db_.id)
    _, et, _ = _seed(db, oid, "TargetB", db_.id)
    db.add(om.ReportingLine(org_id=oid, employee_id=em, manager_employee_id=ed))
    db.commit()

    g = _g((em, es, et))
    wid = g.works[0].work_id

    ps = _pl(db, org.id, AM.MANAGER_ROUTED, pm, um, g, _cp(em, wid))
    assert not ps.can_direct_commit
    rm = next(
        r for r in ps.required_approvals if r.approval_role == AR.MANAGER_OF_PERSON
    )
    assert ud in (rm.eligible_user_ids | rm.delegated_user_ids)
    with pytest.raises(cp.SelfApprovalForbidden):
        _vf(db, pm, rm, org.id, um)
    _vf(db, pd, rm, org.id, um)

    pi = _pl(db, org.id, AM.MANAGER_ROUTED, pm, um, g, _cp(es, wid))
    assert pi.can_direct_commit and pi.required_approvals == ()
    po = _pl(db, org.id, AM.MANAGER_ROUTED, pm, um, g, _cp(es, wid, D1, DO))
    assert (
        not po.can_direct_commit and not po.within_goal_window and po.required_approvals
    )

    px = _pl(db, org.id, AM.MANAGER_ROUTED, pm, um, g, _cp(et, wid))
    assert not px.can_direct_commit
    t_reqs = [r for r in px.required_approvals if r.subject_employee_id == et]
    assert {r.approval_role for r in t_reqs} == {AR.MANAGER_OF_PERSON, AR.SELF_CONSENT}
    rt = next(r for r in t_reqs if r.approval_role == AR.MANAGER_OF_PERSON)
    assert umb in rt.eligible_user_ids
    _vf(db, pmb, rt, org.id, um)
    with pytest.raises(cp.CollabForbidden):
        _vf(db, pm, rt, org.id, um)


@pytest.mark.unit
def test_property_20_randomized_policy_invariants() -> None:
    rng, sess = random.Random(20261129), _Dummy()
    ds: Session = sess  # type: ignore[assignment]
    for _ in range(20):
        oa, ob, d1, d2 = u(), u(), u(), u()
        eids = [u() for _ in range(4)]
        uids = {e: u() for e in eids}
        vis = rng.choice((VM.OPEN, VM.DEPARTMENT_SCOPED))
        role = rng.choice(("admin", "global_planner", "mgr_d1", "emp", "cross_tenant"))
        vo = ob if role == "cross_tenant" else oa
        depts = frozenset({d1}) if role == "mgr_d1" else frozenset()
        vw = _p(vo, eids[0], uid=uids[eids[0]], adm=(role == "admin"), d=depts)
        cs = [
            _c(oa, d1 if i < 2 else d2, f"员工-{i}", (f"s-{i}",), eids[i])
            for i in range(rng.randint(1, 4))
        ]
        if role == "cross_tenant":
            with pytest.raises(cp.CollabForbidden):
                _pj(vw, oa, vis, cs)
        else:
            pj = _pj(vw, oa, vis, cs, gp=(role == "global_planner"))
            vids, raw = {p.employee_id for p in pj.visible_people}, pj.model_dump_json()
            assert all(
                c.display_name not in raw for c in cs if c.employee_id not in vids
            )
            assert not pj.has_redacted_cross_department or pj.matched_count is None
        red = _rd(vw, eids[1], "隐私理由", vis)
        assert red.reason is None and red.decision == "not_reached"
        tgt, g = eids[0], _g((eids[0],))
        pr, pt = _p(oa, tgt, uid=uids[tgt]), _cp(tgt, g.works[0].work_id)
        pl = _pl(ds, oa, AM.DIRECT_CONSENT, pr, uids[eids[1]], g, pt, uids)
        assert not pl.can_direct_commit
        for req in pl.required_approvals:
            with pytest.raises((cp.SelfApprovalForbidden, cp.CollabForbidden)):
                _vf(ds, pr, req, oa, uids[tgt])
