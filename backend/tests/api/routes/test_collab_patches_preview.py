"""Spec-First API & domain tests (C1, C3-C6) for Patch queries & preview."""

from __future__ import annotations

from collections.abc import Generator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, col, select

from app.authz.principal import Principal
from app.core.db import engine
from app.core.security import create_access_token
from app.domains.audit.models import ActorKind, AuditEvent
from app.domains.capability import models as capm
from app.domains.capacity import models as cap
from app.domains.collab import commit_gate, queries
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


@dataclass(frozen=True, slots=True)
class _Ref:
    uid: UUID
    eid: UUID
    name: str
    hdr: dict[str, str]


class _Env:
    def __init__(self) -> None:
        self.oid, self.foid, self.da, self.db_ = u(), u(), u(), u()
        self.url = f"/api/v1/orgs/{self.oid}/collab"
        self.refs: dict[str, _Ref] = {}
        self.gid, self.w1, self.w2 = u(), u(), u()
        self.p_rej, self.p_mrej, self.p_pend, self.p_exp = u(), u(), u(), u()


def _emp(db: Session, oid: UUID, did: UUID, nm: str, rg: Any = None) -> _Ref:
    uid, eid, ml = u(), u(), f"p-{u().hex[:8]}@t.local"
    db.add(User(id=uid, username=ml, email=ml, hashed_password="x"))
    db.flush()
    db.add(om.Employee(org_id=oid, id=eid, department_id=did, display_name=nm))
    mem = om.OrgMembership(org_id=oid, user_id=uid, employee_id=eid)
    db.add(mem)
    db.flush()
    if rg:
        rk: dict[str, Any] = {"membership_id": mem.id, "role": rg[0]}
        db.add(om.RoleGrant(org_id=oid, **rk, department_id=rg[1]))
    tok = create_access_token(uid, expires_delta=timedelta(minutes=30))
    return _Ref(uid, eid, nm, {"Authorization": f"Bearer {tok}"})


def _cm(eid: UUID, wid: UUID, pct: int) -> dict[str, Any]:
    s, ed = W2.isoformat(), W2_E.isoformat()
    c: dict[str, Any] = {"commitment_id": str(u()), "person_id": str(eid)}
    c |= {"work_id": str(wid), "allocation_percent": pct, "start_date": s}
    return {"op": "upsert_commitment", "commitment": c | {"end_date": ed}}


def _cap(db: Session, oid: UUID, eid: UUID, sv: UUID, cd: UUID, s: str) -> None:
    rf, ES = f"{eid.hex[:6]}-{s}", em.EvidenceStatus
    ek: dict[str, Any] = {"org_id": oid, "subject_employee_id": eid, "source": s}
    ek |= {"source_ref": rf, "title": rf, "content": {"k": "v"}, "content_hash": rf}
    ek |= {"kind": em.EvidenceKind.SELF_REPORT, "visibility": em.Visibility.RESTRICTED}
    ev = em.Evidence(**ek, provenance={}, status=ES.ACTIVE, occurred_at=NOW)
    db.add(ev)
    db.flush()
    cl: list[Any] = [{"id": str(u()), "capability_definition_id": str(cd)}]
    cl[0] |= {"level": "routine", "assessment_status": "confirmed"}
    cl[0]["evidence"] = [{"id": str(ev.id)}]
    pk: dict[str, Any] = {"org_id": oid, "subject_employee_id": eid, "revision": 1}
    pk |= {"schema_version_id": sv, "snapshot": {"claims": cl}, "published_at": NOW}
    db.add(ProfileVersion(**pk, published_by={"actor_type": "user"}))


@pytest.fixture(scope="module")
def env() -> Generator[_Env]:
    e = _Env()
    with Session(engine) as db:
        ex_uids = set(db.exec(select(User.id)).all())
        for oid, sl, nm in ((e.oid, "cp", "CollabPatch"), (e.foid, "pf", "Foreign")):
            db.add(om.Organization(id=oid, slug=f"{sl}-{oid.hex[:6]}", name=nm))
        db.flush()
        D, CS = om.Department, cap.CapacitySetting
        df = D(org_id=e.foid, name="ForeignDept")
        for kw in ({"id": e.da, "name": "A"}, {"id": e.db_, "name": "B"}):
            db.add(D(org_id=e.oid, **kw))
        db.add(df)
        db.flush()
        A, M = om.Role.ORG_ADMIN, om.Role.DEPT_MANAGER
        specs = (
            ("admin", e.oid, e.da, "管理员甲", (A, None)),
            ("owner", e.oid, e.da, "目标负责人乙", (M, e.da)),
            ("mgr_b", e.oid, e.db_, "目标经理丙", (M, e.db_)),
            ("emp_a", e.oid, e.da, "同部员工丁", None),
            ("emp_b1", e.oid, e.db_, "跨部员工己", None),
            ("emp_b2", e.oid, e.db_, "跨部员工庚", None),
            ("foreign", e.foid, df.id, "外租户辛", (A, None)),
        )
        for k, oid, did, nm, rg in specs:
            e.refs[k] = _emp(db, oid, did, nm, rg)
        u0, uf = e.refs["admin"].uid, e.refs["foreign"].uid
        for oid, uid in ((e.oid, u0), (e.foid, uf)):
            db.add(CS(org_id=oid, enabled=True, updated_by_user_id=uid))

        def m(cls: type[Any], cols: str, *vals: Any) -> Any:
            row = cls(org_id=e.oid, **dict(zip(cols.split(), vals, strict=True)))
            db.add(row)
            return row

        CSV, CD = capm.CapabilitySchemaVersion, capm.CapabilityDefinition
        sv = m(CSV, "version status", 1, capm.SchemaStatus.ACTIVE)
        db.flush()
        lv = [{"key": k, "label": k, "description": k} for k in ("junior", "routine")]
        cdc = "schema_version_id key name level_rubric"
        cd = m(CD, cdc, sv.id, "backend", "B", {"levels": lv})
        db.flush()
        for k in ("emp_b1", "emp_b2"):
            _cap(db, e.oid, e.refs[k].eid, sv.id, cd.id, "jira")
        cwc = "employee_id week_start other_percent confirmed_by_user_id"
        for k in ("emp_a", "emp_b1", "emp_b2"):
            for ws in (W1, W2):
                m(cap.CapacityWeek, cwc, e.refs[k].eid, ws, 20, u0)
        CG, CW, CR = cm.CollabGoal, cm.CollabWork, cm.CollabRelation
        CC, CP, CPA = cm.CollabCommitment, cm.CollabPatch, cm.CollabPatchApproval
        ow_u, ea_u = e.refs["owner"].uid, e.refs["emp_a"].uid
        gc = "id title target_start target_end status owner_user_id"
        m(CG, gc, e.gid, "联调", W1, W2_E, cm.GoalStatus.ACTIVE, ow_u)
        db.flush()
        wc = "id goal_id title window_start window_end allocation_percent"
        m(CW, wc, e.w1, e.gid, "底座", W1, W1_E, 30)
        m(CW, wc, e.w2, e.gid, "联调", W2, W2_E, 40)
        db.flush()
        rc = "goal_id relation_kind source_work_id target_work_id dependency_kind"
        rk, dk = cm.RelationKind.WORK_DEPENDENCY, cm.DependencyKind.FINISH_TO_START
        m(CR, rc, e.gid, rk, e.w1, e.w2, dk)
        cc = "goal_id work_id employee_id allocation_percent start_date end_date"
        for wid, k, pct, s, ed in (
            (e.w1, "emp_a", 30, W1, W1_E),
            (e.w2, "emp_b1", 40, W2, W2_E),
            (e.w2, "emp_b2", 35, W2, W2_E),
        ):
            m(CC, cc, e.gid, wid, e.refs[k].eid, pct, s, ed)

        b1, b2 = e.refs["emp_b1"].eid, e.refs["emp_b2"].eid
        rl: dict[str, Any] = {"relation_id": str(u()), "kind": "co_create"}
        rl |= {"relation_type": "person_collaboration", "work_id": str(e.w2)}
        rl |= {"source_id": str(b1), "target_id": str(b2)}
        fb: dict[str, Any] = {"op": "inject_rt_feedback", "kind": "leave"}
        fb |= {"person_id": str(b1), "week_start": W2.isoformat()}
        fb["capacity_deduction_percent"] = 30
        po: list[Any] = [_cm(b1, e.w2, 15), _cm(b2, e.w2, 20)]
        po += [{"op": "add_relation", "relation": rl}, fb]
        PK, PS = cm.PatchKind, cm.PatchStatus
        tf, to = datetime(2099, 1, 1, tzinfo=UTC), datetime(2020, 1, 1, tzinfo=UTC)
        pc = "id goal_id kind status fail_reason ops proposed_by_user_id "
        pc += "hold_expires_at"
        c10, c20 = [_cm(b1, e.w2, 10)], [_cm(b1, e.w2, 20)]
        for row in (
            (e.p_rej, e.gid, PK.PROPOSE, PS.FAILED, "rejected", c20, ow_u, None),
            (e.p_mrej, e.gid, PK.PROPOSE, PS.FAILED, "rejected", c10, ea_u, None),
            (e.p_pend, e.gid, PK.ADJUST, PS.PENDING, None, po, ea_u, tf),
            (e.p_exp, e.gid, PK.ADJUST, PS.PENDING, None, c10, ow_u, to),
        ):
            m(CP, pc, *row)
        db.flush()
        ac = "patch_id approver_user_id subject_employee_id approval_role decision reason"
        AR, AD = cm.ApprovalRole, cm.ApprovalDecision
        b1u, mbu = e.refs["emp_b1"].uid, e.refs["mgr_b"].uid
        for row in (
            (e.p_rej, b1u, b1, AR.SELF_CONSENT, AD.REJECTED, "个人家庭原因"),
            (e.p_mrej, mbu, b1, AR.MANAGER_OF_PERSON, AD.REJECTED, "排期冲突"),
        ):
            m(CPA, ac, *row)
        db.commit()
    try:
        yield e
    finally:
        with Session(engine) as db:
            delete_test_organization(db, e.oid, e.foid)
            cleanup_new_users(db, ex_uids)
            db.commit()


def _mode(
    db: Session, oid: UUID, en: bool, vis: str = "department_scoped", **kw: Any
) -> None:
    q = select(cap.CapacitySetting).where(cap.CapacitySetting.org_id == oid)
    row = db.exec(q).one()
    row.enabled, row.visibility_mode = en, cap.VisibilityMode(vis)
    db.add(row)
    if (eid := kw.get("eid")) is not None:
        ev = db.exec(
            select(em.Evidence).where(col(em.Evidence.subject_employee_id) == eid)
        ).one()
        ev.source = kw["src"]
        db.add(ev)
    db.commit()


def _noleak(text: str, env: _Env, keys: tuple[str, ...]) -> None:
    for k in keys:
        assert str(env.refs[k].eid) not in text and env.refs[k].name not in text


def _freeze(db: Session, oid: UUID) -> tuple[tuple[str, ...], ...]:
    db.expire_all()
    ms: tuple[type[Any], ...] = (cm.CollabGoal, cm.CollabWork, cm.CollabRelation)
    ms += (cm.CollabCommitment, cm.CollabPatch, cm.CollabPatchApproval, AuditEvent)

    def _d(m: Any) -> tuple[str, ...]:
        q = select(m).where(col(m.org_id) == oid).order_by(col(m.id))
        return tuple(r.model_dump_json() for r in db.exec(q).all())

    return tuple(_d(m) for m in ms)


def _req(c: TestClient, env: _Env, r: str, m: str, p: str, **kw: Any) -> httpx.Response:
    return getattr(c, m)(f"{env.url}{p}", headers=env.refs[r].hdr, **kw)


@pytest.mark.parametrize(
    ("role", "sees"),
    [("emp_b1", True), ("owner", False), ("mgr_b", False), ("admin", False)],
)
def test_c1_self_consent_rejection_redacted(
    env: _Env, client: TestClient, role: str, sees: bool
) -> None:
    rl = _req(client, env, role, "get", "/patches", params={"goal_id": str(env.gid)})
    rd = _req(client, env, role, "get", f"/patches/{env.p_rej}")
    assert rl.status_code == 200 and rd.status_code == 200
    pl = next(x for x in rl.json() if x["id"] == str(env.p_rej))
    exp = ("rejected", "个人家庭原因", False) if sees else ("not_reached", None, True)
    for body, raw in ((pl, rl.text), (rd.json(), rd.text)):
        app = body["approvals"][0]
        assert (app["decision"], app["reason"], app["is_redacted"]) == exp
        if not sees:
            assert body["fail_reason"] == "not_reached"
            assert "个人家庭原因" not in raw and "rejected" not in str(body)
    assert sees or "rejected" not in rd.text
    mr = _req(client, env, role, "get", f"/patches/{env.p_mrej}")
    ap0 = mr.json()["approvals"][0]
    assert mr.status_code == 200 and mr.json()["fail_reason"] == "rejected"
    assert ap0["decision"] == "rejected" and not ap0["is_redacted"]


def test_c3_department_scoped_and_open_mode(
    env: _Env, client: TestClient, db: Session
) -> None:
    hid = ("emp_b1", "emp_b2")
    rp = _req(client, env, "emp_a", "get", f"/patches/{env.p_pend}")
    assert rp.status_code == 200 and rp.json()["has_redacted_cross_department"]
    _noleak(rp.text, env, hid)
    up = [op for op in rp.json()["ops"] if op["op"] == "upsert_commitment"]
    assert len(up) == 1 and up[0]["commitment"]["person_id"] == "redacted"
    assert "allocation_percent" not in up[0]["commitment"]
    assert "capacity_deduction_percent" not in rp.text
    rm = _req(client, env, "mgr_b", "get", f"/patches/{env.p_pend}")
    b1, b2 = env.refs["emp_b1"].eid, env.refs["emp_b2"].eid
    assert rm.status_code == 200 and rm.json()["proposed_by_user_id"] is None
    assert str(b1) in rm.text and str(b2) in rm.text

    def _pv(ops: list[Any]) -> httpx.Response:
        js = {"goal_id": str(env.gid), "ops": ops}
        return _req(client, env, "emp_a", "post", "/patches/preview", json=js)

    pv1 = _pv([_cm(b1, env.w2, 40)])
    assert pv1.status_code == 200 and pv1.json()["feasibility"]["withheld"]
    assert pv1.json()["diff_impact"] is None
    _noleak(pv1.text, env, hid)
    try:
        _mode(db, env.oid, True, "department_scoped", eid=b2, src="git")
        pv2 = _pv([_cm(b1, env.w2, 40), _cm(b2, env.w2, 20)])
        p2j = pv2.json()
        assert pv2.status_code == 200 and not p2j["feasibility"]["withheld"]
        assert p2j["has_redacted_cross_department"] and p2j["diff_impact"]
        assert p2j["feasibility"]["matched_count"] is None
        _noleak(pv2.text, env, hid)
        _mode(db, env.oid, True, "open")
        ro = _req(client, env, "emp_a", "get", f"/patches/{env.p_pend}")
        rj = ro.json()
        assert ro.status_code == 200 and not rj["has_redacted_cross_department"]
        assert str(b1) in ro.text and str(b2) in ro.text
    finally:
        _mode(db, env.oid, True, "department_scoped", eid=b2, src="jira")


def test_c4_preview_zero_db_writes(env: _Env, client: TestClient, db: Session) -> None:
    before = _freeze(db, env.oid)
    ops = [{"op": "shift_work_window", "work_id": str(env.w1), "delta_days": 7}]
    js: dict[str, Any] = {"goal_id": str(env.gid), "ops": ops, "note": "沙盒顺延"}
    ok = _req(client, env, "admin", "post", "/patches/preview", json=js)
    b = ok.json()
    assert ok.status_code == 200 and b["diff_impact"]["max_cascade_delay_days"] >= 7
    assert b["graph_fingerprint"] and _freeze(db, env.oid) == before
    assert any(ap["approval_role"] == "goal_owner" for ap in b["expected_approvals"])
    rm_op = [{"op": "remove_commitment", "commitment_id": f"{u()}::hold::x"}]
    miss_op = [{"op": "shift_work_window", "work_id": str(u()), "delta_days": 3}]
    g = str(env.gid)
    bad = ((g, [{"op": "unknown"}], 422), (g, rm_op, 422), (g, miss_op, 409))
    for gid, bops, code in bad + ((str(u()), ops, 404),):
        js_b = {"goal_id": gid, "ops": bops}
        res = _req(client, env, "admin", "post", "/patches/preview", json=js_b)
        assert res.status_code == code and _freeze(db, env.oid) == before
        if code == 409:
            assert res.json()["detail"]["message"] == "沙盒变更无法应用，请核对后重试"


def test_c5_c6_cross_tenant_disabled_and_pending_for_me(
    env: _Env, client: TestClient, db: Session
) -> None:
    pv_in = {"goal_id": str(env.gid), "ops": []}
    calls = (("get", "/patches", None), ("get", f"/patches/{env.p_pend}", None))
    calls += (("post", "/patches/preview", pv_in),)

    def _404(bo: UUID, role: str) -> None:
        h = env.refs[role].hdr
        for mth, pth, js in calls:
            kw: dict[str, Any] = {"headers": h, **({"json": js} if js else {})}
            r = getattr(client, mth)(f"/api/v1/orgs/{bo}/collab{pth}", **kw)
            assert r.status_code == 404

    for bo in (env.oid, u()):
        _404(bo, "foreign")
    fr = env.refs["foreign"]
    fp = Principal(ActorKind.USER, env.foid, fr.uid, fr.eid, True, frozenset())
    pi = queries.PatchPreviewInput(goal_id=env.gid, ops=[])
    pfn: tuple[tuple[Any, tuple[Any, ...]], ...] = (
        (queries.list_patches, ()),
        (queries.get_patch_detail, (env.p_pend,)),
        (queries.preview_goal_patch, (pi,)),
    )
    for fn, args in pfn:
        with pytest.raises(CollabForbidden) as exc:
            fn(fp, db, *args, org_id=env.oid)
        assert exc.value.status_code == 403

    def _pids(role: str, **ps: Any) -> set[str]:
        r = _req(client, env, role, "get", "/patches", params=ps)
        return {x["id"] for x in r.json()}

    assert _pids("emp_a", pending_for_me=True) == set()
    assert str(env.p_pend) not in _pids("admin", pending_for_me=True)
    assert _pids("admin", pending_for_me=True, status="committed") == set()
    sw = Principal.system_worker(env.oid)
    assert queries.list_patches(sw, db, pending_for_me=True) == []
    for role in ("owner", "mgr_b", "emp_b1", "emp_b2"):
        ids = _pids(role, pending_for_me=True)
        assert {str(env.p_pend)} <= ids and not ({str(env.p_exp), str(env.p_rej)} & ids)
    ak: dict[str, Any] = {"org_id": env.oid, "patch_id": env.p_pend}
    ak |= {"approver_user_id": env.refs["owner"].uid}
    ak |= {"approval_role": cm.ApprovalRole.GOAL_OWNER}
    ap = cm.CollabPatchApproval(**ak, decision=cm.ApprovalDecision.APPROVED)
    db.add(ap)
    db.commit()
    try:
        assert str(env.p_pend) not in _pids("owner", pending_for_me=True)
        assert str(env.p_pend) in _pids("emp_b2", pending_for_me=True)
    finally:
        db.delete(ap)
        db.commit()
    assert _req(client, env, "admin", "get", f"/patches/{u()}").status_code == 404
    with pytest.raises(commit_gate.CollabNotFound):
        queries.get_patch_detail(fp, db, u())
    _mode(db, env.oid, False)
    try:
        _404(env.oid, "admin")
    finally:
        _mode(db, env.oid, True)
