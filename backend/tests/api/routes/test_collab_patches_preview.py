"""Spec-First API & domain tests (C1, C3-C6) for Patch queries & preview."""

from __future__ import annotations

import json
from collections.abc import Generator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, col, select

from app.authz.deps import get_org_principal
from app.authz.principal import Principal
from app.core.db import engine
from app.core.secrets import SecretUnavailable, decrypt_secret, encrypt_secret
from app.core.security import create_access_token
from app.domains import scheduling_core as sc
from app.domains.audit.models import ActorKind, AuditEvent
from app.domains.bot import collab_tools, core, store
from app.domains.bot.models import BotMessage, BotSession
from app.domains.capability import models as capm
from app.domains.capacity import models as cap
from app.domains.collab import commit_gate, outputs, queries
from app.domains.collab import models as cm
from app.domains.collab.policy import CollabForbidden
from app.domains.evidence import models as em
from app.domains.org import models as om
from app.domains.profile.models import ProfileVersion
from app.models import User
from tests.utils.org import cleanup_new_users, delete_test_organization

W1, W1_E = date(2026, 12, 7), date(2026, 12, 11)
W2, W2_E = date(2026, 12, 14), date(2026, 12, 18)
NOW, u = datetime(2026, 12, 7, 9, 0, tzinfo=UTC), uuid4
CS = cap.CapacitySetting
AR, AD, CPA = cm.ApprovalRole, cm.ApprovalDecision, cm.CollabPatchApproval


class _Env:
    def __init__(self) -> None:
        self.oid, self.foid, self.da, self.db_ = u(), u(), u(), u()
        self.url = f"/api/v1/orgs/{self.oid}/collab"
        self.refs: dict[str, tuple[UUID, UUID, str, dict[str, str]]] = {}
        self.gid, self.w1, self.w2 = u(), u(), u()
        self.p_rej, self.p_mrej, self.p_pend, self.p_exp = u(), u(), u(), u()


def _emp(
    db: Session, oid: UUID, did: UUID, nm: str, rg: Any = None
) -> tuple[UUID, UUID, str, dict[str, str]]:
    uid, eid, ml = u(), u(), f"p-{u().hex[:8]}@t.local"
    db.add(User(id=uid, username=ml, email=ml, hashed_password="x"))
    db.add(om.Employee(org_id=oid, id=eid, department_id=did, display_name=nm))
    db.flush()
    mem = om.OrgMembership(org_id=oid, user_id=uid, employee_id=eid)
    db.add(mem)
    db.flush()
    if rg:
        rgk = {"membership_id": mem.id, "role": rg[0], "department_id": rg[1]}
        db.add(om.RoleGrant(org_id=oid, **rgk))
    tok = create_access_token(uid, expires_delta=timedelta(minutes=30))
    return uid, eid, nm, {"Authorization": f"Bearer {tok}"}


def _cm(eid: UUID, wid: UUID, pct: int) -> dict[str, Any]:
    c: dict[str, Any] = {"commitment_id": str(u()), "person_id": str(eid)}
    c |= {"work_id": str(wid), "allocation_percent": pct}
    c |= {"start_date": W2.isoformat(), "end_date": W2_E.isoformat()}
    return {"op": "upsert_commitment", "commitment": c}


def _cap(db: Session, oid: UUID, eid: UUID, s: str, pv: Any = None) -> None:
    rf, ES = f"{eid.hex[:6]}-{s}", em.EvidenceStatus
    ek: dict[str, Any] = {"org_id": oid, "subject_employee_id": eid, "source": s}
    ek |= {"source_ref": rf, "title": rf, "content": {"k": "v"}, "content_hash": rf}
    ek |= {"kind": em.EvidenceKind.SELF_REPORT, "visibility": em.Visibility.RESTRICTED}
    ev = em.Evidence(**ek, provenance={}, status=ES.ACTIVE, occurred_at=NOW)
    db.add(ev)
    if pv is None:
        return
    db.flush()
    cl: list[Any] = [{"id": str(u()), "capability_definition_id": str(pv[1])}]
    cl[0] |= {"level": "routine", "assessment_status": "confirmed"}
    cl[0]["evidence"] = [{"id": str(ev.id)}]
    pk: dict[str, Any] = {"org_id": oid, "subject_employee_id": eid, "revision": 1}
    pk |= {"schema_version_id": pv[0], "snapshot": {"claims": cl}, "published_at": NOW}
    db.add(ProfileVersion(**pk, published_by={"actor_type": "user"}))


@pytest.fixture(scope="module")
def env() -> Generator[_Env]:
    e = _Env()
    with Session(engine) as db:
        ex_uids = set(db.exec(select(User.id)).all())
        for oid, sl, nm in ((e.oid, "cp", "CollabPatch"), (e.foid, "pf", "Foreign")):
            db.add(om.Organization(id=oid, slug=f"{sl}-{oid.hex[:6]}", name=nm))
        db.flush()
        D = om.Department
        for did, nm in ((e.da, "A"), (e.db_, "B")):
            db.add(D(org_id=e.oid, id=did, name=nm))
        db.add(df := D(org_id=e.foid, name="ForeignDept"))
        db.flush()
        A, M = om.Role.ORG_ADMIN, om.Role.DEPT_MANAGER
        for k, oid, did, nm, rg in (
            ("admin", e.oid, e.da, "管理员甲", (A, None)),
            ("owner", e.oid, e.da, "目标负责人乙", (M, e.da)),
            ("mgr_b", e.oid, e.db_, "目标经理丙", (M, e.db_)),
            ("emp_a", e.oid, e.da, "同部员工丁", None),
            ("emp_b1", e.oid, e.db_, "跨部员工己", None),
            ("emp_b2", e.oid, e.db_, "跨部员工庚", None),
            ("foreign", e.foid, df.id, "外租户辛", (A, None)),
        ):
            e.refs[k] = _emp(db, oid, did, nm, rg)
        u0, uf = e.refs["admin"][0], e.refs["foreign"][0]
        for oid, uid in ((e.oid, u0), (e.foid, uf)):
            db.add(CS(org_id=oid, enabled=True, updated_by_user_id=uid))

        def m(cls: type[Any], cols: str, *vals: Any) -> Any:
            row = cls(org_id=e.oid, **dict(zip(cols.split(), vals, strict=True)))
            db.add(row)
            return row

        CSV, CD = capm.CapabilitySchemaVersion, capm.CapabilityDefinition
        sv = m(CSV, "version status", 1, capm.SchemaStatus.ACTIVE)
        ow_u, ea_u = e.refs["owner"][0], e.refs["emp_a"][0]
        gc = "id title target_start target_end status owner_user_id"
        m(cm.CollabGoal, gc, e.gid, "联调", W1, W2_E, cm.GoalStatus.ACTIVE, ow_u)
        db.flush()
        lv = [{"key": k, "label": k, "description": k} for k in ("junior", "routine")]
        cdc = "schema_version_id key name level_rubric"
        cd = m(CD, cdc, sv.id, "backend", "B", {"levels": lv})
        wc = "id goal_id title window_start window_end allocation_percent"
        m(cm.CollabWork, wc, e.w1, e.gid, "底座", W1, W1_E, 30)
        m(cm.CollabWork, wc, e.w2, e.gid, "联调", W2, W2_E, 40)
        db.flush()
        cwc = "employee_id week_start other_percent confirmed_by_user_id"
        for k in ("emp_a", "emp_b1", "emp_b2"):
            if k != "emp_a":
                _cap(db, e.oid, e.refs[k][1], "jira", (sv.id, cd.id))
            for ws in (W1, W2):
                m(cap.CapacityWeek, cwc, e.refs[k][1], ws, 20, u0)
        rk, dk = cm.RelationKind.WORK_DEPENDENCY, cm.DependencyKind.FINISH_TO_START
        rc = "goal_id relation_kind source_work_id target_work_id dependency_kind"
        m(cm.CollabRelation, rc, e.gid, rk, e.w1, e.w2, dk)
        cc = "goal_id work_id employee_id allocation_percent start_date end_date"
        crows = ((e.w1, "emp_a", 30, W1, W1_E), (e.w2, "emp_b1", 40, W2, W2_E))
        for wid, k, pct, s, ed in crows + ((e.w2, "emp_b2", 35, W2, W2_E),):
            m(cm.CollabCommitment, cc, e.gid, wid, e.refs[k][1], pct, s, ed)
        b1, b2 = e.refs["emp_b1"][1], e.refs["emp_b2"][1]
        rl = {"relation_id": str(u()), "kind": "co_create", "work_id": str(e.w2)}
        rl |= {"relation_type": "person_collaboration", "source_id": str(b1)}
        fb = {"op": "inject_rt_feedback", "kind": "leave", "person_id": str(b1)}
        fb |= {"week_start": W2.isoformat(), "capacity_deduction_percent": 30}
        meta = {"op": "patch_meta", "note": "内部沟通:跨组排期调整"}
        po: list[Any] = [meta, _cm(b1, e.w2, 15), _cm(b2, e.w2, 20), fb]
        po += [{"op": "add_relation", "relation": rl | {"target_id": str(b2)}}]
        po.append(fb | {"person_id": str(b2)})
        PK, PS = cm.PatchKind, cm.PatchStatus
        tf, to = datetime(2099, 1, 1, tzinfo=UTC), datetime(2020, 1, 1, tzinfo=UTC)
        p1, p2 = "id goal_id kind status fail_reason", "ops proposed_by_user_id"
        c10, c20 = [_cm(b1, e.w2, 10)], [_cm(b1, e.w2, 20)]
        for row in (
            (e.p_rej, e.gid, PK.PROPOSE, PS.FAILED, "rejected", c20, ow_u, None),
            (e.p_mrej, e.gid, PK.PROPOSE, PS.FAILED, "rejected", c10, ea_u, None),
            (e.p_pend, e.gid, PK.ADJUST, PS.PENDING, None, po, ea_u, tf),
            (e.p_exp, e.gid, PK.ADJUST, PS.PENDING, None, c10, ow_u, to),
        ):
            m(cm.CollabPatch, f"{p1} {p2} hold_expires_at", *row)
        db.flush()
        ac = "patch_id approver_user_id subject_employee_id approval_role decision reason"
        b1u, mbu = e.refs["emp_b1"][0], e.refs["mgr_b"][0]
        m(CPA, ac, e.p_rej, b1u, b1, AR.SELF_CONSENT, AD.REJECTED, "个人家庭原因")
        m(CPA, ac, e.p_mrej, mbu, b1, AR.MANAGER_OF_PERSON, AD.REJECTED, "排期冲突")
        db.commit()
    try:
        yield e
    finally:
        with Session(engine) as db:
            delete_test_organization(db, e.oid, e.foid)
            cleanup_new_users(db, ex_uids)
            db.commit()


@pytest.fixture(autouse=True)
def _release_db_locks(db: Session) -> Generator[None]:
    """Read-only previews take FOR SHARE locks on capacity_setting; end every test clean."""
    yield
    db.rollback()


def _mode(db: Session, oid: UUID, en: bool, *md: str) -> None:
    r = db.exec(select(CS).where(CS.org_id == oid)).one()
    r.enabled = en
    r.visibility_mode = cap.VisibilityMode(md[0] if md else "department_scoped")
    r.approval_mode = cap.ApprovalMode(md[1] if len(md) > 1 else "manager_routed")
    db.add(r)
    db.commit()


def _noleak(text: str, env: _Env, keys: tuple[str, ...]) -> None:
    for k in keys:
        assert str(env.refs[k][1]) not in text and env.refs[k][2] not in text


def _freeze(db: Session, oid: UUID) -> tuple[tuple[str, ...], ...]:
    db.expire_all()
    ms: tuple[Any, ...] = (cm.CollabGoal, cm.CollabWork, cm.CollabRelation)
    ms += (cm.CollabCommitment, cm.CollabPatch, cm.CollabPatchApproval, AuditEvent)
    qs = (select(m).where(col(m.org_id) == oid).order_by(col(m.id)) for m in ms)
    return tuple(tuple(r.model_dump_json() for r in db.exec(q).all()) for q in qs)


def _req(c: TestClient, env: _Env, r: str, m: str, p: str, **kw: Any) -> httpx.Response:
    return getattr(c, m)(f"{env.url}{p}", headers=env.refs[r][3], **kw)


@pytest.mark.parametrize(
    "role,sees", [("emp_b1", 1), ("owner", 0), ("mgr_b", 0), ("admin", 0)]
)
def test_c1_self_consent(
    env: _Env, client: TestClient, db: Session, role: str, sees: int
) -> None:
    a_rej_id = db.exec(select(CPA.id).where(CPA.patch_id == env.p_rej)).one()
    rl = _req(client, env, role, "get", "/patches", params={"goal_id": str(env.gid)})
    rd = _req(client, env, role, "get", f"/patches/{env.p_rej}")
    assert rl.status_code == 200 and rd.status_code == 200
    pl = next(x for x in rl.json() if x["id"] == str(env.p_rej))
    exp = ("rejected", "个人家庭原因", False) if sees else ("not_reached", None, True)
    for body, raw in ((pl, rl.text), (rd.json(), rd.text)):
        app = body["approvals"][0]
        assert (app["decision"], app["reason"], app["is_redacted"]) == exp
        if not sees:
            assert app["id"] is None and app["via"] is None
            assert app["approver_user_id"] is None
            assert app["subject_employee_id"] is None
            assert app["subject_employee_name"] is None
            assert str(a_rej_id) not in raw
        else:
            assert app["id"] == str(a_rej_id) and app["via"] is not None
            assert app["approver_user_id"] == str(env.refs["emp_b1"][0])
            assert app["subject_employee_id"] == str(env.refs["emp_b1"][1])
            assert app["subject_employee_name"] == env.refs["emp_b1"][2]
        if not sees:
            assert body["fail_reason"] == "not_reached"
            assert "个人家庭原因" not in raw and "rejected" not in str(body)
    assert sees or "rejected" not in rd.text
    mr = _req(client, env, role, "get", f"/patches/{env.p_mrej}")
    mj = mr.json()
    assert mr.status_code == 200 and mj["fail_reason"] == "rejected"
    a0 = mj["approvals"][0]
    assert a0["decision"] == "rejected" and not a0["is_redacted"]


def test_c3_dept_scoped_open_mode(env: _Env, client: TestClient, db: Session) -> None:
    hid, gp, pid = ("emp_b1", "emp_b2"), {"goal_id": str(env.gid)}, str(env.p_pend)
    b1, b2 = env.refs["emp_b1"][1], env.refs["emp_b2"][1]
    for role in ("emp_a", "mgr_b"):
        rl = _req(client, env, role, "get", "/patches", params=gp)
        rd = _req(client, env, role, "get", f"/patches/{pid}")
        assert rl.status_code == 200 and rd.status_code == 200
        lp = next(x for x in rl.json() if x["id"] == pid)
        for b, raw in ((lp, rl.text), (rd.json(), rd.text)):
            ops = b["ops"]
            if role == "emp_a":
                assert b["has_redacted_cross_department"]
                _noleak(raw, env, hid)
                up = [o for o in ops if o["op"] == "upsert_commitment"]
                fb = [o for o in ops if o["op"] == "inject_rt_feedback"]
                assert len(up) == len(fb) == 1 and fb[0]["person_id"] == "redacted"
                c0 = up[0]["commitment"]
                assert c0["person_id"] == "redacted" and "allocation_percent" not in c0
                assert "capacity_deduction_percent" not in str(ops)
                assert any(o.get("note", "").startswith("内部沟通:") for o in ops)
            else:
                assert b["proposed_by_user_id"] is None and "内部沟通" not in raw
                assert {"op": "patch_meta", "note_redacted": True} in ops
                assert str(b1) in raw and str(b2) in raw

    def _pv(ops: list[Any]) -> httpx.Response:
        js = gp | {"ops": ops}
        return _req(client, env, "emp_a", "post", "/patches/preview", json=js)

    pv1 = _pv([_cm(b1, env.w2, 40)])
    assert pv1.status_code == 200 and (p1 := pv1.json())["feasibility"]["withheld"]
    assert p1["diff_impact"] is None
    _noleak(pv1.text, env, hid)
    _cap(db, env.oid, b2, "git")
    db.commit()
    pv2 = _pv([_cm(b1, env.w2, 95), _cm(b2, env.w2, 95)])
    assert pv2.status_code == 200 and not (p2j := pv2.json())["feasibility"]["withheld"]
    assert p2j["diff_impact"] and p2j["has_redacted_cross_department"]
    assert p2j["feasibility"]["matched_count"] is None
    fs = p2j["hard_findings"] + p2j["soft_risks"]
    rf = [f for f in fs if f["person_id"] is None and f["message"] == f["code"]]
    assert rf and all(f["week_start"] is None and f["details"] == {} for f in rf)
    fk = {(f["code"], f["severity"], f["work_id"], f["goal_id"]) for f in rf}
    assert len(fk) == len(rf)
    _noleak(pv2.text, env, hid)
    _mode(db, env.oid, True, "open")
    try:
        for role in ("emp_a", "mgr_b"):
            r = _req(client, env, role, "get", f"/patches/{pid}")
            rj = r.json()
            assert r.status_code == 200 and not rj["has_redacted_cross_department"]
            assert len([o for o in rj["ops"] if o["op"] == "inject_rt_feedback"]) == 2
            assert any(o.get("note", "").startswith("内部沟通:") for o in rj["ops"])
        assert str(b1) in r.text and str(b2) in r.text
    finally:
        _mode(db, env.oid, True)


def test_c4_preview_zero_db_writes(env: _Env, client: TestClient, db: Session) -> None:
    before, g = _freeze(db, env.oid), str(env.gid)
    ops = [{"op": "shift_work_window", "work_id": str(env.w1), "delta_days": 7}]
    js: dict[str, Any] = {"goal_id": g, "ops": ops, "note": "沙盒顺延"}
    ok = _req(client, env, "admin", "post", "/patches/preview", json=js)
    b = ok.json()
    assert ok.status_code == 200 and b["diff_impact"]["max_cascade_delay_days"] >= 7
    assert b["graph_fingerprint"] and _freeze(db, env.oid) == before
    assert any(ap["approval_role"] == "goal_owner" for ap in b["expected_approvals"])
    rm = [{"op": "remove_commitment", "commitment_id": f"{u()}::hold::x"}]
    miss = [{"op": "shift_work_window", "work_id": str(u()), "delta_days": 3}]
    bad = ((g, [{"op": "unknown"}], 422), (g, rm, 422), (g, miss, 422))
    for gid, bops, code in bad + ((str(u()), ops, 404),):
        jb = {"goal_id": gid, "ops": bops}
        res = _req(client, env, "admin", "post", "/patches/preview", json=jb)
        assert res.status_code == code and _freeze(db, env.oid) == before
        if bops == miss:
            d = res.json()["detail"]
            assert d["message"] == "沙盒变更无法应用，请核对后重试" and d["codes"]


def test_c5_c6_pending_isolation(env: _Env, client: TestClient, db: Session) -> None:
    pv0, pp = {"goal_id": str(env.gid), "ops": []}, f"/patches/{env.p_pend}"
    calls: tuple[Any, ...] = (("get", "/patches", {}), ("get", pp, {}))
    calls += (("post", "/patches/preview", {"json": pv0}),)

    def _404(bo: UUID, role: str) -> None:
        h, base = env.refs[role][3], f"/api/v1/orgs/{bo}/collab"
        for mth, pth, kw in calls:
            r = getattr(client, mth)(f"{base}{pth}", headers=h, **kw)
            assert r.status_code == 404

    for bo in (env.oid, u()):
        _404(bo, "foreign")
    fr = env.refs["foreign"]
    fp = Principal(ActorKind.USER, env.foid, fr[0], fr[1], True, frozenset())
    Q, pi = queries, queries.PatchPreviewInput(**pv0)
    ql, qg = Q.list_patches, Q.get_patch_detail
    try:
        for fn, args in ((ql, ()), (qg, (env.p_pend,)), (Q.preview_goal_patch, (pi,))):
            with pytest.raises(CollabForbidden) as exc:
                fn(fp, db, *args, org_id=env.oid)
            assert exc.value.status_code == 403

        def _pf(r: str, **ps: Any) -> set[str]:
            pm = {"pending_for_me": True} | ps
            res = _req(client, env, r, "get", "/patches", params=pm)
            return {x["id"] for x in res.json()}

        pid, bad = str(env.p_pend), {str(env.p_exp), str(env.p_rej)}
        assert not _pf("emp_a") and pid not in _pf("admin")
        assert not _pf("admin", status="committed")
        assert not ql(Principal.system_worker(env.oid), db, pending_for_me=True)
        for role in ("owner", "mgr_b", "emp_b1", "emp_b2"):
            assert pid in (ids := _pf(role)) and not (bad & ids)

        def _ca(r: str, ar: Any, o_s: str, i_s: str, sub: bool = False) -> None:
            ak: dict[str, Any] = {"org_id": env.oid, "patch_id": env.p_pend}
            ak |= {"approval_role": ar, "approver_user_id": env.refs[r][0]}
            se = env.refs[r][1] if sub else None
            db.add(ap := CPA(**ak, subject_employee_id=se, decision=AD.APPROVED))
            db.commit()
            try:
                assert not any(pid in _pf(x) for x in o_s.split())
                assert all(pid in _pf(x) for x in i_s.split())
            finally:
                db.delete(ap)
                db.commit()

        _ca("owner", AR.GOAL_OWNER, "owner", "emp_b2")
        _mode(db, env.oid, True, "department_scoped", "direct_consent")
        assert not any(pid in _pf(r) for r in ("mgr_b", "admin", "emp_a"))
        assert all(pid in _pf(r) for r in ("owner", "emp_b1", "emp_b2"))
        _ca("emp_b1", AR.SELF_CONSENT, "emp_b1", "emp_b2 owner", True)
        r404 = _req(client, env, "admin", "get", f"/patches/{u()}")
        assert r404.status_code == 404
        with pytest.raises(commit_gate.CollabNotFound):
            qg(fp, db, u())
        _mode(db, env.oid, False)
        _404(env.oid, "admin")
    finally:
        db.rollback()
        _mode(db, env.oid, True)


@pytest.mark.parametrize(
    "app_mode,exp_roles",
    [
        (
            "direct_consent",
            {
                "emp_b1": ["self_consent"],
                "emp_b2": ["self_consent"],
                "owner": ["goal_owner"],
                "mgr_b": [],
                "emp_a": [],
                "admin": [],
            },
        ),
        (
            "manager_routed",
            {
                "emp_b1": ["self_consent"],
                "emp_b2": ["self_consent"],
                "owner": ["goal_owner"],
                "mgr_b": ["manager_of_person"],
                "emp_a": [],
                "admin": [],
            },
        ),
    ],
)
def test_c1_c5_my_pending_roles_across_queries(
    env: _Env,
    client: TestClient,
    db: Session,
    app_mode: str,
    exp_roles: dict[str, list[str]],
) -> None:
    _mode(db, env.oid, True, "department_scoped", app_mode)
    pid, bad_ids = str(env.p_pend), (str(env.p_exp), str(env.p_rej))
    created_apps: list[cm.CollabPatchApproval] = []
    try:
        for role, expected in exp_roles.items():
            pf = _req(
                client, env, role, "get", "/patches", params={"pending_for_me": True}
            )
            lp = _req(
                client, env, role, "get", "/patches", params={"goal_id": str(env.gid)}
            )
            dt = _req(client, env, role, "get", f"/patches/{pid}")
            assert pf.status_code == lp.status_code == dt.status_code == 200
            pf_by = {x["id"]: x for x in pf.json()}
            lp_by = {x["id"]: x for x in lp.json()}
            assert lp_by[pid]["my_pending_roles"] == expected
            assert dt.json()["my_pending_roles"] == expected
            if expected:
                assert pf_by[pid]["my_pending_roles"] == expected
            else:
                assert pid not in pf_by
            for bid in bad_ids:
                assert bid not in pf_by
                assert lp_by[bid]["my_pending_roles"] == []
                assert (
                    _req(client, env, role, "get", f"/patches/{bid}").json()[
                        "my_pending_roles"
                    ]
                    == []
                )

        ap = CPA(
            org_id=env.oid,
            patch_id=env.p_pend,
            approval_role=AR.SELF_CONSENT,
            approver_user_id=env.refs["emp_b1"][0],
            subject_employee_id=env.refs["emp_b1"][1],
            decision=AD.APPROVED,
        )
        db.add(ap)
        db.commit()
        created_apps.append(ap)
        assert (
            _req(client, env, "emp_b1", "get", f"/patches/{pid}").json()[
                "my_pending_roles"
            ]
            == []
        )
        assert _req(client, env, "emp_b2", "get", f"/patches/{pid}").json()[
            "my_pending_roles"
        ] == ["self_consent"]
        assert _req(client, env, "owner", "get", f"/patches/{pid}").json()[
            "my_pending_roles"
        ] == ["goal_owner"]
    finally:
        for ap in created_apps:
            db.delete(ap)
        db.commit()
        _mode(db, env.oid, True)


def test_c2_c5_my_pending_roles_priority_and_isolation(
    env: _Env, client: TestClient, db: Session
) -> None:
    ow_u, ow_e = env.refs["owner"][0], env.refs["owner"][1]
    mb_e = env.refs["mgr_b"][1]
    ea_u, ea_e = env.refs["emp_a"][0], env.refs["emp_a"][1]
    b1_u, b1_e = env.refs["emp_b1"][0], env.refs["emp_b1"][1]
    tf = datetime(2099, 1, 1, tzinfo=UTC)
    created_pids: list[UUID] = []

    def _mk_patch(prop_u: UUID, ops: list[Any]) -> UUID:
        pid = u()
        db.add(
            cm.CollabPatch(
                id=pid,
                org_id=env.oid,
                goal_id=env.gid,
                kind=cm.PatchKind.ADJUST,
                status=cm.PatchStatus.PENDING,
                ops=ops,
                proposed_by_user_id=prop_u,
                hold_expires_at=tf,
            )
        )
        db.commit()
        created_pids.append(pid)
        return pid

    try:
        # C2a: self_consent + goal_owner under direct_consent
        _mode(db, env.oid, True, "department_scoped", "direct_consent")
        p_sg = _mk_patch(ea_u, [_cm(ow_e, env.w1, 15)])
        for path_res in (
            next(
                x
                for x in _req(
                    client,
                    env,
                    "owner",
                    "get",
                    "/patches",
                    params={"pending_for_me": True},
                ).json()
                if x["id"] == str(p_sg)
            ),
            next(
                x
                for x in _req(
                    client,
                    env,
                    "owner",
                    "get",
                    "/patches",
                    params={"goal_id": str(env.gid)},
                ).json()
                if x["id"] == str(p_sg)
            ),
            _req(client, env, "owner", "get", f"/patches/{p_sg}").json(),
        ):
            assert path_res["my_pending_roles"] == ["self_consent", "goal_owner"]

        # C2b: self_consent + manager_of_person under manager_routed (plus C5 cross-dept emp_a -> [])
        _mode(db, env.oid, True, "department_scoped", "manager_routed")
        p_sm = _mk_patch(ow_u, [_cm(mb_e, env.w2, 15), _cm(b1_e, env.w2, 15)])
        assert _req(client, env, "mgr_b", "get", f"/patches/{p_sm}").json()[
            "my_pending_roles"
        ] == [
            "self_consent",
            "manager_of_person",
        ]
        assert (
            _req(client, env, "emp_a", "get", f"/patches/{p_sm}").json()[
                "my_pending_roles"
            ]
            == []
        )
        assert _req(client, env, "emp_b1", "get", f"/patches/{p_sm}").json()[
            "my_pending_roles"
        ] == ["self_consent"]

        # C2c: goal_owner + manager_of_person (sorted by role.value without self_consent)
        p_gm = _mk_patch(b1_u, [_cm(ea_e, env.w1, 15)])
        assert _req(client, env, "owner", "get", f"/patches/{p_gm}").json()[
            "my_pending_roles"
        ] == [
            "goal_owner",
            "manager_of_person",
        ]

        # Write route PatchOut response clears my_pending_roles on rejection
        rej = _req(
            client,
            env,
            "mgr_b",
            "post",
            f"/patches/{p_sm}/decide",
            json={"decision": "rejected", "reason": "隐私拒绝测试"},
        )
        assert rej.status_code == 200
        assert rej.json()["status"] == "failed"
        assert rej.json()["my_pending_roles"] == []
    finally:
        if created_pids:
            cpa_t = cm.CollabPatchApproval.__table__  # type: ignore[attr-defined]
            cp_t = cm.CollabPatch.__table__  # type: ignore[attr-defined]
            ae_t = AuditEvent.__table__  # type: ignore[attr-defined]
            db.exec(
                cpa_t.delete().where(
                    col(cm.CollabPatchApproval.patch_id).in_(created_pids)
                )
            )
            db.exec(
                ae_t.delete().where(
                    AuditEvent.org_id == env.oid,
                    col(AuditEvent.target_id).in_([str(x) for x in created_pids]),
                )
            )
            db.exec(cp_t.delete().where(col(cm.CollabPatch.id).in_(created_pids)))
            db.commit()
        _mode(db, env.oid, True)


def test_b1_my_pending_roles_matches_write_gate(
    env: _Env, client: TestClient, db: Session
) -> None:
    ow_u = env.refs["owner"][0]
    ea_u = env.refs["emp_a"][0]
    b1_e = env.refs["emp_b1"][1]
    b2_u = env.refs["emp_b2"][0]
    tf = datetime(2099, 1, 1, tzinfo=UTC)
    created_pids: list[UUID] = []
    temp_rg_id: UUID | None = None

    def _mk_patch(prop_u: UUID, ops: list[Any]) -> UUID:
        pid = u()
        db.add(
            cm.CollabPatch(
                id=pid,
                org_id=env.oid,
                goal_id=env.gid,
                kind=cm.PatchKind.ADJUST,
                status=cm.PatchStatus.PENDING,
                ops=ops,
                proposed_by_user_id=prop_u,
                hold_expires_at=tf,
            )
        )
        db.commit()
        created_pids.append(pid)
        return pid

    def _assert_roles(role: str, pid: UUID, exp: list[str]) -> None:
        pf = {
            x["id"]: x["my_pending_roles"]
            for x in _req(
                client, env, role, "get", "/patches", params={"pending_for_me": True}
            ).json()
        }
        lp = {
            x["id"]: x["my_pending_roles"]
            for x in _req(
                client, env, role, "get", "/patches", params={"goal_id": str(env.gid)}
            ).json()
        }
        dt = _req(client, env, role, "get", f"/patches/{pid}").json()[
            "my_pending_roles"
        ]
        assert lp[str(pid)] == exp and dt == exp
        assert (pf.get(str(pid)) == exp) if exp else (str(pid) not in pf)

    try:
        # 1. Formal graph (holds=False) vs pending hold: pending hold on w1 must not add emp_b1 to p_shift
        _mode(db, env.oid, True, "department_scoped", "direct_consent")
        _mk_patch(ow_u, [_cm(b1_e, env.w1, 15)])
        shift_op = {
            "op": "shift_work_window",
            "work_id": str(env.w1),
            "delta_days": 7,
            "shift_commitments": True,
        }
        p_shift = _mk_patch(ow_u, [shift_op])
        _assert_roles("emp_a", p_shift, ["self_consent"])
        _assert_roles("emp_b1", p_shift, [])
        assert (
            _req(
                client,
                env,
                "emp_b1",
                "post",
                f"/patches/{p_shift}/decide",
                json={"decision": "approved"},
            ).status_code
            == 403
        )
        assert (
            _req(
                client,
                env,
                "emp_a",
                "post",
                f"/patches/{p_shift}/decide",
                json={"decision": "rejected", "reason": "正式图一致"},
            ).status_code
            == 200
        )

        # 2. Revoked approver's prior APPROVED row must not suppress active manager's pending role
        _mode(db, env.oid, True, "department_scoped", "manager_routed")
        p_mgr = _mk_patch(ea_u, [_cm(b1_e, env.w2, 15)])
        b2_mem = db.exec(
            select(om.OrgMembership).where(
                om.OrgMembership.org_id == env.oid,
                om.OrgMembership.user_id == b2_u,
            )
        ).one()
        temp_rg = om.RoleGrant(
            org_id=env.oid,
            membership_id=b2_mem.id,
            role=om.Role.DEPT_MANAGER,
            department_id=env.db_,
        )
        db.add(temp_rg)
        db.commit()
        temp_rg_id = temp_rg.id

        assert (
            _req(
                client,
                env,
                "emp_b2",
                "post",
                f"/patches/{p_mgr}/decide",
                json={"decision": "approved"},
            ).status_code
            == 200
        )
        db.delete(temp_rg)
        db.commit()
        temp_rg_id = None

        _assert_roles("emp_b2", p_mgr, [])
        _assert_roles("mgr_b", p_mgr, ["manager_of_person"])

        mgr_ok = _req(
            client,
            env,
            "mgr_b",
            "post",
            f"/patches/{p_mgr}/decide",
            json={"decision": "approved"},
        )
        assert mgr_ok.status_code == 200
        assert mgr_ok.json()["my_pending_roles"] == []
    finally:
        if temp_rg_id is not None:
            rg_t = om.RoleGrant.__table__  # type: ignore[attr-defined]
            db.exec(rg_t.delete().where(om.RoleGrant.id == temp_rg_id))
            db.commit()
        if created_pids:
            cpa_t = cm.CollabPatchApproval.__table__  # type: ignore[attr-defined]
            cp_t = cm.CollabPatch.__table__  # type: ignore[attr-defined]
            ae_t = AuditEvent.__table__  # type: ignore[attr-defined]
            db.exec(
                cpa_t.delete().where(
                    col(cm.CollabPatchApproval.patch_id).in_(created_pids)
                )
            )
            db.exec(
                ae_t.delete().where(
                    AuditEvent.org_id == env.oid,
                    col(AuditEvent.target_id).in_([str(x) for x in created_pids]),
                )
            )
            db.exec(cp_t.delete().where(col(cm.CollabPatch.id).in_(created_pids)))
            db.commit()
        _mode(db, env.oid, True)


@pytest.mark.parametrize(
    "kind,extra",
    [
        ("leave", {"week_start": W2.isoformat(), "capacity_deduction_percent": 20}),
        ("load_change", {"week_start": W2.isoformat(), "other_percent": 30}),
        ("person_offboard", {}),
    ],
)
def test_cb6_non_committable_preview_api(
    env: _Env, client: TestClient, kind: str, extra: dict[str, Any]
) -> None:
    op = {
        "op": "inject_rt_feedback",
        "kind": kind,
        "person_id": str(env.refs["emp_a"][1]),
        **extra,
    }
    res = _req(
        client,
        env,
        "admin",
        "post",
        "/patches/preview",
        json={"goal_id": str(env.gid), "ops": [op]},
    )
    assert res.status_code == 200
    data = res.json()
    assert data["committable"] is False
    assert data["can_direct_commit"] is False
    assert data["non_committable_codes"] == [f"rt_feedback_{kind}"]

    ok = _req(
        client,
        env,
        "admin",
        "post",
        "/patches/preview",
        json={
            "goal_id": str(env.gid),
            "ops": [
                {"op": "shift_work_window", "work_id": str(env.w1), "delta_days": 7}
            ],
        },
    )
    assert ok.status_code == 200
    ok_data = ok.json()
    assert ok_data["committable"] is True
    assert ok_data["non_committable_codes"] == []


def _mk_p(db: Session, e: _Env, ops: list[Any]) -> UUID:
    exp = datetime.now(UTC) + timedelta(hours=24)
    kw: dict[str, Any] = {"ops": ops, "base_revision": 1, "hold_expires_at": exp}
    kw |= {"org_id": e.oid, "goal_id": e.gid, "proposed_by_user_id": e.refs["admin"][0]}
    p = cm.CollabPatch(kind=cm.PatchKind.PROPOSE, status=cm.PatchStatus.PENDING, **kw)
    db.add(p)
    db.flush()
    db.commit()
    return p.id


def _del_p(db: Session, pid: UUID) -> None:
    db.exec(cm.CollabPatch.__table__.delete().where(cm.CollabPatch.id == pid))  # type: ignore[attr-defined]
    db.commit()


def test_cb5_preview_pending_hold_consistency_and_exclude_patch_id(
    env: _Env, client: TestClient, db: Session
) -> None:
    ae, w2s = env.refs["emp_a"][1], W2.isoformat()
    aid, op = str(ae), _cm(ae, env.w2, 40)
    p1, p2 = _mk_p(db, env, [_cm(ae, env.w2, 40)]), _mk_p(db, env, [op])

    def pv(**ex: Any) -> dict[str, Any]:
        js = {"goal_id": str(env.gid), "ops": [op], **ex}
        r = _req(client, env, "admin", "post", "/patches/preview", json=js)
        assert r.status_code == 200
        return dict(r.json())

    try:
        dep = _req(client, env, "admin", "get", f"/outputs/dependency?patch_id={p2}")
        _del_p(db, p2)
        ddi, di0 = dep.json()["diff_impact"], pv()["diff_impact"]
        assert dep.status_code == 200 and [aid, w2s] in di0["new_overloaded_weeks"]
        k = "new_resource_conflict_chains"
        assert di0["new_overloaded_weeks"] == ddi["new_overloaded_weeks"]
        assert di0[k] == ddi[k]
        bad_ex = {"goal_id": str(env.gid), "ops": [op], "exclude_patch_id": str(p1)}
        assert (
            _req(
                client, env, "admin", "post", "/patches/preview", json=bad_ex
            ).status_code
            == 422
        )
        _del_p(db, p1)
        p2 = _mk_p(db, env, [op])
        di1 = pv(exclude_patch_id=str(p2))["diff_impact"]
        assert [aid, w2s] not in di1["new_overloaded_weeks"]
    finally:
        _del_p(db, p2)
        _del_p(db, p1)


def test_cb4_patch_ops_projection_enriches_visible_and_redacts_cross_dept(
    env: _Env, client: TestClient, db: Session
) -> None:
    aid, bid = env.refs["emp_a"][1], env.refs["emp_b1"][1]
    rd: dict[str, Any] = {"relation_id": str(u()), "kind": "finish_to_start"}
    rd |= {"relation_type": "work_dependency", "source_id": str(env.w1)}
    rd["target_id"] = str(env.w2)
    sw = {"op": "shift_work_window", "work_id": str(env.w1), "delta_days": 3}
    ops = [_cm(aid, env.w2, 30), _cm(bid, env.w2, 30), sw]
    pid = _mk_p(db, env, [*ops, {"op": "add_relation", "relation": rd}])
    try:
        r = _req(client, env, "emp_a", "get", f"/patches/{pid}")
        assert r.status_code == 200
        _noleak(r.text, env, ("emp_b1",))
        rops = r.json()["ops"]
        cs = [o["commitment"] for o in rops if o["op"] == "upsert_commitment"]
        uv = next(c for c in cs if c.get("person_id") == str(aid))
        ur = next(c for c in cs if c.get("person_redacted"))
        assert uv["person_name"] == env.refs["emp_a"][2] and uv["work_title"] == "联调"
        assert ur["person_id"] == "redacted" and ur["work_title"] == "联调"
        assert not ({"person_name", "allocation_percent", "start_date"} & set(ur))
        wo = next(o for o in rops if o["op"] == "shift_work_window")
        assert wo["work_title"] == "底座"
        rel = next(o["relation"] for o in rops if o["op"] == "add_relation")
        assert rel["source_work_title"] == "底座" and rel["target_work_title"] == "联调"
    finally:
        _del_p(db, pid)


def test_cb1_draft_cards_read_isolation_and_zero_writes(
    env: _Env, client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    aid, cid, cid_sh, cid_ex = env.refs["emp_a"][1], u(), u(), u()
    exp_at = datetime.now(UTC) - timedelta(hours=3)
    bs = BotSession(org_id=env.oid, employee_id=aid)
    bs_exp = BotSession(org_id=env.oid, employee_id=aid, last_activity_at=exp_at)
    db.add_all([bs, bs_exp])
    db.flush()
    args: dict[str, Any] = {"goal_id": str(env.gid), "ops": [_cm(aid, env.w2, 30)]}
    args |= {"note": "草案", "allow_elastic": True}
    flds = [{"label": "协作目标", "value": "G"}, {"label": "建议调整", "value": "A30%"}]

    cb: dict[str, Any] = {"type": "capacity_card", "kind": "collab_patch"}
    cb |= {"title": "确认", "fields": flds, "arguments": args}

    def mk_m(sid: UUID, k: UUID, sc_d: dict[str, Any] | None = None) -> BotMessage:
        pl: dict[str, Any] = {"messages": [cb | {"card_id": str(k)}]}
        if sc_d:
            pl["scope"] = sc_d
        mk: dict[str, Any] = {"org_id": env.oid, "session_id": sid, "role": "assistant"}
        return BotMessage(ciphertext=encrypt_secret(json.dumps(pl)), **mk)

    sh_sc: dict[str, Any] = {"is_org_admin": True, "managed_department_ids": []}
    bms = [mk_m(bs.id, cid), mk_m(bs.id, cid_sh, sh_sc), mk_m(bs_exp.id, cid_ex)]
    db.add_all(bms)
    db.flush()
    bm_ids, bs_ids = [m.id for m in bms], [bs.id, bs_exp.id]
    db.commit()
    before = _freeze(db, env.oid)

    def gc(role: str, x: object = cid) -> httpx.Response:
        return _req(client, env, role, "get", f"/draft-cards/{x}")

    try:
        d = (ok := gc("emp_a")).json()
        assert ok.status_code == 200 and d["card_id"] == str(cid)
        assert d["goal_title"] == "联调" and d["note"] == "草案" and d["allow_elastic"]
        assert d["summary_lines"] == ["协作目标：G", "建议调整：A30%"]
        c0 = d["ops"][0]["commitment"]
        assert c0["person_name"] == env.refs["emp_a"][2] and c0["work_title"] == "联调"
        pv_js = {k: d[k] for k in ("goal_id", "ops", "note", "allow_elastic")}
        pj = _req(client, env, "emp_a", "post", "/patches/preview", json=pv_js).json()
        assert pj["committable"]
        assert (di_ := pj["diff_impact"]) is None or not di_["new_overloaded_weeks"]
        assert all(gc(r).status_code == 404 for r in ("emp_b1", "admin", "foreign"))
        assert all(gc("emp_a", x).status_code == 404 for x in (u(), cid_sh, cid_ex))
        real_read = store.messages_for

        def _read_fail(s: Session, row: Any, **kw: Any) -> Any:
            if row.id == bs_exp.id:
                raise SecretUnavailable()
            return real_read(s, row, **kw)

        with monkeypatch.context() as mp:
            mp.setattr(store, "messages_for", _read_fail)
            assert gc("emp_a").status_code == 200
        assert _freeze(db, env.oid) == before
    finally:
        for t_, vs in ((BotMessage, bm_ids), (BotSession, bs_ids)):
            db.exec(t_.__table__.delete().where(t_.id.in_(vs)))  # type: ignore[attr-defined]
        db.commit()


@pytest.mark.parametrize("kind", ["split_work", "merge_works"])
def test_cb4_visible_work_restructure_roundtrip(kind: str) -> None:
    p = Principal(ActorKind.USER, u(), u(), u(), False, frozenset())
    w: dict[str, Any] = {"work_id": "new", "goal_id": "g", "title": "New work"}
    w |= {"deliverable": "D", "window_start": "2026-12-07", "window_end": "2026-12-13"}
    op: dict[str, Any] = {"op": kind, "source_work_id": "w1", "new_works": [w]}
    if kind != "split_work":
        op = {"op": kind, "source_work_ids": ["w1", "w2"], "merged_work": w}
    vm, wt = queries.cp.VisibilityMode.DEPARTMENT_SCOPED, {"w1": "A", "w2": "B"}
    out, red = queries._redact_ops([op], p, vm, {}, False, p.user_id, wt)
    dec = queries.patch_codec.decode_patch
    assert not red and dec(list(out)) == dec([op])
    sw = kind == "split_work"
    ek, ev = ("work_title", "A") if sw else ("source_work_titles", ["A", "B"])
    assert out[0][ek] == ev


def test_r2_b3_person_collaboration_whitelist_strips_spoofed_names(
    env: _Env, db: Session
) -> None:
    ea_u, ea_e, nm = env.refs["emp_a"][:3]
    b1_e, b2_e = env.refs["emp_b1"][1], env.refs["emp_b2"][1]
    ea_p = get_org_principal(env.oid, db.get_one(User, ea_u), db)
    emps, vm = (
        queries._people(db, env.oid)[0],
        queries.cp.VisibilityMode.DEPARTMENT_SCOPED,
    )

    def _r(rt: str, s: UUID, t: UUID, k: str) -> dict[str, Any]:
        d = {"relation_id": str(u()), "relation_type": rt, "source_id": str(s)}
        d |= {"target_id": str(t), "kind": k, "work_id": str(env.w2)}
        d |= {"source_person_name": "伪S", "target_person_name": "伪T", "extra": "X"}
        return {"op": "add_relation", "relation": d}

    raw = [
        _r("person_collaboration", b1_e, ea_e, "co_create"),
        _r("person_collaboration", ea_e, b2_e, "co_create"),
        _r("person_collaboration", ea_e, ea_e, "co_create"),
        _r("work_dependency", env.w1, env.w2, "finish_to_start"),
    ]
    ro, red = queries._redact_ops(
        raw, ea_p, vm, emps, False, ea_u, {str(env.w2): "联调"}
    )
    r0, r1, r2, r3 = (x["relation"] for x in ro)
    assert red and r0["source_id"] == "redacted" and r0["target_person_name"] == nm
    assert r0["person_redacted"] is True
    assert not ({"relation_id", "extra", "source_person_name"} & set(r0))
    assert r1["source_person_name"] == nm and r1["target_id"] == "redacted"
    assert "target_person_name" not in r1 and "source_person_name" not in r3
    assert r2.get("relation_id") and r2["source_person_name"] == nm
    assert "person_redacted" not in r2


def test_r2_b2_preview_exclude_patch_id_semantic_guards(
    env: _Env, client: TestClient, db: Session
) -> None:
    ae, w2s, ow = env.refs["emp_a"][1], W2.isoformat(), env.refs["owner"][0]
    aid, op, g2, po = str(ae), _cm(ae, env.w2, 40), u(), u()
    gk = {"id": g2, "org_id": env.oid, "title": "他", "target_start": W1}
    gk |= {"target_end": W2_E, "status": cm.GoalStatus.ACTIVE, "owner_user_id": ow}
    db.add(cm.CollabGoal(**gk))
    db.flush()
    p_h, p_d = _mk_p(db, env, [op]), _mk_p(db, env, [_cm(ae, env.w2, 20)])
    pk = {"id": po, "org_id": env.oid, "goal_id": g2, "base_revision": 1}
    pk |= {"kind": cm.PatchKind.PROPOSE, "status": cm.PatchStatus.PENDING, "ops": [op]}
    hl = datetime.now(UTC) + timedelta(hours=24)
    db.add(
        cm.CollabPatch(
            **pk, proposed_by_user_id=env.refs["admin"][0], hold_expires_at=hl
        )
    )
    db.commit()

    def pv(ex: UUID | None = None) -> httpx.Response:
        b = {"goal_id": str(env.gid), "ops": [op]}
        if ex:
            b["exclude_patch_id"] = str(ex)
        return _req(client, env, "admin", "post", "/patches/preview", json=b)

    try:
        for bad in (u(), env.p_rej, env.p_exp, po, p_d):
            r = pv(bad)
            assert r.status_code == 422
            assert "invalid_exclude_patch_id" in r.json()["detail"]["codes"]
        _del_p(db, po)
        assert [aid, w2s] not in pv().json()["diff_impact"]["new_overloaded_weeks"]
        assert [aid, w2s] in pv(p_h).json()["diff_impact"]["new_overloaded_weeks"]
    finally:
        for pid in (p_h, p_d, po):
            _del_p(db, pid)
        db.exec(cm.CollabGoal.__table__.delete().where(cm.CollabGoal.id == g2))  # type: ignore[attr-defined]
        db.commit()


def test_r2_b1_redacted_draft_card_controlled_preview_and_submit(
    env: _Env, client: TestClient, db: Session
) -> None:
    _mode(db, env.oid, True, "open", "direct_consent")
    ea_u, ea_e, nm = env.refs["emp_a"][:3]
    b1_e, b2_e = env.refs["emp_b1"][1], env.refs["emp_b2"][1]
    ea_p = get_org_principal(env.oid, db.get_one(User, ea_u), db)
    gw, ww = u(), u()
    gk = {"id": gw, "org_id": env.oid, "title": "W", "target_start": W1}
    gk |= {"target_end": W1_E, "status": cm.GoalStatus.ACTIVE, "owner_user_id": ea_u}
    db.add(cm.CollabGoal(**gk))
    db.flush()
    wk = {"id": ww, "org_id": env.oid, "goal_id": gw, "title": "W", "deliverable": "D"}
    db.add(cm.CollabWork(**wk, window_start=W1, window_end=W1_E, allocation_percent=20))
    _cap(db, env.oid, b2_e, "manual")
    db.commit()
    w1d = {"start_date": W1.isoformat(), "end_date": W1_E.isoformat()}
    rl: dict[str, Any] = {"relation_id": str(u()), "kind": "co_create"}
    rl |= {"relation_type": "person_collaboration", "source_id": str(b1_e)}
    rl |= {"target_id": str(ea_e), "work_id": str(env.w1)}
    rl |= {"source_person_name": "伪乙", "target_person_name": "伪甲"}
    cmw = [_cm(e, env.w1, 20)["commitment"] | w1d for e in (b1_e, b2_e)]
    ops = [{"op": "upsert_commitment", "commitment": x} for x in cmw] + [
        {"op": "add_relation", "relation": rl}
    ]
    bs = store.create_session(db, ea_p, "web")
    bs_wh = store.create_session(db, ea_p, "web")
    cards, pid = list[Any](), None
    fn_a: dict[str, Any] = {"goal_id": str(env.gid), "ops": ops, "allow_elastic": True}
    fn_a["note"] = "GraphPatch 草稿"

    def mk(kw: dict[str, Any], target: BotSession = bs) -> UUID:
        res = collab_tools.call_collab_function(
            db, ea_p, "submit_patch_for_confirmation", kw, cards=cards
        )
        assert isinstance(res, dict) and "card_id" in res, res
        core._save(db, target, cards, None, ea_p)
        cards.clear()
        return UUID(str(res["card_id"]))

    try:
        wc = _cm(b1_e, ww, 20)["commitment"] | w1d
        wh_a = fn_a | {
            "goal_id": str(gw),
            "ops": [{"op": "upsert_commitment", "commitment": wc}],
        }
        c_wh = mk(wh_a, bs_wh)
        _mode(db, env.oid, True, "department_scoped", "direct_consent")
        db.commit()
        wh_sub = _req(client, env, "emp_a", "post", f"/draft-cards/{c_wh}/submit")
        assert wh_sub.status_code == 409
        assert "draft_preview_withheld" in wh_sub.json()["detail"]["codes"]
        cid = mk(fn_a)
        db.commit()

        def c(r: str, m: str, s: str = "") -> httpx.Response:
            return _req(client, env, r, m, f"/draft-cards/{cid}{s}")

        mr_u, q = f"/api/v1/bot/sessions/{bs.id}/messages", {"org_id": str(env.oid)}
        mr = client.get(mr_u, params=q, headers=env.refs["emp_a"][3])
        dc, pv = c("emp_a", "get"), c("emp_a", "post", "/preview")
        dcj, pvj = dc.json(), pv.json()
        assert mr.status_code == 200 and "collab_draft_payloads" not in mr.text
        assert dc.status_code == 200 and dcj["submittable"]
        assert dcj["note"] == "协作方案 草稿"
        ro = dcj["ops"][-1]["relation"]
        assert ro["source_id"] == "redacted" and ro["target_person_name"] == nm
        assert not ({"source_person_name", "extra"} & set(ro))
        assert pv.status_code == 200 and pvj["verdict"] == "feasible"
        assert pvj["is_feasible"] and pvj["has_redacted_cross_department"]
        for r in (mr, dc, pv):
            assert "伪乙" not in r.text and "伪甲" not in r.text
            _noleak(r.text, env, ("emp_b1", "emp_b2"))
        for role in ("emp_b1", "admin", "foreign"):
            assert {
                c(role, "post", s).status_code for s in ("/preview", "/submit")
            } <= {403, 404}
        sub = c("emp_a", "post", "/submit")
        sj = sub.json()
        pid = UUID(sj["id"])
        assert sub.status_code == 201 and sj["status"] == "pending"
        assert sj["has_redacted_cross_department"]
        _noleak(sub.text, env, ("emp_b1", "emp_b2"))
        _mode(db, env.oid, False)
        assert c("emp_a", "post", "/preview").status_code == 404
        _mode(db, env.oid, True, "department_scoped", "direct_consent")
        qbm = select(BotMessage).where(BotMessage.session_id == bs.id)
        for bm in db.exec(qbm).all():
            pl = json.loads(decrypt_secret(bm.ciphertext))
            pl["scope"]["is_org_admin"] = True
            bm.ciphertext = encrypt_secret(json.dumps(pl))
            db.add(bm)
        db.commit()
        assert (
            c("emp_a", "post", "/preview").status_code == 404
            and c("emp_a", "post", "/submit").status_code == 404
        )
    finally:
        db.rollback()
        if pid is not None:
            ae_t = AuditEvent.__table__  # type: ignore[attr-defined]
            db.exec(ae_t.delete().where(AuditEvent.target_id == str(pid)))
            _del_p(db, pid)
        sids = [bs.id, bs_wh.id]
        for tb, cond in (
            (BotMessage, col(BotMessage.session_id).in_(sids)),
            (BotSession, col(BotSession.id).in_(sids)),
            (cm.CollabWork, cm.CollabWork.id == ww),
            (cm.CollabGoal, cm.CollabGoal.id == gw),
        ):
            db.exec(tb.__table__.delete().where(cond))  # type: ignore[attr-defined]
        db.commit()
        _mode(db, env.oid, True)


@pytest.mark.parametrize("vis", ["department_scoped", "open"])
@pytest.mark.parametrize("role", ["owner", "emp_a", "mgr_b", "admin", "emp_b1"])
def test_nere1911_redacted_approval_nulls_id_and_dedups(
    env: _Env, client: TestClient, db: Session, vis: str, role: str
) -> None:
    """NERE-1911 / NERE-1962: redacted not_reached approvals null id/via/ids in both visibility modes."""
    b1u, b1 = env.refs["emp_b1"][:2]
    b2u, b2 = env.refs["emp_b2"][:2]
    mbu = env.refs["mgr_b"][0]
    ow_u = env.refs["owner"][0]
    p_dedup, p_grp, gid_b = u(), u(), u()
    grp_id = u()
    PK, PS = cm.PatchKind, cm.PatchStatus
    try:
        _mode(db, env.oid, True, vis)
        db.add(
            cm.CollabGoal(
                org_id=env.oid,
                id=gid_b,
                title="跨部目标",
                target_start=W1,
                target_end=W2_E,
                status=cm.GoalStatus.ACTIVE,
                owner_user_id=mbu,
            )
        )
        db.flush()
        db.add_all(
            [
                cm.CollabPatch(
                    org_id=env.oid,
                    id=p_dedup,
                    goal_id=env.gid,
                    kind=PK.PROPOSE,
                    status=PS.FAILED,
                    fail_reason="rejected",
                    ops=[_cm(b1, env.w2, 10), _cm(b2, env.w2, 10)],
                    proposed_by_user_id=ow_u,
                ),
                cm.CollabPatch(
                    org_id=env.oid,
                    id=p_grp,
                    goal_id=gid_b,
                    patch_group_id=grp_id,
                    kind=PK.PROPOSE,
                    status=PS.FAILED,
                    fail_reason="rejected",
                    ops=[_cm(b1, env.w2, 10)],
                    proposed_by_user_id=ow_u,
                ),
            ]
        )
        db.flush()
        a_b1 = CPA(
            org_id=env.oid,
            patch_id=p_dedup,
            approver_user_id=b1u,
            subject_employee_id=b1,
            approval_role=AR.SELF_CONSENT,
            decision=AD.REJECTED,
            reason="私人原因1",
        )
        a_b2 = CPA(
            org_id=env.oid,
            patch_id=p_dedup,
            approver_user_id=b2u,
            subject_employee_id=b2,
            approval_role=AR.SELF_CONSENT,
            decision=AD.REJECTED,
            reason="私人原因2",
        )
        a_go = CPA(
            org_id=env.oid,
            patch_id=p_grp,
            approver_user_id=mbu,
            subject_employee_id=None,
            approval_role=AR.GOAL_OWNER,
            decision=AD.REJECTED,
            reason="组拒绝理由",
        )
        db.add_all([a_b1, a_b2, a_go])
        db.commit()

        r_dedup = _req(client, env, role, "get", f"/patches/{p_dedup}")
        r_grp = _req(client, env, role, "get", f"/patches/{p_grp}")
        assert r_dedup.status_code == 200 and r_grp.status_code == 200
        d_json, g_json = r_dedup.json(), r_grp.json()
        d_apps, g_apps = d_json["approvals"], g_json["approvals"]
        if role == "emp_b1":
            assert len(d_apps) == 2
            own_ap = next(ap for ap in d_apps if not ap["is_redacted"])
            red_ap = next(ap for ap in d_apps if ap["is_redacted"])
            assert own_ap["id"] == str(a_b1.id) and own_ap["decision"] == "rejected"
            assert own_ap["reason"] == "私人原因1"
            assert red_ap["decision"] == "not_reached"
            assert red_ap["id"] is None and red_ap["via"] is None
            assert red_ap["approver_user_id"] is None
            assert red_ap["subject_employee_id"] is None
            assert red_ap["subject_employee_name"] is None
            assert str(a_b2.id) not in r_dedup.text
        else:
            assert len(d_apps) == 1
            ap = d_apps[0]
            assert ap["decision"] == "not_reached" and ap["is_redacted"] is True
            assert ap["id"] is None and ap["via"] is None
            assert ap["approver_user_id"] is None
            assert ap["subject_employee_id"] is None
            assert ap["subject_employee_name"] is None
            assert str(a_b1.id) not in r_dedup.text and str(a_b2.id) not in r_dedup.text
            if vis == "open" or role == "admin":
                assert d_json["has_redacted_cross_department"] is False

        assert len(g_apps) == 1
        gp_ap = g_apps[0]
        assert gp_ap["approval_role"] == "goal_owner"
        if role == "mgr_b":
            assert gp_ap["id"] == str(a_go.id) and gp_ap["decision"] == "rejected"
            assert gp_ap["is_redacted"] is False
        else:
            assert gp_ap["decision"] == "not_reached" and gp_ap["is_redacted"] is True
            assert gp_ap["id"] is None and gp_ap["via"] is None
            assert gp_ap["approver_user_id"] is None
            assert gp_ap["subject_employee_id"] is None
            assert gp_ap["subject_employee_name"] is None
            assert str(a_go.id) not in r_grp.text
    finally:
        db.rollback()
        for tb, cond in (
            (CPA, col(CPA.patch_id).in_([p_dedup, p_grp])),
            (cm.CollabPatch, col(cm.CollabPatch.id).in_([p_dedup, p_grp])),
            (cm.CollabGoal, cm.CollabGoal.id == gid_b),
        ):
            db.exec(tb.__table__.delete().where(cond))  # type: ignore[attr-defined]
        db.commit()
        _mode(db, env.oid, True)


def _spy_group_idx(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[dict[UUID, int | None], dict[UUID, int | None]]:
    seen_roles: dict[UUID, int | None] = {}
    seen_state: dict[UUID, int | None] = {}
    orig_roles = queries._pending_roles_for
    orig_state = commit_gate._approval_state

    def wrap_roles(*args: Any, **kwargs: Any) -> Any:
        seen_roles[args[2].id] = kwargs.get("group_idx")
        return orig_roles(*args, **kwargs)

    def wrap_state(*args: Any, **kwargs: Any) -> Any:
        seen_state[args[3].id] = kwargs.get("group_idx")
        return orig_state(*args, **kwargs)

    monkeypatch.setattr(queries, "_pending_roles_for", wrap_roles)
    monkeypatch.setattr(commit_gate, "_approval_state", wrap_state)
    return seen_roles, seen_state


def _new_goal_draft(emp_id: UUID) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    sw, ew = W2.isoformat(), W2_E.isoformat()
    ng = {"title": "联动新目标", "target_start": sw, "target_end": ew, "priority": 5}
    wk = {"work_id": "tw", "goal_id": "d", "title": "联调子项", "deliverable": "D"}
    w_op = {"op": "add_work", "work": wk | {"window_start": sw, "window_end": ew}}
    c_op = {
        "op": "upsert_commitment",
        "commitment": _cm(emp_id, env_w2 := UUID(int=0), 15)["commitment"]
        | {"work_id": "tw"},
    }
    del env_w2
    return ng, [w_op, c_op]


def test_nere1979_query_patches_group_index_ordering_and_isolation(
    env: _Env, client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    ow_u = env.refs["owner"][0]
    b1, b2 = env.refs["emp_b1"][1], env.refs["emp_b2"][1]
    ng, draft_ops = _new_goal_draft(b1)
    gid_a, gid_b = u(), u()
    a0 = u()
    a1, a2 = sorted([u(), u()])
    b0, b1_pid = u(), u()
    t0 = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)
    hl = datetime(2099, 1, 1, tzinfo=UTC)
    PK, PS = cm.PatchKind, cm.PatchStatus
    created = [a0, a1, a2, b0, b1_pid]
    try:
        db.add_all(
            [
                cm.CollabPatch(
                    id=a0,
                    org_id=env.oid,
                    goal_id=env.gid,
                    patch_group_id=gid_a,
                    kind=PK.PROPOSE,
                    status=PS.PENDING,
                    ops=[_cm(b1, env.w2, 10)],
                    proposed_by_user_id=ow_u,
                    created_at=t0,
                    hold_expires_at=hl,
                ),
                cm.CollabPatch(
                    id=a1,
                    org_id=env.oid,
                    goal_id=None,
                    new_goal_payload=ng,
                    patch_group_id=gid_a,
                    kind=PK.PROPOSE,
                    status=PS.PENDING,
                    ops=draft_ops,
                    proposed_by_user_id=ow_u,
                    created_at=t0 + timedelta(minutes=1),
                    hold_expires_at=hl,
                ),
                cm.CollabPatch(
                    id=a2,
                    org_id=env.oid,
                    goal_id=None,
                    new_goal_payload=ng,
                    patch_group_id=gid_a,
                    kind=PK.PROPOSE,
                    status=PS.PENDING,
                    ops=draft_ops,
                    proposed_by_user_id=ow_u,
                    created_at=t0 + timedelta(minutes=1),
                    hold_expires_at=hl,
                ),
                cm.CollabPatch(
                    id=b0,
                    org_id=env.oid,
                    goal_id=env.gid,
                    patch_group_id=gid_b,
                    kind=PK.PROPOSE,
                    status=PS.PENDING,
                    ops=[_cm(b1, env.w2, 10)],
                    proposed_by_user_id=ow_u,
                    created_at=t0 + timedelta(minutes=2),
                    hold_expires_at=hl,
                ),
                cm.CollabPatch(
                    id=b1_pid,
                    org_id=env.oid,
                    goal_id=env.gid,
                    patch_group_id=gid_b,
                    kind=PK.PROPOSE,
                    status=PS.PENDING,
                    ops=[_cm(b2, env.w2, 10)],
                    proposed_by_user_id=ow_u,
                    created_at=t0 + timedelta(minutes=3),
                    hold_expires_at=hl,
                ),
            ]
        )
        db.commit()
        seen_roles, seen_state = _spy_group_idx(monkeypatch)
        res = _req(
            client, env, "emp_b1", "get", "/patches", params={"status": "pending"}
        )
        assert res.status_code == 200
        for pid, idx in {a0: 0, a1: 1, a2: 2, b0: 0, b1_pid: 1}.items():
            assert seen_roles[pid] == idx
            assert seen_state[pid] == idx
        by_id = {item["id"]: item for item in res.json()}
        assert [m["patch_id"] for m in by_id[str(a0)]["group_members"]] == [
            str(a0),
            str(a1),
            str(a2),
        ]
        assert [m["patch_id"] for m in by_id[str(b0)]["group_members"]] == [
            str(b0),
            str(b1_pid),
        ]
        for pid in (a0, a1, a2, b0):
            assert by_id[str(pid)]["my_pending_roles"] == ["self_consent"]
        assert by_id[str(b1_pid)]["my_pending_roles"] == []
    finally:
        db.rollback()
        db.exec(
            cm.CollabPatch.__table__.delete().where(col(cm.CollabPatch.id).in_(created))  # type: ignore[attr-defined]
        )
        db.commit()


def test_nere1979_query_patches_skips_missing_holder_without_shifting_group_idx(
    env: _Env, client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    ow_u = env.refs["owner"][0]
    b1 = env.refs["emp_b1"][1]
    ng, draft_ops = _new_goal_draft(b1)
    gid_c = u()
    c0, c1, c2 = u(), u(), u()
    t0 = datetime(2026, 12, 7, 11, 0, tzinfo=UTC)
    hl = datetime(2099, 1, 1, tzinfo=UTC)
    PK, PS = cm.PatchKind, cm.PatchStatus
    created = [c0, c1, c2]
    try:
        db.add_all(
            [
                cm.CollabPatch(
                    id=c0,
                    org_id=env.oid,
                    goal_id=None,
                    new_goal_payload={},
                    patch_group_id=gid_c,
                    kind=PK.PROPOSE,
                    status=PS.PENDING,
                    ops=[_cm(b1, env.w2, 10)],
                    proposed_by_user_id=ow_u,
                    created_at=t0,
                    hold_expires_at=hl,
                ),
                cm.CollabPatch(
                    id=c1,
                    org_id=env.oid,
                    goal_id=None,
                    new_goal_payload=ng,
                    patch_group_id=gid_c,
                    kind=PK.PROPOSE,
                    status=PS.PENDING,
                    ops=draft_ops,
                    proposed_by_user_id=ow_u,
                    created_at=t0 + timedelta(minutes=1),
                    hold_expires_at=hl,
                ),
                cm.CollabPatch(
                    id=c2,
                    org_id=env.oid,
                    goal_id=env.gid,
                    patch_group_id=gid_c,
                    kind=PK.PROPOSE,
                    status=PS.PENDING,
                    ops=[_cm(b1, env.w2, 10)],
                    proposed_by_user_id=ow_u,
                    created_at=t0 + timedelta(minutes=2),
                    hold_expires_at=hl,
                ),
            ]
        )
        db.commit()
        seen_roles, seen_state = _spy_group_idx(monkeypatch)
        res = _req(
            client,
            env,
            "emp_b1",
            "get",
            "/patches",
            params={"patch_group_id": str(gid_c)},
        )
        assert res.status_code == 200
        rows = res.json()
        assert [row["id"] for row in rows] == [str(c2), str(c1)]
        for row in rows:
            assert [m["patch_id"] for m in row["group_members"]] == [str(c1), str(c2)]
            assert row["my_pending_roles"] == ["self_consent"]
        assert c0 not in seen_roles and c0 not in seen_state
        assert seen_roles[c1] == 1 and seen_state[c1] == 1
        assert seen_roles[c2] == 2 and seen_state[c2] == 2
    finally:
        db.rollback()
        db.exec(
            cm.CollabPatch.__table__.delete().where(col(cm.CollabPatch.id).in_(created))  # type: ignore[attr-defined]
        )
        db.commit()


def test_nere2712_preview_load_impact_matrix_group_and_redaction(
    env: _Env, client: TestClient, db: Session
) -> None:
    _mode(db, env.oid, True)
    ea, b1, b2 = (env.refs[k][1] for k in ("emp_a", "emp_b1", "emp_b2"))
    gp, before = {"goal_id": str(env.gid)}, _freeze(db, env.oid)

    def _pv(role: str, ops: list[Any]) -> httpx.Response:
        r = _req(client, env, role, "post", "/patches/preview", json=gp | {"ops": ops})
        assert r.status_code == 200, r.text
        return r

    # emp_a: 20% confirmed other load, no W2 commitment -> every row must be reported
    matrix = (
        (20, (20, 40, "regular", False, False)),
        (50, (20, 70, "regular", False, False)),
        (60, (20, 80, "elastic", True, False)),
        (90, (20, 110, "over_limit", True, True)),
    )
    for pct, exp in matrix:
        (li,) = _pv("admin", [_cm(ea, env.w2, pct)]).json()["load_impact"]
        got = tuple(
            li[k]
            for k in ("before_percent", "after_percent", "load_state")
            + ("exceeds_effective_cap", "exceeds_hard_cap")
        )
        assert got == exp, pct
        assert li["employee_id"] == str(ea) and not li["is_redacted"]
        assert li["week_start"] == W2.isoformat()

    # department_scoped: cross-department subjects collapse into one redacted row
    rd = _pv("emp_a", [_cm(b1, env.w2, 95), _cm(b2, env.w2, 95)])
    (red,) = rd.json()["load_impact"]
    assert red["is_redacted"] and red["load_state"] == "over_limit"
    assert red["employee_id"] is None and red["employee_name"] is None
    assert red["before_percent"] is None and red["after_percent"] is None
    assert rd.json()["has_redacted_cross_department"]
    _noleak(rd.text, env, ("emp_b1", "emp_b2"))

    # group preview shares the same projection (two members touching one person-week)
    gx, wx, ow_u = u(), u(), env.refs["owner"][0]
    gk = {"id": gx, "org_id": env.oid, "title": "ExtGrp", "owner_user_id": ow_u}
    wk = {
        "id": wx,
        "org_id": env.oid,
        "goal_id": gx,
        "title": "ExtW",
        "deliverable": "D",
    }
    db.add(
        cm.CollabGoal(
            **gk, target_start=W2, target_end=W2_E, status=cm.GoalStatus.ACTIVE
        )
    )
    db.flush()
    db.add(cm.CollabWork(**wk, window_start=W2, window_end=W2_E, allocation_percent=30))
    db.commit()
    try:
        ms = [
            {"goal_id": str(env.gid), "ops": [_cm(ea, env.w2, 20)]},
            {"goal_id": str(gx), "ops": [_cm(ea, wx, 30)]},
        ]
        rg = _req(
            client, env, "admin", "post", "/patch-groups/preview", json={"members": ms}
        )
        assert rg.status_code == 200, rg.text
        (gli,) = rg.json()["load_impact"]
        got = (gli["employee_id"], gli["before_percent"], gli["after_percent"])
        assert got == (str(ea), 20, 70) and gli["load_state"] == "regular"
    finally:
        for tbl, rid in ((cm.CollabWork, wx), (cm.CollabGoal, gx)):
            db.exec(tbl.__table__.delete().where(col(tbl.id) == rid))  # type: ignore[attr-defined]
        db.commit()
    assert _freeze(db, env.oid) == before


def test_nere2712_card_preview_helpers_are_read_only(env: _Env, db: Session) -> None:
    _mode(db, env.oid, True)
    ea = env.refs["emp_a"][1]
    adm_p = get_org_principal(env.oid, db.get_one(User, env.refs["admin"][0]), db)
    before = _freeze(db, env.oid)
    # plain over-capacity must not be inferred as critical-path displacement
    spec = {
        "work_id": str(env.w2),
        "employee_id": str(ea),
        "allocation_percent": 90,
        "start_date": W2.isoformat(),
        "end_date": W2_E.isoformat(),
    }
    imp = queries.preview_active_plan_displacement(
        adm_p, db, env.gid, {"add_commitments": [spec]}
    )
    assert imp is not None and not any(d.is_critical_path for d in imp[0])
    # an uncomputable preview is reported as None, never as an empty "verified" result
    assert (
        queries.preview_active_plan_displacement(
            adm_p, db, u(), {"add_commitments": [spec]}
        )
        is None
    )
    shift = {"work_updates": [{"id": str(env.w1), "window_start": W2.isoformat()}]}
    shift["work_updates"][0]["window_end"] = W2_E.isoformat()
    patch, wins = commit_gate.active_plan_changes_patch(db, env.oid, env.gid, shift)
    assert patch.ops == (sc.ShiftWorkWindow(str(env.w1), 7, shift_commitments=True),)
    assert wins == {}
    # end-only extension has no GraphPatch op: it travels as a window override
    ext = {"work_updates": [{"id": str(env.w1), "window_end": W2_E.isoformat()}]}
    patch, wins = commit_gate.active_plan_changes_patch(db, env.oid, env.gid, ext)
    assert wins == {str(env.w1): (W1, W2_E)}
    (implicit,) = [
        o.commitment for o in patch.ops if isinstance(o, sc.UpsertCommitment)
    ]
    assert (implicit.person_id, implicit.start_date, implicit.end_date) == (
        str(env.refs["emp_a"][1]),
        W1,
        W2_E,
    )
    # an explicit commitment update takes priority over the implicit retargeting
    cid = implicit.commitment_id
    cu = {"commitment_id": cid, "allocation_percent": 20, "end_date": W1_E.isoformat()}
    patch, _ = commit_gate.active_plan_changes_patch(
        db, env.oid, env.gid, ext | {"commitment_updates": [cu]}
    )
    (explicit,) = [
        o.commitment for o in patch.ops if isinstance(o, sc.UpsertCommitment)
    ]
    assert (explicit.commitment_id, explicit.allocation_percent) == (cid, 20)
    assert (explicit.start_date, explicit.end_date) == (W1, W1_E)
    assert _freeze(db, env.oid) == before


def test_nere2712_active_card_reports_end_only_resize_and_reads(
    env: _Env, db: Session
) -> None:
    """Gate 1 #1/#2: end-only resize still reports critical path; disclosed ids are read scope."""
    from app.domains.bot import plan_tools

    uid, eid, _, _ = env.refs["admin"]
    p = get_org_principal(env.oid, db.get_one(User, uid), db)
    wid = u()
    try:
        db.add(
            cm.CollabWork(
                id=wid,
                org_id=env.oid,
                goal_id=env.gid,
                title="Predecessor",
                deliverable="D",
                window_start=W1,
                window_end=W1_E,
            )
        )
        db.flush()
        rk, dk = cm.RelationKind.WORK_DEPENDENCY, cm.DependencyKind.FINISH_TO_START
        db.add(
            cm.CollabRelation(
                org_id=env.oid,
                goal_id=env.gid,
                relation_kind=rk,
                source_work_id=wid,
                target_work_id=env.w2,
                dependency_kind=dk,
            )
        )
        db.flush()
        bs = BotSession(org_id=env.oid, employee_id=eid, goal_id=env.gid, channel="web")
        cards: list[Any] = []
        reads: set[str] = set()
        args = {
            "action": "propose_plan_changes",
            "goal_id": str(env.gid),
            "summary": "Extend predecessor",
            "upsert_works": [{"id": str(wid), "window_end": W2_E.isoformat()}],
        }
        plan_tools.call_plan_canvas_ai(
            db, p, bs, args, cards=cards, on_read=reads.update
        )
        (impact,) = [d for d in cards[0].displaced_projects if d.goal_id == env.gid]
        assert (impact.is_critical_path, impact.delay_workdays) == (True, 3)
        assert not cards[0].impact_unverified
        # every disclosed safe-alternative employee is part of the persisted read scope
        for a in cards[0].safe_alternatives:
            if a.employee_id is not None:
                assert str(a.employee_id) in reads
    finally:
        db.rollback()


def test_nere2712_shift_card_reports_five_days_and_safe_candidate(
    env: _Env, db: Session
) -> None:
    """Gate 1 #3: exact 5-workday delay, missing owner approval and a real safe candidate."""
    from app.domains.bot import plan_tools

    _mode(db, env.oid, True)
    uid, eid, _, _ = env.refs["admin"]
    p = get_org_principal(env.oid, db.get_one(User, uid), db)
    bs = store.create_session(db, p, "web", goal_id=env.gid)  # commits: do it first
    original_end = db.get_one(cm.CollabGoal, env.gid).target_end
    try:
        # room after the project end so shift_week on the last work passes the bounds check
        goal = db.get_one(cm.CollabGoal, env.gid)
        goal.target_end = W2_E + timedelta(days=14)
        db.add(goal)
        cdf = capm.CapabilityDefinition
        cd = db.exec(
            select(cdf).where(cdf.org_id == env.oid, cdf.key == "backend")
        ).one()
        _cap(db, env.oid, eid, "jira", (cd.schema_version_id, cd.id))
        wk = {"org_id": env.oid, "employee_id": eid, "week_start": W2}
        db.add(cap.CapacityWeek(**wk, other_percent=10, confirmed_by_user_id=uid))
        db.flush()
        with Session(
            db.get_bind()
        ) as independent:  # temporary date must stay uncommitted
            assert (
                independent.get_one(cm.CollabGoal, env.gid).target_end == original_end
            )
        card = plan_tools.preview_stuck_action(db, p, bs, env.gid, env.w2, "shift_week")
        (impact,) = [d for d in card.displaced_projects if d.goal_id == env.gid]
        assert (impact.delay_workdays, impact.goal_owner_approval_missing) == (5, True)
        assert impact.is_critical_path and not card.impact_unverified
        assert any(
            a.employee_id == eid and a.available_percent == 60 and a.delay_workdays == 0
            for a in card.safe_alternatives
        )
        # the persisted card scope covers the disclosed alternative employee
        scope = store.messages_for(db, bs)[-1].payload["scope"]
        assert str(eid) in scope["collab_read_employee_ids"]
        # the goal owner is disclosed only by name, yet is tracked in the read scope
        assert str(env.refs["owner"][1]) in scope["collab_read_employee_ids"]
    finally:
        db.rollback()
    with Session(db.get_bind()) as independent:
        assert independent.get_one(cm.CollabGoal, env.gid).target_end == original_end


def test_preview_resize_extends_implicit_commitment(env: _Env, db: Session) -> None:
    """Gate 1 round 2 #1: a resized work retargets its implicit commitment in the after-state."""
    uid = env.refs["admin"][0]
    p = get_org_principal(env.oid, db.get_one(User, uid), db)
    old = db.exec(
        select(cm.CollabCommitment).where(
            cm.CollabCommitment.org_id == env.oid,
            cm.CollabCommitment.work_id == env.w1,
            cm.CollabCommitment.employee_id == env.refs["emp_a"][1],
        )
    ).one()
    patch, windows = commit_gate.active_plan_changes_patch(
        db,
        env.oid,
        env.gid,
        {"work_updates": [{"id": str(env.w1), "window_end": W2_E.isoformat()}]},
    )
    _, _, _, after = commit_gate.preview_patch_with_impact(
        p, db, env.gid, patch, work_windows=windows
    )
    edge = after.commitment(str(old.id))
    assert edge is not None
    assert (edge.start_date, edge.end_date, edge.allocation_percent) == (W1, W2_E, 30)


def test_collapsed_one_day_work_drops_implicit_commitment(
    env: _Env, db: Session
) -> None:
    """Gate 1 round 4: a collapsed one-day work must not be previewed as a plain shift."""
    uid = env.refs["admin"][0]
    p = get_org_principal(env.oid, db.get_one(User, uid), db)
    try:
        stage = cm.CollabWork(
            org_id=env.oid,
            goal_id=env.gid,
            title="Stage",
            deliverable="",
            is_stage=True,
            window_start=W1,
            window_end=W2_E,
        )
        db.add(stage)
        db.flush()
        work = db.get_one(cm.CollabWork, env.w1)
        cq = select(cm.CollabCommitment).where(
            cm.CollabCommitment.org_id == env.oid,
            cm.CollabCommitment.work_id == work.id,
        )
        old = db.exec(cq).one()
        work.parent_work_id = stage.id
        work.window_start = work.window_end = old.start_date = old.end_date = W2_E
        db.add_all([work, old])
        db.flush()
        spec = {
            "stage_updates": [{"id": str(stage.id), "window_end": W1_E.isoformat()}],
            "work_updates": [
                {
                    "id": str(work.id),
                    "window_start": W1_E.isoformat(),
                    "window_end": W1_E.isoformat(),
                    "stage_collapsed": True,
                }
            ],
        }
        patch, windows = commit_gate.active_plan_changes_patch(
            db, env.oid, env.gid, spec
        )
        _, _, _, after = commit_gate.preview_patch_with_impact(
            p, db, env.gid, patch, work_windows=windows
        )
        w_after = after.work(str(work.id))
        assert w_after is not None and w_after.window_end == W1_E
        assert after.commitment(str(old.id)) is None
    finally:
        db.rollback()


def test_nere2712_stored_card_hidden_when_displaced_project_loses_visibility(
    env: _Env, db: Session
) -> None:
    """Gate 1 round 2 #2: role, managed departments and employees unchanged, project moves."""
    from app.domains.bot.store import HIDDEN_REPLY
    from app.i18n import tr

    _mode(db, env.oid, True)
    ow_u = env.refs["owner"][0]
    p = get_org_principal(env.oid, db.get_one(User, ow_u), db)
    gx = u()
    gk = {"id": gx, "org_id": env.oid, "title": "MovesAway", "target_start": W2}
    gk |= {"target_end": W2_E, "owner_user_id": env.refs["emp_a"][0]}
    db.add(
        cm.CollabGoal(**gk, context_department_id=env.da, status=cm.GoalStatus.ACTIVE)
    )
    db.commit()
    try:
        bs = store.create_session(db, p, "web", goal_id=env.gid)
        card = {
            "type": "plan_change_card",
            "card_id": str(u()),
            "goal_id": str(env.gid),
        }
        card |= {"title": "t", "diffs": []}
        card["displaced_projects"] = [{"goal_id": str(gx), "project_name": "MovesAway"}]
        store.append_message(
            db,
            bs,
            "assistant",
            {"messages": [card], "scope": store.session_scope(db, p)},
        )
        db.commit()

        def _shown() -> bool:
            last = store.list_messages(db, p, bs.id)[-1].payload
            assert isinstance(last, dict)
            return any(m.get("type") == "plan_change_card" for m in last["messages"])

        assert _shown()  # visible: project belongs to the viewer's managed department
        g = db.get_one(cm.CollabGoal, gx)
        g.context_department_id = env.db_
        db.add(g)
        db.commit()
        assert not _shown()
        last = store.list_messages(db, p, bs.id)[-1].payload
        assert isinstance(last, dict) and tr(HIDDEN_REPLY) in str(last["messages"])
    finally:
        db.exec(cm.CollabGoal.__table__.delete().where(col(cm.CollabGoal.id) == gx))  # type: ignore[attr-defined]
        db.commit()


def test_displaced_projects_and_goal_owner_gate_nere2693(
    env: _Env, client: TestClient, db: Session
) -> None:
    def _p(role: str, path: str, body: dict[str, Any] | None = None) -> Any:
        return _req(client, env, role, "post", path, json=body)

    sh = {"op": "shift_work_window", "delta_days": 7, "shift_commitments": False}
    op_w2, gid_s = {**sh, "work_id": str(env.w2)}, str(env.gid)
    _mode(db, env.oid, True, "department_scoped")
    r0 = _p("mgr_b", "/patches/preview", {"goal_id": gid_s, "ops": [op_w2]})
    assert r0.status_code == 200 and r0.json()["displaced_projects"] == []
    pb = {"goal_id": gid_s, "ops": [op_w2], "allow_elastic": True}
    pv = _p("admin", "/patches/preview", pb)
    b = pv.json()
    dp = b["displaced_projects"][0]
    assert pv.status_code == 200 and not b["can_direct_commit"]
    assert dp["goal_id"] == gid_s and dp["is_critical_path"]
    assert dp["goal_owner_approval_missing"] and dp["delay_workdays"] >= 5
    assert "safe_alternatives" in b and "auto_execute" not in b
    pr = _p("admin", "/patches", {**pb, "kind": "propose"})
    pid = pr.json()["id"]
    created_pids: list[UUID] = [UUID(pid)]
    assert pr.status_code == 201 and pr.json()["status"] == "pending"
    assert pr.json()["displaced_projects"][0]["goal_owner_approval_missing"]
    assert (
        _p("admin", f"/patches/{pid}/decide", {"decision": "approved"}).status_code
        == 403
    )
    assert _p("admin", f"/patches/{pid}/withdraw").status_code == 200
    adm_u, adm_e = env.refs["admin"][0], env.refs["admin"][1]
    ow_u, ow_e, ea_e = env.refs["owner"][0], env.refs["owner"][1], env.refs["emp_a"][1]

    def _m(cls: type[Any], cols: str, *vals: Any) -> Any:
        row = cls(org_id=env.oid, **dict(zip(cols.split(), vals, strict=True)))
        db.add(row)
        return row

    gc = "title target_start target_end owner_user_id"
    g_ext = _m(cm.CollabGoal, gc, "ExtGoalB", W2, W2_E, ow_u)
    db.flush()
    wc = "goal_id title window_start window_end allocation_percent"
    w_ext = _m(cm.CollabWork, wc, g_ext.id, "ExtWorkB", W2, W2_E, 50)
    db.flush()
    cc = "goal_id work_id employee_id allocation_percent start_date end_date"
    c_ext = _m(cm.CollabCommitment, cc, g_ext.id, w_ext.id, ea_e, 50, W2, W2_E)
    w2_row = db.get(cm.CollabWork, env.w2)
    CD = capm.CapabilityDefinition
    cd = db.exec(select(CD).where(CD.org_id == env.oid)).first()
    assert w2_row is not None and cd is not None
    orig_w2_s, orig_w2_e = w2_row.window_start, w2_row.window_end
    w2_row.required_capabilities = [
        {"key": "backend", "minimum_level": "routine", "required": True}
    ]
    pvc = "subject_employee_id revision schema_version_id snapshot published_at published_by"
    cwc = "employee_id week_start other_percent confirmed_by_user_id"
    pvs, cws = [], []
    for eid, lvl in ((adm_e, "junior"), (ow_e, "routine")):
        cl = [{"id": str(u()), "capability_definition_id": str(cd.id), "level": lvl}]
        cl[0] |= {"assessment_status": "confirmed", "evidence": []}
        sn, pb_u = {"claims": cl}, {"actor_type": "user"}
        pvs.append(_m(ProfileVersion, pvc, eid, 1, cd.schema_version_id, sn, NOW, pb_u))
        cws.append(_m(cap.CapacityWeek, cwc, eid, W2, 10, adm_u))
    db.commit()
    try:
        pb2 = {"goal_id": gid_s, "ops": [_cm(ea_e, env.w2, 50)], "allow_elastic": False}
        pv_e = _p("admin", "/patches/preview", pb2)
        eb = pv_e.json()
        assert pv_e.status_code == 200
        assert str(g_ext.id) in {d["goal_id"] for d in eb["displaced_projects"]}
        alts = {a["employee_id"] for a in eb["safe_alternatives"]}
        assert str(adm_e) not in alts and str(ow_e) in alts
        pv_b = _p("mgr_b", "/patches/preview", pb2)
        assert pv_b.status_code == 200
        assert str(g_ext.id) not in {
            d["goal_id"] for d in pv_b.json()["displaced_projects"]
        }
        g_ops = [
            {"goal_id": gid_s, "ops": [op_w2]},
            {"goal_id": str(g_ext.id), "ops": [{**sh, "work_id": str(w_ext.id)}]},
        ]
        grp = _p("admin", "/patch-groups", {"members": g_ops, "allow_elastic": True})
        assert grp.status_code == 201 and grp.json()["status"] == "pending"
        mps = grp.json()["patches"]
        created_pids.extend(UUID(mp["id"]) for mp in mps)

        def _assert_unchanged() -> None:
            db.expire_all()
            w2_cur = db.get(cm.CollabWork, env.w2)
            we_cur = db.get(cm.CollabWork, w_ext.id)
            ce_cur = db.get(cm.CollabCommitment, c_ext.id)
            assert w2_cur is not None and w2_cur.window_start == orig_w2_s
            assert we_cur is not None and we_cur.window_start == W2
            assert ce_cur is not None and (ce_cur.start_date, ce_cur.end_date) == (
                W2,
                W2_E,
            )

        _assert_unchanged()
        r_first = _p(
            "owner", f"/patches/{mps[0]['id']}/decide", {"decision": "approved"}
        )
        assert r_first.status_code == 200 and r_first.json()["status"] == "pending"
        _assert_unchanged()
        r_second = _p(
            "owner", f"/patches/{mps[1]['id']}/decide", {"decision": "approved"}
        )
        assert r_second.status_code == 200 and r_second.json()["status"] == "committed"
        db.expire_all()
        w_after = db.get(cm.CollabWork, w_ext.id)
        assert w_after is not None and w_after.window_start == W2 + timedelta(days=7)
    finally:
        db.rollback()
        try:
            if (w2_c := db.get(cm.CollabWork, env.w2)) is not None:
                w2_c.window_start, w2_c.window_end = orig_w2_s, orig_w2_e
                w2_c.required_capabilities = []
                db.add(w2_c)
            for tbl, flt in (
                (ProfileVersion, col(ProfileVersion.id).in_([p.id for p in pvs])),
                (cap.CapacityWeek, col(cap.CapacityWeek.id).in_([c.id for c in cws])),
                (
                    cm.CollabPatchApproval,
                    col(cm.CollabPatchApproval.patch_id).in_(created_pids),
                ),
                (cm.CollabPatch, col(cm.CollabPatch.id).in_(created_pids)),
                (cm.CollabCommitment, cm.CollabCommitment.goal_id == g_ext.id),
                (cm.CollabWork, cm.CollabWork.goal_id == g_ext.id),
                (cm.CollabGoal, cm.CollabGoal.id == g_ext.id),
            ):
                db.exec(tbl.__table__.delete().where(flt))  # type: ignore[attr-defined]
            db.commit()
        except Exception:
            db.rollback()
            raise


def test_patch_detail_redacts_unloaded_external_owner_department_nere2693(
    env: _Env, client: TestClient, db: Session
) -> None:
    _mode(db, env.oid, True, "department_scoped")
    ow_u, mb_u, b1_e = env.refs["owner"][0], env.refs["mgr_b"][0], env.refs["emp_b1"][1]

    def _m(cls: type[Any], cols: str, *vals: Any) -> Any:
        row = cls(org_id=env.oid, **dict(zip(cols.split(), vals, strict=True)))
        db.add(row)
        return row

    gc = "title target_start target_end owner_user_id"
    g_b = _m(cm.CollabGoal, gc, "DeptBGoal", W2, W2_E, mb_u)
    g_vis = _m(cm.CollabGoal, gc, "DeptBVisGoal", W2, W2_E, mb_u)
    g_ext = _m(cm.CollabGoal, gc, "ExtSecretGoal", W2, W2_E, ow_u)
    db.flush()
    wc = "goal_id title window_start window_end allocation_percent"
    w_b = _m(cm.CollabWork, wc, g_b.id, "DeptBWork", W2, W2_E, 20)
    w_vis = _m(cm.CollabWork, wc, g_vis.id, "DeptBVisWork", W2, W2_E, 20)
    w_ext = _m(cm.CollabWork, wc, g_ext.id, "ExtSecretWork", W2, W2_E, 50)
    db.flush()
    cc = "goal_id work_id employee_id allocation_percent start_date end_date"
    _m(cm.CollabCommitment, cc, g_vis.id, w_vis.id, b1_e, 20, W2, W2_E)
    _m(cm.CollabCommitment, cc, g_ext.id, w_ext.id, b1_e, 50, W2, W2_E)
    pc = "goal_id kind status ops proposed_by_user_id base_revision hold_expires_at"
    p_row = _m(
        cm.CollabPatch,
        pc,
        g_b.id,
        cm.PatchKind.PROPOSE,
        cm.PatchStatus.PENDING,
        [_cm(b1_e, w_b.id, 50)],
        mb_u,
        1,
        NOW + timedelta(days=7),
    )
    db.commit()
    try:
        r_adm = _req(client, env, "admin", "get", f"/patches/{p_row.id}")
        assert r_adm.status_code == 200
        adm_ids = {d["goal_id"] for d in r_adm.json()["displaced_projects"]}
        assert {str(g_vis.id), str(g_ext.id)} <= adm_ids
        res = _req(client, env, "emp_b1", "get", f"/patches/{p_row.id}")
        assert res.status_code == 200 and "ExtSecretGoal" not in res.text
        disp_ids = {d["goal_id"] for d in res.json()["displaced_projects"]}
        assert str(g_vis.id) in disp_ids and str(g_ext.id) not in disp_ids
    finally:
        db.rollback()
        try:
            gids = [g_b.id, g_vis.id, g_ext.id]
            for tbl, flt in (
                (cm.CollabPatch, cm.CollabPatch.id == p_row.id),
                (cm.CollabCommitment, col(cm.CollabCommitment.goal_id).in_(gids)),
                (cm.CollabWork, col(cm.CollabWork.goal_id).in_(gids)),
                (cm.CollabGoal, col(cm.CollabGoal.id).in_(gids)),
            ):
                db.exec(tbl.__table__.delete().where(flt))  # type: ignore[attr-defined]
            db.commit()
        except Exception:
            db.rollback()
            raise


def _ext_goal(db: Session, env: _Env, owner_role: str, *, load: bool) -> cm.CollabGoal:
    """Flush an outside project of ``owner_role``; ``load`` adds 50% of emp_a in W2."""
    k: dict[str, Any] = {"org_id": env.oid, "target_start": W2, "target_end": W2_E}
    k |= {"title": "ExtGate", "owner_user_id": env.refs[owner_role][0]}
    g = cm.CollabGoal(**k, status=cm.GoalStatus.ACTIVE)
    db.add(g)
    db.flush()
    if load:
        wk = {"org_id": env.oid, "goal_id": g.id, "title": "ExtW"}
        w = cm.CollabWork(**wk, window_start=W2, window_end=W2_E, allocation_percent=50)
        db.add(w)
        db.flush()
        ck = {"org_id": env.oid, "goal_id": g.id, "work_id": w.id}
        ck |= {"employee_id": env.refs["emp_a"][1], "allocation_percent": 50}
        db.add(cm.CollabCommitment(**ck, start_date=W2, end_date=W2_E))
    return g


def _drop_patches(db: Session, gids: list[UUID], pids: list[UUID]) -> None:
    db.rollback()
    CC, W, G = cm.CollabCommitment, cm.CollabWork, cm.CollabGoal
    for tbl, flt in (
        (CC, col(CC.source_patch_id).in_(pids)),
        (CPA, col(CPA.patch_id).in_(pids)),
        (cm.CollabPatch, col(cm.CollabPatch.id).in_(pids)),
        (CC, col(CC.goal_id).in_(gids)),
        (W, col(W.goal_id).in_(gids)),
        (G, col(G.id).in_(gids)),
    ):
        db.exec(tbl.__table__.delete().where(flt))  # type: ignore[attr-defined]
    db.commit()


@pytest.mark.parametrize(
    "owner_role,delay",
    [
        pytest.param("mgr_b", 0, id="non_critical_external_no_false_gap"),
        pytest.param("mgr_b", 3, id="critical_external_owner_missing"),
        pytest.param("admin", 3, id="critical_external_owned_by_proposer"),
    ],
)
def test_displaced_external_owner_gate_nere2750(
    env: _Env,
    client: TestClient,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    owner_role: str,
    delay: int,
) -> None:
    """CB2: the preview flag and the server commit gate agree for outside projects."""
    _mode(db, env.oid, True, "department_scoped")
    g = _ext_goal(db, env, owner_role, load=True)
    db.commit()
    real = commit_gate.preview_patch_with_impact

    def _delayed(*a: Any, **kw: Any) -> Any:
        pv, diff, bh, after = real(*a, **kw)
        if diff is not None and delay:
            gi = sc.GoalImpact(str(g.id), W2_E, W2_E + timedelta(days=delay), delay)
            diff = replace(diff, goal_impacts=(*diff.goal_impacts, gi))
        return pv, diff, bh, after

    monkeypatch.setattr(commit_gate, "preview_patch_with_impact", _delayed)
    ops = [_cm(env.refs["emp_a"][1], env.w2, 20)]
    body = {"goal_id": str(env.gid), "ops": ops, "allow_elastic": True}
    pids: list[UUID] = []
    gap = owner_role != "admin" and delay > 0
    try:
        pv = _req(client, env, "admin", "post", "/patches/preview", json=body)
        ext = [d for d in pv.json()["displaced_projects"] if d["goal_id"] == str(g.id)]
        assert pv.status_code == 200 and len(ext) == 1
        assert ext[0]["goal_owner_approval_missing"] is gap
        pr = _req(
            client, env, "admin", "post", "/patches", json={**body, "kind": "propose"}
        )
        assert pr.status_code == 201
        pids.append(UUID(pid := pr.json()["id"]))
        url, dec = f"/patches/{pid}/decide", {"decision": "approved"}
        first = _req(client, env, "owner", "post", url, json=dec)
        assert first.status_code == 200 and first.json()["status"] == "pending"
        before = _freeze(db, env.oid)
        last = _req(client, env, "emp_a", "post", url, json=dec)
        if gap:
            assert last.status_code == 409
            assert last.json()["detail"]["codes"] == ["goal_owner_approval_required"]
            assert _freeze(db, env.oid) == before  # zero writes, patch stays pending
        else:
            assert last.status_code == 200 and last.json()["status"] == "committed"
    finally:
        _drop_patches(db, [g.id], pids)


@pytest.mark.parametrize(
    "owner_role,delay,in_group",
    [
        pytest.param("mgr_b", 3, False, id="outside_critical_owner_missing"),
        pytest.param("mgr_b", 3, True, id="covered_as_group_member"),
    ],
)
def test_external_goal_owner_gate_matrix_nere2750(
    env: _Env,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    owner_role: str,
    delay: int,
    in_group: bool,
) -> None:
    g = _ext_goal(db, env, owner_role, load=False)
    adm_u = env.refs["admin"][0]
    proposer = get_org_principal(env.oid, db.get_one(User, adm_u), db)
    gi = sc.GoalImpact(str(g.id), W2_E, W2_E + timedelta(days=delay), delay)
    diff = sc.ImpactDiff((), (gi,), 0, (), (), (), (), ())
    for fn in ("preview_patch_with_impact", "preview_patch_group_with_impact"):
        monkeypatch.setattr(commit_gate, fn, lambda *a, **k: (None, diff, None, None))
    prs = [
        cm.CollabPatch(id=u(), org_id=env.oid, goal_id=x, proposed_by_user_id=adm_u)
        for x in ([env.gid, g.id] if in_group else [env.gid])
    ]
    pts = [sc.GraphPatch(ops=()) for _ in prs]
    gate = commit_gate._enforce_external_goal_owner_gate
    if in_group:
        gate(db, prs, pts, proposer, False, NOW)
        return
    with pytest.raises(commit_gate.PatchValidationFailed) as ei:
        gate(db, prs, pts, proposer, False, NOW)
    assert ei.value.codes == ("goal_owner_approval_required",)


@pytest.mark.parametrize("delay", [0, 3])
def test_external_gate_resolves_real_same_goal_group_nere2750(
    env: _Env, db: Session, monkeypatch: pytest.MonkeyPatch, delay: int
) -> None:
    """all_or_nothing publish makes same-goal groups; the gate must compute, not skip."""
    g = _ext_goal(db, env, "mgr_b", load=False)
    adm_u, ea = env.refs["admin"][0], env.refs["emp_a"][1]
    proposer = get_org_principal(env.oid, db.get_one(User, adm_u), db)
    real = commit_gate.preview_patch_group_with_impact

    def _delayed(*a: Any, **kw: Any) -> Any:
        pv, diff, bh, after = real(*a, **kw)
        gi = sc.GoalImpact(str(g.id), W2_E, W2_E + timedelta(days=delay), delay)
        return pv, replace(diff, goal_impacts=(*diff.goal_impacts, gi)), bh, after

    monkeypatch.setattr(commit_gate, "preview_patch_group_with_impact", _delayed)
    pk: dict[str, Any] = {
        "org_id": env.oid,
        "goal_id": env.gid,
        "kind": cm.PatchKind.PROPOSE,
    }
    prs = [cm.CollabPatch(id=u(), proposed_by_user_id=adm_u, **pk) for _ in range(2)]
    pts = [
        sc.GraphPatch(
            ops=(
                sc.UpsertCommitment(
                    sc.CommitmentEdge(str(u()), str(ea), str(env.w2), 10, W2, W2_E)
                ),
            )
        )
        for _ in prs
    ]
    gate = commit_gate._enforce_external_goal_owner_gate
    if delay:
        with pytest.raises(commit_gate.PatchValidationFailed) as ei:
            gate(db, prs, pts, proposer, True, NOW)
        assert ei.value.codes == ("goal_owner_approval_required",)
    else:
        gate(db, prs, pts, proposer, True, NOW)


@pytest.mark.parametrize("approver,missing", [("emp_a", True), ("owner", False)])
def test_goal_owner_gap_ignores_invalid_history_row_nere2750(
    env: _Env, client: TestClient, db: Session, approver: str, missing: bool
) -> None:
    """CB2: an APPROVED row by a non-eligible user must not clear the missing flag."""
    _mode(db, env.oid, True, "department_scoped")
    sh = {"op": "shift_work_window", "delta_days": 7, "shift_commitments": False}
    body = {"goal_id": str(env.gid), "ops": [{**sh, "work_id": str(env.w2)}]}
    pids: list[UUID] = []
    try:
        js = {**body, "allow_elastic": True, "kind": "propose"}
        pr = _req(client, env, "admin", "post", "/patches", json=js)
        assert pr.status_code == 201
        pids.append(UUID(pid := pr.json()["id"]))
        ak = {"org_id": env.oid, "patch_id": pids[0], "approval_role": AR.GOAL_OWNER}
        db.add(CPA(**ak, approver_user_id=env.refs[approver][0], decision=AD.APPROVED))
        db.commit()
        res = _req(client, env, "admin", "get", f"/patches/{pid}")
        dps = [
            d for d in res.json()["displaced_projects"] if d["goal_id"] == str(env.gid)
        ]
        assert len(dps) == 1 and dps[0]["goal_owner_approval_missing"] is missing
    finally:
        _drop_patches(db, [], pids)


W3 = W2 + timedelta(days=7)


@pytest.mark.parametrize(
    "works,x_listed,chains",
    [
        pytest.param(
            ((W2, W2_E, 30), (W2, W2_E, 30)), False, False, id="same_week_30_30"
        ),
        pytest.param(
            ((W2, W2_E, 30), (W2, W2_E, 10)), True, False, id="same_week_boundary"
        ),
        pytest.param(
            ((W1, W1_E, 30), (W2, W2_E, 30)), True, False, id="separate_weeks"
        ),
        # the same two works in the conflict chains of two weeks: 15+15 per week, not 60
        pytest.param(
            ((W1, W2_E, 15), (W1, W2_E, 15)), True, True, id="chains_count_work_once"
        ),
        # W2 has no demand and no confirmed week: it must not disqualify anyone
        pytest.param(
            ((W1, W1_E, 30), (W3, W3 + timedelta(days=4), 30)),
            True,
            False,
            id="unaffected_week_ignored",
        ),
    ],
)
def test_safe_alternative_sums_same_week_demand_nere2750(
    env: _Env,
    db: Session,
    works: tuple[tuple[date, date, int], ...],
    x_listed: bool,
    chains: bool,
) -> None:
    """CB5: X (admin) has 40% free, Y (owner) 70%; works in one week add up."""
    _mode(db, env.oid, True, "department_scoped")
    (adm_u, adm_e), ow_e = env.refs["admin"][:2], env.refs["owner"][1]
    CD = capm.CapabilityDefinition
    cd = db.exec(select(CD).where(CD.org_id == env.oid)).first()
    assert cd is not None
    cl = {"capability_definition_id": str(cd.id), "level": "routine", "evidence": []}
    cl |= {"assessment_status": "confirmed"}
    for eid, other in ((adm_e, 30), (ow_e, 0)):
        pk = {"subject_employee_id": eid, "revision": 1, "published_at": NOW}
        pk |= {"schema_version_id": cd.schema_version_id}
        snap = {"claims": [{**cl, "id": str(u())}]}
        db.add(ProfileVersion(org_id=env.oid, **pk, snapshot=snap, published_by={}))
        for wk in {wk for s, e, _ in works for wk in sc.iter_weeks(s, e)}:
            ck = {"employee_id": eid, "week_start": wk, "confirmed_by_user_id": adm_u}
            db.add(cap.CapacityWeek(org_id=env.oid, **ck, other_percent=other))
    g = _ext_goal(db, env, "admin", load=False)  # rolled back by the autouse fixture
    ws = [
        cm.CollabWork(org_id=env.oid, goal_id=g.id, title=f"W{i}", window_start=s)
        for i, (s, _, _) in enumerate(works)
    ]
    for w, (_, e, pct) in zip(ws, works, strict=True):
        w.window_end, w.allocation_percent = e, pct
    db.add_all(ws)
    db.flush()
    p = get_org_principal(env.oid, db.get_one(User, adm_u), db)
    wi = tuple(sc.WorkImpact(str(w.id), str(g.id), 2, 0, w.window_end, ()) for w in ws)
    ch: tuple[Any, ...] = ()
    if chains:  # only conflict chains, each week naming every work
        ids, wi = tuple(str(w.id) for w in ws), ()
        ea = str(env.refs["emp_a"][1])
        ch = tuple(
            outputs.ResourceConflictChainOut(ea, wk, ids, 30, 70, False)
            for wk in (W1, W2)
        )
    gi = (sc.GoalImpact(str(g.id), W2_E, W2_E + timedelta(days=3), 3),)
    diff = outputs.ImpactDiffOut(wi, gi, 0, (), ch, (), (), ())
    emps, u_map = queries._people(db, env.oid)
    vis = queries._setup(p, db, None)
    kw: dict[str, Any] = {"touched_by_goal": {}, "now": NOW}
    _, alts = queries._build_displaced_and_alternatives(
        p, db, vis, emps, u_map, False, diff, **kw
    )
    got = {a.employee_id for a in alts}
    assert ow_e in got and (adm_e in got) is x_listed
