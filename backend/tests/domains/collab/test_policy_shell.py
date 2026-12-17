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


P, U, CPI, FP = Principal, UUID, cp.CandidatePersonInput, cp.FeasibilityProjection
SP, RA, APL = cp.SchedulePhase, cp.RequiredApproval, cp.ApprovalPlan
RG, RL, OM, Emp = om.RoleGrant, om.ReportingLine, om.OrgMembership, om.Employee


class _Dummy:
    """Guardrail session for pure no-DB unit tests."""


def _p(o: U, eid: U | None = None, **kw: object) -> P:
    uid, adm, d = kw.get("uid") or u(), bool(kw.get("adm")), kw.get("d", frozenset())
    return P(ActorKind.USER, o, uid, eid, adm, d)  # type: ignore[arg-type]


def _c(
    o: U, d: U | None, nm: str, src: tuple[str, ...] | None = None, eid: U | None = None
) -> CPI:
    return CPI(
        employee_id=eid or u(),
        employee_org_id=o,
        employee_department_id=d,
        display_name=nm,
        matched_capabilities=("be",),
        weekly_loads=((D1, 40),),
        independent_sources=src,
    )


def _g(
    es: tuple[U, ...],
    cs: tuple[sc.CommitmentEdge, ...] = (),
    rs: tuple[sc.RelationEdge, ...] = (),
    ws: tuple[sc.WorkNode, ...] | None = None,
) -> sc.WorldGraph:
    gid = str(u())
    wn = ws or (sc.WorkNode(str(u()), gid, "W", "D", D1, D2),)
    ps = tuple(sc.PersonNode(str(e)) for e in es)
    return sc.WorldGraph(ps, (sc.GoalNode(gid, "G", WS, WE),), wn, rs, cs)


def _cp(eid: U, wid: str, s: date = D1, e: date = D2) -> sc.GraphPatch:
    ce = sc.CommitmentEdge(str(u()), str(eid), wid, 30, s, e)
    return sc.GraphPatch((sc.UpsertCommitment(ce),))


def _pj(
    v: P, o: U, m: VM | str, cs: list[CPI], ph: tuple[SP, ...] = (), gp: bool = False
) -> FP:
    return VP.project_feasibility_for_viewer(
        v,
        org_id=o,
        mode=m,
        conclusion="can_do",
        schedule_phases=ph,
        candidates=cs,
        is_authorized_global_planner=gp,
    )


def _pl(
    db: Session,
    o: U,
    m: AM | str,
    pr: P,
    ow: U,
    g: sc.WorldGraph,
    p: sc.GraphPatch,
    em: dict[U, U] | None = None,
    win: tuple[date, date] = (WS, WE),
) -> APL:
    return AP.resolve_required_approvals(
        db,
        org_id=o,
        mode=m,
        proposer=pr,
        goal_owner_user_id=ow,
        goal_window=win,
        graph=g,
        patch=p,
        employee_user_map=em,
    )


def _vf(db: Session, a: P, r: RA, o: U, pu: U) -> None:
    AP.verify_approver(db, a, r, org_id=o, proposed_by_user_id=pu)


def _rd(v: P, eid: U, m: VM, rs: str = "隐私理由") -> cp.RedactedApprovalDecision:
    fn = VP.redact_rejection_for_viewer
    return fn(
        v,
        subject_employee_id=eid,
        approval_role="self_consent",
        decision="rejected",
        reason=rs,
        mode=m,
    )


def _cv(p: P, o: U, eid: U, d: U) -> bool:
    fn = VP.can_view_person_detail
    return fn(
        p, mode=VM.OPEN, employee_org_id=o, employee_id=eid, employee_department_id=d
    )


@pytest.mark.unit
def test_p1_p2_p3_p4_visibility_and_small_sample_withheld() -> None:
    oa, ob, da, db_ = u(), u(), u(), u()
    ca = _c(oa, da, "部门A", ("sa",))
    cb1, cb2 = _c(oa, db_, "张敏", ("sb1",)), _c(oa, db_, "李雷", ("sb2",))
    ph = (cp.SchedulePhase(start_date=D1, end_date=D2, label="Phase 1"),)
    init, mgr_a = _p(oa, u()), _p(oa, u(), d=frozenset({da}))
    adm, gp, b_adm = _p(oa, adm=True), _p(oa, u()), _p(ob, adm=True)

    p1 = _pj(init, oa, VM.DEPARTMENT_SCOPED, [cb1, cb2], ph)
    raw = p1.model_dump_json()
    assert not p1.withheld and p1.conclusion == "can_do"
    assert (p1.schedule_phases, p1.visible_people, p1.matched_count) == (ph, (), None)
    leaks = ("张敏", "李雷", str(cb1.employee_id), str(cb2.employee_id), "40")
    assert all(x not in raw for x in leaks)

    dup = u()
    for cs in (
        [cb1],
        [_c(oa, db_, "无1"), _c(oa, db_, "无2")],
        [_c(oa, db_, "空1", ()), _c(oa, db_, "空2", ("", " "))],
        [_c(oa, db_, "同1", ("s1",), dup), _c(oa, db_, "同2", ("s2",), dup)],
        [_c(oa, db_, "单源", ("s1",)), _c(oa, db_, "缺源")],
        [_c(oa, db_, "甲", ("x",)), _c(oa, db_, "乙", ("x",))],
    ):
        p2 = _pj(init, oa, "department_scoped", cs, ph)
        assert p2.withheld and p2.conclusion is None
        assert not p2.schedule_phases and p2.matched_count is None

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
    assert _cv(init, oa, ca.employee_id, da) and not _cv(b_adm, oa, ca.employee_id, da)
    assert [p.employee_id for p in _pj(init, oa, "open", [ca, cb]).visible_people] == [
        ca.employee_id
    ]
    with pytest.raises(cp.CollabForbidden):
        _pj(b_adm, oa, VM.OPEN, [ca])


@pytest.mark.unit
@pytest.mark.parametrize("mode", [VM.OPEN, VM.DEPARTMENT_SCOPED])
def test_p5_employee_rejection_reason_privacy_redline(mode: VM) -> None:
    oa, de, ee, rs = u(), u(), u(), "个人健康原因不便出差"
    own = _rd(_p(oa, ee), ee, mode, rs)
    assert own.decision == "rejected" and own.reason == rs and not own.is_redacted
    for oth in (
        _p(oa, u()),
        _p(oa, u(), d=frozenset({de})),
        _p(oa, adm=True),
        P.system_worker(oa),
    ):
        red = _rd(oth, ee, mode, rs)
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
    assert [r.approval_role for r in sp.required_approvals] == [AR.GOAL_OWNER]
    with pytest.raises(cp.SelfApprovalForbidden):
        _vf(sess, pe, sp.required_approvals[0], oa, uid_e)
    _vf(sess, po, sp.required_approvals[0], oa, uid_e)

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


def _wn(wid: str, gid: str, e: date = D2) -> sc.WorkNode:
    return sc.WorkNode(wid, gid, wid, "D", D1, e)


def _ce(cid: str, eid: str | U, wid: str, e: date = D2) -> sc.CommitmentEdge:
    return sc.CommitmentEdge(cid, str(eid), wid, 20, D1, e)


def _wd(r: str, s: str, t: str) -> sc.RelationEdge:
    return sc.RelationEdge(r, "work_dependency", s, t, "finish_to_start")


def _pc(r: str, s: str | U, t: str | U, w: str) -> sc.RelationEdge:
    return sc.RelationEdge(r, "person_collaboration", str(s), str(t), "co_create", w)


@pytest.mark.unit
def test_p10_extract_touched_employee_ids_all_ops() -> None:
    es, gid, wids = (
        tuple(u() for _ in range(9)),
        str(u()),
        tuple(str(u()) for _ in range(6)),
    )
    gp = sc.GraphPatch
    ws = tuple(_wn(wid, gid) for wid in wids)
    cs = tuple(_ce(f"c{i}", es[i], wids[i]) for i in range(3))
    rs = (
        _wd("r0", wids[0], wids[1]),
        _pc("r1", es[5], es[6], wids[3]),
        _pc("r2", es[7], es[8], wids[4]),
    )
    wa, wb = _wn(str(u()), gid), _wn(str(u()), gid)
    r_wd, r_pc = _wd("r_awd", wids[2], wa.work_id), _pc("r_apc", es[3], es[4], wids[2])
    c4, rt = (
        _ce("c4", es[3], wa.work_id),
        sc.InjectRTFeedback("leave", str(es[4]), None, D1, 20),
    )
    g0, ext = _g(es, cs, rs, ws), AP.extract_touched_employee_ids
    assert ext(g0, gp((sc.AddRelation(r_wd), sc.RemoveRelation("r0")))) == frozenset()
    assert ext(g0, gp((sc.AddRelation(r_pc),))) == frozenset({es[3], es[4]})
    ops = (
        sc.RemoveWork(wids[4]),
        sc.RemoveCommitment("c1"),
        sc.RemoveRelation("r1"),
        sc.ShiftWorkWindow(wids[2], 3),
        sc.SplitWork(wids[1], (wa,), (r_pc,), (c4,)),
        sc.MergeWorks((wids[0], wids[5]), wb, (r_wd,), ()),
        rt,
    )
    assert ext(g0, gp(ops)) == frozenset(es)


@pytest.mark.unit
def test_p8_window_bounds_all_ops_and_fail_closed() -> None:
    oa, e1, u1, ow, gid = u(), u(), u(), u(), str(u())
    pr, ds, gp = _p(oa, u()), _Dummy(), sc.GraphPatch
    g = _g(
        (e1,),
        (_ce("ci", e1, "wi"), _ce("co", e1, "wo", DO)),
        ws=(_wn("wi", gid), _wn("wo", gid, DO)),
    )
    bads = (
        sc.RemoveCommitment("co"),
        sc.RemoveWork("wo"),
        sc.UpsertCommitment(_ce("co", e1, "wi")),
        sc.UpsertCommitment(_ce("cl", e1, "wo")),
        sc.ShiftWorkWindow("wi", 20),
        sc.ShiftWorkWindow("wo", -15),
        sc.InjectRTFeedback("work_delay", None, "wi", delay_days=20),
        sc.InjectRTFeedback("leave", str(e1), None, DO, 20),
        sc.RemoveCommitment("missing"),
        sc.RemoveWork("missing"),
        sc.RemoveRelation("missing"),
        sc.UpsertCommitment(_ce("cm", e1, "missing")),
    )
    for op in bads:
        pl = _pl(ds, oa, AM.DIRECT_CONSENT, pr, ow, g, gp((op,)), {e1: u1})  # type: ignore[arg-type]
        assert not pl.within_goal_window and not pl.can_direct_commit

    # Valid-graph L0-aligned cascade & week_start regressions
    p_n = sc.PersonNode(str(e1), weekly_availability=(sc.WeeklyAvailability(D1, 100),))
    w_in, w_out = _wn("w_in", gid), _wn("w_out", gid, DO)
    w_ci = sc.WorkNode("w_ci", gid, "ci", "D", D1, D2, parent_work_id="w_in")
    w_co = sc.WorkNode("w_co", gid, "co", "D", D1, DO, parent_work_id="w_in")
    g_dep = sc.WorldGraph(
        (p_n,),
        (sc.GoalNode(gid, "G", WS, WE),),
        (w_in, w_out),
        (_wd("rd", "w_in", "w_out"),),
    )
    g_co = sc.WorldGraph((p_n,), (sc.GoalNode(gid, "G", WS, WE),), (w_in, w_co))
    g_ci = sc.WorldGraph((p_n,), (sc.GoalNode(gid, "G", WS, WE),), (w_in, w_ci))
    rm_in = gp((sc.RemoveWork("w_in"),))
    for g_bad in (g_dep, g_co):
        sc.apply_patch(g_bad, rm_in)
        pl = _pl(ds, oa, AM.DIRECT_CONSENT, pr, ow, g_bad, rm_in, {e1: u1})  # type: ignore[arg-type]
        assert not pl.within_goal_window and not pl.can_direct_commit
    sc.apply_patch(g_ci, rm_in)
    assert _pl(
        ds, oa, AM.DIRECT_CONSENT, pr, ow, g_ci, rm_in, {e1: u1}
    ).within_goal_window  # type: ignore[arg-type]

    mid = date(2026, 12, 9)  # Wed -> normalized week [Dec 7, Dec 13]
    pt_lv = gp((sc.InjectRTFeedback("leave", str(e1), None, mid, 20),))
    pt_lc = gp(
        (sc.InjectRTFeedback("load_change", str(e1), None, mid, other_percent=20),)
    )
    sc.apply_patch(g_ci, pt_lv)
    sc.apply_patch(g_ci, pt_lc)
    pl_out = _pl(
        ds,
        oa,
        AM.DIRECT_CONSENT,
        pr,
        ow,
        g_ci,
        pt_lv,
        {e1: u1},
        win=(mid, date(2026, 12, 20)),
    )  # type: ignore[arg-type]
    assert not pl_out.within_goal_window and not pl_out.can_direct_commit
    pl_wk = _pl(
        ds,
        oa,
        AM.DIRECT_CONSENT,
        pr,
        ow,
        g_ci,
        pt_lc,
        {e1: u1},
        win=(D1, date(2026, 12, 13)),
    )  # type: ignore[arg-type]
    assert pl_wk.within_goal_window


def _seed(
    db: Session, org: U, nm: str, dept: U, role: om.Role | None = None
) -> tuple[U, U, P]:
    em = f"{nm}-{u().hex[:8]}@org.test"
    usr, emp = (
        User(username=em, email=em, hashed_password="x"),
        Emp(org_id=org, department_id=dept, display_name=nm, work_email=em),
    )
    db.add_all([usr, emp])
    db.flush()
    mem = OM(org_id=org, user_id=usr.id, employee_id=emp.id)
    db.add(mem)
    db.flush()
    if role is not None:
        db.add(
            RG(
                org_id=org,
                membership_id=mem.id,
                role=role,
                department_id=dept if role == om.Role.DEPT_MANAGER else None,
            )
        )
    db.flush()
    ds = frozenset({dept}) if role == om.Role.DEPT_MANAGER else frozenset()
    return (
        usr.id,
        emp.id,
        P(ActorKind.USER, org, usr.id, emp.id, role == om.Role.ORG_ADMIN, ds),
    )


def test_p7_p8_manager_routed_with_real_org_hierarchy(db: Session) -> None:
    oid, pid = u(), u()
    db.add(om.Organization(id=oid, slug=f"collab-{u().hex[:6]}", name="Collab"))
    db.flush()
    db.add(om.Department(id=pid, org_id=oid, name="中心"))
    db.flush()
    da, db_ = [
        om.Department(org_id=oid, name=n, parent_department_id=pid) for n in ("A", "B")
    ]
    dc = om.Department(org_id=oid, name="C")
    db.add_all([da, db_, dc])
    db.flush()
    ud, ed, pd = _seed(db, oid, "Dir", pid, om.Role.DEPT_MANAGER)
    um, em, pm = _seed(db, oid, "MgrA", da.id, om.Role.DEPT_MANAGER)
    udel, edel, pdel = _seed(db, oid, "DelA", da.id)
    _, es, pe = _seed(db, oid, "SubA", da.id)
    umb, _, pmb = _seed(db, oid, "MgrB", db_.id, om.Role.DEPT_MANAGER)
    _, et, _ = _seed(db, oid, "TargetB", db_.id)
    _, ec, _ = _seed(db, oid, "SubC", dc.id)
    uadm, _, padm = _seed(db, oid, "OrgAdm", dc.id, om.Role.ORG_ADMIN)
    db.add_all(
        [
            RL(org_id=oid, employee_id=em, manager_employee_id=ed),
            RL(org_id=oid, employee_id=ed, manager_employee_id=edel),
        ]
    )
    db.commit()
    g, both = _g((em, es, et, ec)), {AR.MANAGER_OF_PERSON, AR.SELF_CONSENT}
    wid = g.works[0].work_id

    def mr(p: APL, eid: U | None = None) -> RA:
        return next(
            r
            for r in p.required_approvals
            if r.approval_role == AR.MANAGER_OF_PERSON
            and (eid is None or r.subject_employee_id == eid)
        )

    def chk_req(p: APL, eid: U | None = None) -> None:
        assert (
            not p.can_direct_commit
            and {
                r.approval_role
                for r in p.required_approvals
                if eid is None or r.subject_employee_id == eid
            }
            == both
        )

    ps = _pl(db, oid, AM.MANAGER_ROUTED, pm, um, g, _cp(em, wid))
    assert not ps.can_direct_commit and ud in (
        mr(ps).eligible_user_ids | mr(ps).delegated_user_ids
    )
    with pytest.raises(cp.SelfApprovalForbidden):
        _vf(db, pm, mr(ps), oid, um)
    _vf(db, pd, mr(ps), oid, um)
    # NERE-1999 (Option A): manager proposing for direct subordinate still requires SELF_CONSENT (no all_mgr shortcut).
    p_sub = _pl(db, oid, AM.MANAGER_ROUTED, pm, um, g, _cp(es, wid))
    assert not p_sub.can_direct_commit
    assert [
        (r.approval_role, r.subject_employee_id) for r in p_sub.required_approvals
    ] == [(AR.SELF_CONSENT, es)]
    _vf(db, pe, p_sub.required_approvals[0], oid, um)
    with pytest.raises(cp.SelfApprovalForbidden):
        _vf(db, pm, p_sub.required_approvals[0], oid, um)
    # Non-goal-owner manager proposing for subordinate requires GOAL_OWNER + SELF_CONSENT only.
    p_non_own = _pl(db, oid, AM.MANAGER_ROUTED, pm, ud, g, _cp(es, wid))
    assert not p_non_own.can_direct_commit
    assert {
        (r.approval_role, r.subject_employee_id) for r in p_non_own.required_approvals
    } == {(AR.GOAL_OWNER, None), (AR.SELF_CONSENT, es)}
    po = _pl(db, oid, AM.MANAGER_ROUTED, pm, um, g, _cp(es, wid, D1, DO))
    assert not po.can_direct_commit and not po.within_goal_window
    assert [
        (r.approval_role, r.subject_employee_id) for r in po.required_approvals
    ] == [(AR.SELF_CONSENT, es)]
    chk_req(_pl(db, oid, AM.MANAGER_ROUTED, pdel, udel, g, _cp(es, wid)))
    p_oth = _pl(db, oid, AM.MANAGER_ROUTED, pe, um, g, _cp(es, wid))
    assert pe.user_id is not None
    _vf(db, pdel, mr(p_oth), oid, pe.user_id)
    chk_req(_pl(db, oid, AM.MANAGER_ROUTED, padm, uadm, g, _cp(ec, wid)))
    px = _pl(db, oid, AM.MANAGER_ROUTED, pm, um, g, _cp(et, wid))
    rt = mr(px, et)
    chk_req(px, et)
    assert umb in rt.eligible_user_ids
    _vf(db, pmb, rt, oid, um)
    with pytest.raises(cp.CollabForbidden):
        _vf(db, pm, rt, oid, um)


@pytest.mark.unit
def test_property_20_randomized_policy_invariants() -> None:
    rng, sess = random.Random(20261129), _Dummy()
    ds: Session = sess  # type: ignore[assignment]
    for _ in range(20):
        oa, ob, d1, d2 = u(), u(), u(), u()
        es = [u() for _ in range(4)]
        uids = {e: u() for e in es}
        vis = rng.choice((VM.OPEN, VM.DEPARTMENT_SCOPED))
        role = rng.choice(("admin", "global_planner", "mgr_d1", "emp", "cross_tenant"))
        vo = ob if role == "cross_tenant" else oa
        depts = frozenset({d1}) if role == "mgr_d1" else frozenset()
        vw = _p(vo, es[0], uid=uids[es[0]], adm=(role == "admin"), d=depts)
        cs = [
            _c(oa, d1 if i < 2 else d2, f"员工-{i}", (f"s-{i}",), es[i])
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
        red = _rd(vw, es[1], vis)
        assert red.reason is None and red.decision == "not_reached"
        tgt, g = es[0], _g((es[0],))
        pr, pt = _p(oa, tgt, uid=uids[tgt]), _cp(tgt, g.works[0].work_id)
        pl = _pl(ds, oa, AM.DIRECT_CONSENT, pr, uids[es[1]], g, pt, uids)
        assert not pl.can_direct_commit
        for req in pl.required_approvals:
            with pytest.raises((cp.SelfApprovalForbidden, cp.CollabForbidden)):
                _vf(ds, pr, req, oa, uids[tgt])


@pytest.mark.unit
def test_cb2_cb5_n1_direct_consent_zero_person_and_date_overflow() -> None:
    oa, e1, e2, u1, u2, uo = u(), u(), u(), u(), u(), u()
    p1, po, ds = _p(oa, e1, uid=u1), _p(oa, u(), uid=uo), _Dummy()
    sess: Session = ds  # type: ignore[assignment]
    g = _g((e1, e2))
    wid = g.works[0].work_id

    # CB2: direct_consent touching self + peer produces GOAL_OWNER + SELF_CONSENT(peer) only
    both = sc.GraphPatch(
        ops=(
            sc.UpsertCommitment(_ce("c1", e1, wid)),
            sc.UpsertCommitment(_ce("c2", e2, wid)),
        )
    )
    pl = _pl(sess, oa, AM.DIRECT_CONSENT, p1, uo, g, both, {e1: u1, e2: u2})
    assert not pl.can_direct_commit
    assert {
        (r.approval_role, r.subject_employee_id) for r in pl.required_approvals
    } == {
        (AR.GOAL_OWNER, None),
        (AR.SELF_CONSENT, e2),
    }

    # CB5: zero-person out-of-window patch allows owner direct commit; non-owner needs GOAL_OWNER
    out_w = sc.WorkNode(str(u()), g.goals[0].goal_id, "Out", "D", D1, DO)
    out_patch = sc.GraphPatch(ops=(sc.AddWork(out_w),))
    for mode in (AM.DIRECT_CONSENT, AM.MANAGER_ROUTED):
        own_pl = _pl(sess, oa, mode, po, uo, g, out_patch, {})
        assert (
            own_pl.can_direct_commit
            and not own_pl.within_goal_window
            and not own_pl.required_approvals
        )
        other_pl = _pl(sess, oa, mode, p1, uo, g, out_patch, {})
        assert (
            not other_pl.can_direct_commit
            and not other_pl.within_goal_window
            and [r.approval_role for r in other_pl.required_approvals]
            == [AR.GOAL_OWNER]
        )

    # N1: oversized delta_days / delay_days / extreme week_start raises ValueError
    for bad_op in (
        sc.ShiftWorkWindow(wid, 10**9),
        sc.ShiftWorkWindow(wid, 4_000_000),
        sc.InjectRTFeedback("work_delay", work_id=wid, delay_days=10**9),
        sc.InjectRTFeedback("leave", person_id=str(e1), week_start=date(9999, 12, 31)),
    ):
        with pytest.raises(ValueError):
            _pl(sess, oa, AM.DIRECT_CONSENT, po, uo, g, sc.GraphPatch((bad_op,)), {})


def test_cb2_direct_consent_owner_self_patch_routes_to_manager(db: Session) -> None:
    oid, da = u(), u()
    db.add(om.Organization(id=oid, slug=f"cb2-{u().hex[:6]}", name="CB2"))
    db.flush()
    db.add(om.Department(id=da, org_id=oid, name="DeptA"))
    db.flush()
    umgr, emgr, pmgr = _seed(db, oid, "Mgr", da, om.Role.DEPT_MANAGER)
    u_own, ee, pe = _seed(db, oid, "OwnerEmp", da)
    u2, e2, p2 = _seed(db, oid, "Peer", da)
    db.add(RL(org_id=oid, employee_id=ee, manager_employee_id=emgr))
    db.commit()

    g = _g((ee, e2))
    wid = g.works[0].work_id
    self_only = _cp(ee, wid)
    pl_self = _pl(db, oid, AM.DIRECT_CONSENT, pe, u_own, g, self_only)
    assert not pl_self.can_direct_commit
    assert [
        (r.approval_role, r.subject_employee_id) for r in pl_self.required_approvals
    ] == [(AR.MANAGER_OF_PERSON, ee)]
    req_m = pl_self.required_approvals[0]
    assert umgr in req_m.eligible_user_ids
    with pytest.raises(cp.SelfApprovalForbidden):
        _vf(db, pe, req_m, oid, u_own)
    _vf(db, pmgr, req_m, oid, u_own)

    both = sc.GraphPatch(
        ops=(
            sc.UpsertCommitment(_ce("c1", ee, wid)),
            sc.UpsertCommitment(_ce("c2", e2, wid)),
        )
    )
    pl_both = _pl(db, oid, AM.DIRECT_CONSENT, pe, u_own, g, both)
    assert not pl_both.can_direct_commit
    assert {
        (r.approval_role, r.subject_employee_id) for r in pl_both.required_approvals
    } == {(AR.MANAGER_OF_PERSON, ee), (AR.SELF_CONSENT, e2)}
    _vf(
        db,
        p2,
        next(
            r for r in pl_both.required_approvals if r.approval_role == AR.SELF_CONSENT
        ),
        oid,
        u_own,
    )


def test_completed_delegation_has_no_badge_nere2779() -> None:
    from app.domains.collab import models as cm
    from app.domains.collab import queries

    org, actor, original, done, pending = (u() for _ in range(5))
    role = AR.MANAGER_OF_PERSON
    viewer = _p(org, uid=actor, adm=True)
    plan = APL(
        AM.MANAGER_ROUTED,
        (
            RA(role, done, frozenset({original}), frozenset({actor})),
            RA(role, pending, frozenset({actor})),
        ),
        False,
        frozenset({done, pending}),
        True,
    )
    roles = (cm.ApprovalRole.MANAGER_OF_PERSON,)
    # A completed delegation names nobody and needs no routing lookup (no session).
    # While it is open the badge comes from the audited routing result, which
    # test_nere2819_delegate_approval_audits_acting_for covers with a real org.
    session = _Dummy()
    assert (
        queries._acting_managers(
            session,  # type: ignore[arg-type]
            viewer,
            roles,
            (plan, {(role.value, done)}),
        )
        == set()
    )
