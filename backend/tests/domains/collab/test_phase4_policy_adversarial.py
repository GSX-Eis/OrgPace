"""Phase 4 4-quadrant policy adversarial probes (visibility x approval modes)."""

from __future__ import annotations

from collections.abc import Callable, Generator, Iterator, Sequence
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlmodel import Session, col, func, select

from app.authz.principal import Principal
from app.core.config import settings
from app.core.db import engine
from app.core.security import create_access_token
from app.domains.audit.models import AuditEvent
from app.domains.bot import collab_tools
from app.domains.bot import schemas as bs
from app.domains.bot.models import BotSession
from app.domains.capability import models as capm
from app.domains.capacity import models as cap
from app.domains.collab import models as cm
from app.domains.collab import rt_feedback
from app.domains.evidence import models as em
from app.domains.im import models as im_m
from app.domains.im import notifications
from app.domains.inbox.models import InboxItem, InboxKind
from app.domains.org import models as om
from app.domains.profile.models import ProfileClaim, ProfileVersion
from app.models import User
from tests.domains import test_collab_bot_im as bi
from tests.domains.test_collab_bot_im import env as env  # noqa: F401

W1, W2, W2_E, SECRET, u = bi.W1, bi.W2, bi.W2_E, "拒绝敏感词_TOKEN", uuid4
_W2S, _W2E = W2.isoformat(), W2_E.isoformat()
MODES = [
    (v, a)
    for v in ("open", "department_scoped")
    for a in ("direct_consent", "manager_routed")
]
_RQ = [{"key": "backend", "minimum_level": "routine", "required": True}]
_ct = collab_tools.call_collab_function


def _walk(obj: Any) -> Iterator[str]:
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield str(k)
            yield from _walk(v)
    elif isinstance(obj, list | tuple):
        for it in obj:
            yield from _walk(it)
    elif obj is not None:
        yield str(obj)


def _no_leak(pl: Any, *secs: str) -> None:
    ts = list(_walk(pl))
    for s in secs:
        assert all(s not in t for t in ts), f"Leaked {s!r} in {pl!r}"


@pytest.fixture(scope="module")
def adv(db: Session, env: bi._Env) -> Generator[dict[str, Any]]:  # noqa: F811
    e, oid, u_ = env, env.oid, dict(env.users)
    dbs, dc, glo, wlo, clo, fg = (u() for _ in range(6))
    with Session(engine) as sdb:
        ex_u = set(sdb.exec(select(User.id)).all())
        ins = lambda cls, cols, *r: bi._ins(sdb, oid, cls, cols, *r)  # noqa: E731
        ins(
            om.Department,
            "id name parent_department_id",
            (dbs, "BSub", e.db_),
            (dc, "C", None),
        )
        M, CD, PV, CW_M = (
            om.Role.DEPT_MANAGER,
            capm.CapabilityDefinition,
            ProfileVersion,
            cap.CapacityWeek,
        )
        CG, CW, CC = cm.CollabGoal, cm.CollabWork, cm.CollabCommitment
        specs = (
            ("mgr_a2", e.da, "非管", (M, e.da)),
            ("mgr_b", e.db_, "管乙", (M, e.db_)),
            ("emp_c", dc, "丙", None),
        )
        for k, dp, nm, rg in specs:
            uid, eid, ml = u(), u(), f"adv-{u().hex[:8]}@t.local"
            sdb.add(User(id=uid, username=ml, email=ml, hashed_password="x"))
            sdb.flush()
            ins(om.Employee, "id department_id display_name", (eid, dp, nm))
            mem = ins(om.OrgMembership, "user_id employee_id", (uid, eid))
            if rg:
                ins(om.RoleGrant, "membership_id role department_id", (mem.id, *rg))
            u_[k] = (uid, eid, nm)
        for k, cd, dp in (
            ("emp_b1", "SEC-CODE-B1", e.db_),
            ("emp_b2", "SEC-CODE-B2", dbs),
        ):
            emp = sdb.get_one(om.Employee, u_[k][1])
            emp.employee_code, emp.department_id = cd, dp
            sdb.add(emp)
        b1, b2 = u_["emp_b1"][1], u_["emp_b2"][1]
        be = sdb.exec(select(CD).where(CD.org_id == oid, CD.key == "backend")).one()
        pv2 = sdb.exec(
            select(PV).where(PV.org_id == oid, PV.subject_employee_id == b2)
        ).one()
        cl = {
            "id": str(u()),
            "capability_definition_id": str(be.id),
            "level": "needs_support",
            "assessment_status": "tentative",
            "evidence": [{"id": str(u())}],
        }
        pv2.snapshot = {"claims": [cl]}
        sdb.add(pv2)
        sdb.get_one(CG, e.gid).priority = 80
        gc = "id title priority target_start target_end status owner_user_id"
        ins(CG, gc, (glo, "低优", 20, W1, W2_E, cm.GoalStatus.ACTIVE, u_["owner"][0]))
        bi._ins(
            sdb,
            e.foid,
            CG,
            gc,
            (fg, "外", 50, W1, W2_E, cm.GoalStatus.ACTIVE, u_["foreign"][0]),
        )
        ins(
            CW,
            "id goal_id title window_start window_end required_capabilities allocation_percent",
            (wlo, glo, "维护", W2, W2_E, _RQ, 30),
        )
        ins(
            CC,
            "id goal_id work_id employee_id allocation_percent start_date end_date",
            (clo, glo, wlo, b1, 30, W2, W2_E),
        )
        cws = sdb.exec(
            select(CW_M).where(
                CW_M.org_id == oid,
                col(CW_M.employee_id).in_((b1, b2)),
                CW_M.week_start == W2,
            )
        ).all()
        for cw in cws:
            cw.other_percent = 20 if cw.employee_id == b1 else 10
            sdb.add(cw)
        sdb.commit()
    try:
        yield {"e": e, "u": u_, "glo": glo, "clo": clo, "fg": fg}
    finally:
        db.rollback()
        with Session(engine) as cdb:
            bi.cleanup_new_users(cdb, ex_u)
            cdb.commit()


def _modes(db: Session, oid: UUID, vis: str, app_m: str) -> None:
    row = db.exec(
        select(cap.CapacitySetting).where(cap.CapacitySetting.org_id == oid)
    ).one()
    row.enabled, row.visibility_mode, row.approval_mode = (
        True,
        cap.VisibilityMode(vis),
        cap.ApprovalMode(app_m),
    )
    db.add(row)
    db.commit()


def _p(db: Session, a: dict[str, Any], k: str) -> Principal:
    oid = a["e"].foid if k == "foreign" else a["e"].oid
    return bi.get_org_principal(oid, db.get_one(User, a["u"][k][0]), db)


def _mk_go(cl: TestClient, a: dict[str, Any]) -> Callable[..., Any]:
    def go(w: str, m: str, p: str, b: Any = None, org: UUID | None = None) -> Any:
        tok = create_access_token(a["u"][w][0], expires_delta=timedelta(minutes=30))
        hdr, url = (
            {"Authorization": f"Bearer {tok}"},
            f"{settings.API_V1_STR}/orgs/{org or a['e'].oid}{p}",
        )
        return getattr(cl, m)(
            url, headers=hdr, **({"json": b} if b is not None else {})
        )

    return go


def _ng(ttl: str, wid: str, *pairs: tuple[UUID, int]) -> dict[str, Any]:
    ng = {"title": ttl, "target_start": _W2S, "target_end": _W2E, "priority": 80}
    w = {
        "work_id": wid,
        "goal_id": "tg",
        "title": "研发",
        "deliverable": "交付",
        "window_start": _W2S,
        "window_end": _W2E,
        "required_capabilities": _RQ,
    }
    return {
        "new_goal": ng,
        "ops": [
            {"op": "add_work", "work": w},
            *(bi._cmt_op(str(eid), wid, pct) for eid, pct in pairs),
        ],
    }


def _grp(
    a: dict[str, Any], ttl: str, wid: str, *pairs: tuple[UUID, int]
) -> dict[str, Any]:
    rm = {
        "goal_id": str(a["glo"]),
        "ops": [{"op": "remove_commitment", "commitment_id": str(a["clo"])}],
    }
    return {"members": [rm, _ng(ttl, wid, *pairs)]}


def _cnt(db: Session) -> tuple[int, ...]:
    return tuple(
        db.exec(select(func.count()).select_from(m)).one()
        for m in (em.Evidence, ProfileClaim, ProfileVersion)
    )


@pytest.fixture
def ca(db: Session, adv: dict[str, Any]) -> Generator[dict[str, Any]]:
    yield adv
    db.rollback()
    for tbl in (
        cm.CollabPatchApproval,
        cm.CollabPatch,
        InboxItem,
        BotSession,
        AuditEvent,
        im_m.ImBinding,
        im_m.ImSetting,
    ):
        db.execute(delete(tbl).where(col(tbl.org_id) == adv["e"].oid))
    db.commit()


_OV_F = "total_load regular_cap elastic_cap regular_excess_percent hard_excess_percent lower_bound".split()
_BN_F = "has_redacted_cross_department has_redacted_mentee_candidates has_redacted_displaceable_commitments".split()


def _ok(
    go: Callable[..., Any], w: str, p: str, m: str = "get", b: Any = None, st: int = 200
) -> Any:
    r = go(w, m, p, b)
    assert r.status_code == st, r.text
    return r.json()


def _chk_pv(p: dict[str, Any], b1: UUID, b2: UUID, scoped: bool) -> None:
    f, di = p["feasibility"], p.get("diff_impact")
    assert p["has_redacted_cross_department"] is scoped
    assert f["has_redacted_cross_department"] is scoped
    if not scoped:
        vps = f["visible_people"]
        assert f["matched_count"] == 2
        assert {vp["employee_id"] for vp in vps} == {str(b1), str(b2)}
        assert all(vp["weekly_loads"] for vp in vps)
        return
    assert f["matched_count"] is None and f["visible_people"] == []
    for fl in (*p["hard_findings"], *p["soft_risks"]):
        assert not fl["person_id"] and not fl["week_start"] and not fl["details"]
    if di is None:
        return
    for c in di["new_resource_conflict_chains"]:
        assert c["person_id"] == "redacted" and c["combined_load_percent"] is None
        assert c["cap_percent"] is None
    for pr in (
        *di["new_overloaded_weeks"],
        *di["inactive_assigned_works"],
        *di["new_insufficient_data_weeks"],
    ):
        assert pr[0] == "redacted"


def _red_bn(rows: list[dict[str, Any]], flds: Sequence[str]) -> None:
    assert rows
    for x in rows:
        assert x["person_id"] == "redacted" and x["person_name"] is None
        assert x["person_redacted"] is True and all(x[f] is None for f in flds)


@pytest.mark.parametrize(("vis", "app_m"), MODES)
def test_p4_adv_cross_dept_redaction(
    db: Session, client: TestClient, ca: dict[str, Any], vis: str, app_m: str
) -> None:
    """E8/E52: Cross-department redaction across new_goal, bottlenecks, patch_group & RT Feedback."""
    a, oid, u = ca, ca["e"].oid, ca["u"]
    b1, b2 = u["emp_b1"][1], u["emp_b2"][1]
    _modes(db, oid, vis, app_m)
    go, init_p = _mk_go(client, a), _p(db, a, "owner")
    secs = (
        *(s for k in ("emp_b1", "emp_b2") for s in map(str, u[k])),
        "SEC-CODE-B1",
        "SEC-CODE-B2",
    )
    ng_pl, grp_pl = (
        _ng("跨部", "w_ng", (b1, 30), (b2, 20)),
        _grp(a, "联", "w_g2", (b1, 30), (b2, 20)),
    )
    j_ng = _ok(go, "owner", "/collab/patches/preview", "post", ng_pl)
    j_grp = _ok(go, "owner", "/collab/patch-groups/preview", "post", grp_pl)
    bn_res = _ct(db, init_p, "propose_graph_patch", ng_pl)
    assert isinstance(bn_res, dict) and "bottlenecks" in bn_res
    bn, rt = bn_res["bottlenecks"], rt_feedback
    fb_pl = {"week_start": _W2S, "capacity_deduction_percent": 60}
    assert (
        rt.evaluate_rt_feedback_for_org(
            db, oid, trigger_kind="leave", employee_id=b1, payload=fb_pl
        )
        >= 1
    )
    db.commit()
    j_ib, tp = _ok(go, "owner", "/me/inbox"), rt.RT_FEEDBACK_TARGET_TYPE
    it = db.exec(
        select(InboxItem).where(
            InboxItem.org_id == oid,
            InboxItem.recipient_user_id == u["owner"][0],
            InboxItem.target_type == tp,
        )
    ).first()
    assert it is not None and it.kind == InboxKind.CAPACITY
    assert it.target_id == a["glo"] and "rt_event=" in it.message
    assert any(
        x["id"] == str(it.id)
        and x["target_type"] == "capacity"
        and x["target_id"] == str(a["glo"])
        and "低优" in x["message"]
        and "rt_event=" in x["message"]
        for x in j_ib["data"]
    )
    im_txt = notifications.collab_rt_feedback_notice(db, it, init_p)
    assert im_txt is not None and "低优" in im_txt
    assert f"/assistant?collab_goal={a['glo']}&rt_event=" in im_txt
    _no_leak((j_ib, im_txt), *secs)

    scoped = vis == "department_scoped"
    for p in (j_ng, bn_res, j_grp):
        _chk_pv(p, b1, b2, scoped)
    assert len(j_grp["members"]) == 2 and all(bn[k] is scoped for k in _BN_F)
    if scoped:
        _no_leak((j_ng, bn_res, j_grp), *secs)
        assert bn["mentee_candidates"] == []
        _red_bn(bn["overloaded_people"], _OV_F)
        dc = bn["displaceable_commitments"]
        _red_bn(dc, ("commitment_id", "work_id", "allocation_percent"))
        assert all(not x["overlap_weeks"] for x in dc)
        wh = _ok(
            go, "owner", "/collab/patches/preview", "post", _ng("单", "ws", (b1, 10))
        )
        _no_leak(wh, *secs)
        wf = wh["feasibility"]
        assert wh["verdict"] == "withheld" and not wh["is_feasible"]
        assert wf["withheld"] is True and wf["conclusion"] is None
        assert not wf["schedule_phases"] and not wf["visible_people"]
        assert wf["matched_count"] is None and wf["has_redacted_cross_department"]
    else:
        assert any(
            x["person_id"] == str(b1) and x["total_load"] == 80
            for x in bn["overloaded_people"]
        )
        assert any(x["person_id"] == str(b2) for x in bn["mentee_candidates"])
        assert any(
            x["commitment_id"] == str(a["clo"]) and x["allocation_percent"] == 30
            for x in bn["displaceable_commitments"]
        )
        assert go("foreign", "post", "/collab/patches/preview", ng_pl).status_code in {
            403,
            404,
        }


@pytest.mark.parametrize(("vis", "app_m"), MODES)
def test_p4_adv_no_self_approval_and_unauthorized_decide(
    db: Session, client: TestClient, ca: dict[str, Any], vis: str, app_m: str
) -> None:
    """Verify anti-self-approval, non-governing manager, unrelated user, & cross-tenant blocks."""
    a, e, oid = ca, ca["e"], ca["e"].oid
    b1, b2 = a["u"]["emp_b1"][1], a["u"]["emp_b2"][1]
    _modes(db, oid, vis, app_m)
    go = _mk_go(client, a)

    def dec(w: str, pid: str, org: UUID | None = None) -> int:
        return int(
            go(
                w,
                "post",
                f"/collab/patches/{pid}/decide",
                {"decision": "approved"},
                org,
            ).status_code
        )

    rs_pl, rg_pl = _ng("自批", "ws", (b1, 10)), _grp(a, "联动", "wg", (b2, 15))
    rs = _ok(go, "owner", "/collab/patches", "post", rs_pl, 201)
    rg = _ok(go, "owner", "/collab/patch-groups", "post", rg_pl, 201)
    pg_ids = [p["id"] for p in rg["patches"]]
    re_pl = _ng("自提", "we", (b1, 10))["ops"]
    re_pl[0]["work"]["goal_id"] = str(e.gid)
    re = _ok(
        go,
        "emp_b1",
        "/collab/patches",
        "post",
        {"goal_id": str(e.gid), "ops": re_pl},
        201,
    )
    assert dec("emp_b1", re["id"]) == 403
    for pid in (rs["id"], *pg_ids):
        for bad in ("owner", "mgr_a2", "emp_c", "foreign"):
            assert dec(bad, pid) in {403, 404}
        assert dec("owner", pid, e.foid) in {403, 404}
    fg_op = _ng("跨租", "wx")["ops"]
    fg_op[0]["work"]["goal_id"] = str(a["fg"])
    fg_b = {"goal_id": str(a["fg"]), "ops": fg_op}
    assert go("owner", "post", "/collab/patches", fg_b).status_code == 404
    assert dec("mgr_b", pg_ids[1]) == (200 if app_m == "manager_routed" else 403)


def _neutral(p_obj: dict[str, Any]) -> None:
    assert p_obj["status"] == "failed" and p_obj["fail_reason"] == "not_reached"
    for ap in p_obj["approvals"]:
        assert ap["decision"] == "not_reached" and ap["reason"] is None
        assert ap["is_redacted"] is True
    for gm in p_obj["group_members"]:
        assert gm["status"] == "failed" and gm["fail_reason"] == "not_reached"


@pytest.mark.parametrize(("vis", "app_m"), MODES)
def test_p4_adv_rejection_safety_and_zero_profile_pollution(
    db: Session, client: TestClient, ca: dict[str, Any], vis: str, app_m: str
) -> None:
    """E27(7)/E39(6): Rejection reason visible only to self; zero Evidence/ProfileClaim/ProfileVersion writes."""
    a, oid, u = ca, ca["e"].oid, ca["u"]
    b1, b2 = u["emp_b1"][1], u["emp_b2"][1]
    _modes(db, oid, vis, app_m)
    go, cnt0 = _mk_go(client, a), _cnt(db)
    rs_pl, rg_pl = _ng("单拒", "wsr", (b1, 10)), _grp(a, "组拒", "wgr", (b2, 15))
    rs = _ok(go, "owner", "/collab/patches", "post", rs_pl, 201)
    rg = _ok(go, "owner", "/collab/patch-groups", "post", rg_pl, 201)
    ps_id, pgid = rs["id"], rg["patch_group_id"]
    pm1 = next(p["id"] for p in rg["patches"] if p["goal_id"] == str(a["glo"]))
    pm2 = next(p["id"] for p in rg["patches"] if p["id"] != pm1)
    rj_b = {"decision": "rejected", "reason": SECRET}
    for pid in (ps_id, pm1):
        rj = _ok(go, "emp_b1", f"/collab/patches/{pid}/decide", "post", rj_b)
        assert rj["status"] == "failed"

    sp, sg = (
        _ok(go, "emp_b1", f"/collab/patches/{ps_id}"),
        _ok(go, "emp_b1", f"/collab/patch-groups/{pgid}"),
    )
    assert any(
        ap["decision"] == "rejected" and ap["reason"] == SECRET
        for ap in sp["approvals"]
    )
    assert sg["status"] == "failed" and all(
        m["status"] == "failed" for m in sg["patches"]
    )
    assert any(ap["reason"] == SECRET for m in sg["patches"] for ap in m["approvals"])

    for vw in ("owner", "mgr_b", "admin", "emp_b2", "emp_c"):
        p1 = _ok(go, vw, f"/collab/patches/{ps_id}")
        plist = _ok(go, vw, "/collab/patches")
        pg = _ok(go, vw, f"/collab/patch-groups/{pgid}")
        ib = _ok(go, vw, "/me/inbox")
        _no_leak((p1, plist, pg, ib), SECRET)
        _neutral(p1)
        assert {m["id"] for m in pg["patches"]} == {pm1, pm2}
        assert pg["status"] == "failed"
        for m in pg["patches"]:
            _neutral(m)
        by_id = {x["id"]: x for x in plist}
        for tid in (ps_id, pm1, pm2):
            _neutral(by_id[tid])
    aud = _ok(go, "admin", "/audit-events")
    _no_leak(aud, SECRET)
    evs = [ev for ev in aud["data"] if ev["target_id"] in {ps_id, pm1, pm2}]
    assert {ev["target_id"] for ev in evs} == {ps_id, pm1, pm2}
    assert {"collab.patch_decided", "collab.patch_failed"} <= {
        ev["action"] for ev in evs
    }
    for vw in ("owner", "mgr_b", "emp_b2"):
        ig = _ct(db, _p(db, a, vw), "inspect_graph", {"patch_id": ps_id})
        assert isinstance(ig, dict) and "patch" in ig
        _neutral(ig["patch"])
        _no_leak(ig, SECRET)
    assert _cnt(db) == cnt0


@pytest.mark.parametrize(("vis", "app_m"), MODES)
def test_p4_adv_ai_never_commits_and_zero_silent_mutation(
    db: Session, ca: dict[str, Any], vis: str, app_m: str
) -> None:
    """AI tools and RT Feedback evaluation must never silently create or mutate commitments."""
    a, e, oid, u = ca, ca["e"], ca["e"].oid, ca["u"]
    b1, b2 = u["emp_b1"][1], u["emp_b2"][1]
    _modes(db, oid, vis, app_m)
    adm_p, before = _p(db, a, "admin"), bi._freeze(db, oid)
    single, grp = _ng("AI只读", "wai", (b1, 15)), _grp(a, "AI组", "wai2", (b2, 15))
    m2 = grp["members"][1]
    m2_w = m2["ops"][0]["work"] | {"goal_id": str(e.gid)}
    grp["members"][1] = {
        "goal_id": str(e.gid),
        "ops": [m2["ops"][0] | {"work": m2_w}, m2["ops"][1]],
    }
    for pl in (single, grp):
        pv = _ct(db, adm_p, "propose_graph_patch", pl)
        assert (
            isinstance(pv, dict) and pv["verdict"] == "feasible" and pv["is_feasible"]
        )
        assert not pv["hard_findings"] and bi._freeze(db, oid) == before
        cards: list[bs.Message] = []
        sub = _ct(db, adm_p, "submit_patch_for_confirmation", pl, cards=cards)
        assert isinstance(sub, dict) and sub["status"] == "pending" and sub["card_id"]
        assert len(cards) == 1 and isinstance(cards[0], bs.CapacityCard)
        c0 = cards[0]
        assert c0.kind == "collab_patch" and c0.status == "pending" and not c0.actions
        assert str(c0.card_id) == sub["card_id"] and bi._freeze(db, oid) == before

    bad, rcards = _ng("AI拒", "wrej", (b1, 90)), list[bs.Message]()
    rpv = _ct(db, adm_p, "propose_graph_patch", bad)
    assert isinstance(rpv, dict) and not rpv["is_feasible"] and rpv["hard_findings"]
    rsub = _ct(db, adm_p, "submit_patch_for_confirmation", bad, cards=rcards)
    assert isinstance(rsub, dict) and "error" in rsub and rsub["hard_findings"]
    assert not rcards and bi._freeze(db, oid) == before

    rt, fb_pl = rt_feedback, {"week_start": _W2S, "capacity_deduction_percent": 60}
    assert (
        rt.evaluate_rt_feedback_for_org(
            db, oid, trigger_kind="leave", employee_id=b1, payload=fb_pl
        )
        >= 1
    )
    db.commit()
    q_fb = select(InboxItem).where(
        InboxItem.org_id == oid,
        InboxItem.target_type == rt.RT_FEEDBACK_TARGET_TYPE,
        InboxItem.target_id == a["glo"],
    )
    assert db.exec(q_fb).all() and bi._freeze(db, oid) == before
