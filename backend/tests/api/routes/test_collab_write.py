"""Spec-First API & Postgres concurrency tests (C1-C6) for collab write & settings."""

from __future__ import annotations

from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from threading import Barrier
from typing import Any, cast
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, select

from app.authz.deps import get_org_principal
from app.authz.principal import Principal
from app.core.db import engine
from app.core.security import create_access_token
from app.domains import scheduling_core as sc
from app.domains.audit.models import ActorKind, AuditEvent
from app.domains.capability import models as capm
from app.domains.capacity import models as cap
from app.domains.change_request.models import ProfileChangeRequest
from app.domains.collab import models as cm
from app.domains.collab import queries as q
from app.domains.collab.tracking import refresh_tracking_for_org
from app.domains.evidence import models as em
from app.domains.inbox.models import InboxItem, InboxTargetType
from app.domains.org import models as om
from app.domains.profile.models import ProfileVersion
from app.domains.work.models import Task
from app.main import app
from app.models import User
from tests.utils.org import cleanup_new_users, delete_test_organization

W1, W1_E = date(2026, 12, 7), date(2026, 12, 11)
W2, W2_E = date(2026, 12, 14), date(2026, 12, 18)
NOW, u = datetime(2026, 12, 7, 9, 0, tzinfo=UTC), uuid4
CS, CWk = cap.CapacitySetting, cap.CapacityWeek
CP, CC = cm.CollabPatch, cm.CollabCommitment
FB = "员工高质量完成跨部门协同交付与核心接口联调，按计划达成里程碑目标。"


class _Env:
    def __init__(self) -> None:
        self.oid, self.foid, self.noid = u(), u(), u()
        self.da, self.db_ = u(), u()
        self.url = f"/api/v1/orgs/{self.oid}/collab"
        self.h: dict[str, dict[str, str]] = {}
        self.eid: dict[str, UUID] = {}
        self.uid: dict[str, UUID] = {}
        self.gm, self.gr, self.gr2 = u(), u(), u()
        self.w1, self.w2, self.wr, self.wr2 = u(), u(), u(), u()
        self.ca, self.cd = u(), u()


def _emp(db: Session, oid: UUID, did: UUID, nm: str, rg: Any) -> tuple[UUID, UUID, str]:
    uid, eid, ml = u(), u(), f"cw-{u().hex[:8]}@t.local"
    db.add(User(id=uid, username=ml, email=ml, hashed_password="x"))
    db.add(om.Employee(org_id=oid, id=eid, department_id=did, display_name=nm))
    db.flush()
    mem = om.OrgMembership(org_id=oid, user_id=uid, employee_id=eid)
    db.add(mem)
    db.flush()
    if rg:
        r_r, r_d = rg
        db.add(
            om.RoleGrant(org_id=oid, membership_id=mem.id, role=r_r, department_id=r_d)
        )
    return uid, eid, create_access_token(uid, expires_delta=timedelta(minutes=30))


def _op(eid: UUID, wid: UUID, pct: int) -> dict[str, Any]:
    cm_d = {
        "commitment_id": str(u()),
        "person_id": str(eid),
        "work_id": str(wid),
        "allocation_percent": pct,
        "start_date": W2.isoformat(),
        "end_date": W2_E.isoformat(),
    }
    return {"op": "upsert_commitment", "commitment": cm_d}


def _q[T](db: Session, cls: type[T], **flt: Any) -> list[T]:
    m = cast(Any, cls)
    q = select(m)
    for k, v in flt.items():
        q = q.where(getattr(m, k) == v)
    return list(db.exec(q).all())


@pytest.fixture(scope="module")
def env() -> Generator[_Env]:
    e = _Env()
    with Session(engine) as db:
        ex_uids = set(db.exec(select(User.id)).all())
        for oid, sl, nm in (
            (e.oid, "cw", "W"),
            (e.foid, "cwf", "F"),
            (e.noid, "cwn", "N"),
        ):
            db.add(om.Organization(id=oid, slug=f"{sl}-{oid.hex[:6]}", name=nm))
        db.flush()
        D = om.Department
        for did, nm in ((e.da, "A"), (e.db_, "B")):
            db.add(D(org_id=e.oid, id=did, name=nm))
        db.add(df := D(org_id=e.foid, name="ForeignDept"))
        db.add(dn := D(org_id=e.noid, name="UnconfDept"))
        db.flush()
        A, M = om.Role.ORG_ADMIN, om.Role.DEPT_MANAGER
        specs: tuple[tuple[str, UUID, UUID, str, Any], ...] = (
            ("admin", e.oid, e.da, "管理员", (A, None)),
            ("owner", e.oid, e.da, "目标主", (M, e.da)),
            ("mgr_b", e.oid, e.db_, "B经理", (M, e.db_)),
            ("emp_a", e.oid, e.da, "A员工", None),
            ("emp_b1", e.oid, e.db_, "B员工1", None),
            ("emp_b2", e.oid, e.db_, "B员工2", None),
            ("emp_b3", e.oid, e.db_, "B员工3", None),
            ("foreign", e.foid, df.id, "外租户", (A, None)),
            ("n_adm", e.noid, dn.id, "未配管理员", (A, None)),
        )
        for k, oid, did, nm, rg in specs:
            uid, eid, tok = _emp(db, oid, did, nm, rg)
            e.uid[k], e.eid[k], e.h[k] = uid, eid, {"Authorization": f"Bearer {tok}"}
        u0 = e.uid["admin"]
        db.add(CS(org_id=e.oid, enabled=True, updated_by_user_id=u0))
        db.add(CS(org_id=e.foid, enabled=True, updated_by_user_id=e.uid["foreign"]))

        def m(cls: type[Any], cols: str, *vals: Any) -> Any:
            row = cls(org_id=e.oid, **dict(zip(cols.split(), vals, strict=True)))
            db.add(row)
            return row

        sv = m(
            capm.CapabilitySchemaVersion, "version status", 1, capm.SchemaStatus.ACTIVE
        )
        db.flush()
        lv = [{"key": "routine", "label": "routine", "description": "routine"}]
        cd_c = "schema_version_id key name level_rubric"
        m(capm.CapabilityDefinition, cd_c, sv.id, "backend", "B", {"levels": lv})
        gc = "id title target_start target_end status owner_user_id"
        m(cm.CollabGoal, gc, e.gm, "G1", W1, W2_E, cm.GoalStatus.ACTIVE, e.uid["owner"])
        m(cm.CollabGoal, gc, e.gr, "G2", W1, W2_E, cm.GoalStatus.ACTIVE, e.uid["mgr_b"])
        m(
            cm.CollabGoal,
            gc,
            e.gr2,
            "G3",
            W1,
            W2_E,
            cm.GoalStatus.ACTIVE,
            e.uid["mgr_b"],
        )
        db.flush()
        wc = "id goal_id title window_start window_end allocation_percent"
        m(cm.CollabWork, wc, e.w1, e.gm, "W1", W1, W1_E, 30)
        m(cm.CollabWork, wc, e.w2, e.gm, "W2", W2, W2_E, 40)
        m(cm.CollabWork, wc, e.wr, e.gr, "WR", W2, W2_E, 40)
        m(cm.CollabWork, wc, e.wr2, e.gr2, "WR2", W2, W2_E, 40)
        db.flush()
        cwc = "employee_id week_start other_percent confirmed_by_user_id"
        for k in ("emp_b1", "emp_b2", "emp_b3"):
            for ws in (W1, W2):
                m(CWk, cwc, e.eid[k], ws, 20, u0)
        cc = "id goal_id work_id employee_id allocation_percent start_date end_date status closed_at"
        b1 = e.eid["emp_b1"]
        m(CC, cc, e.ca, e.gm, e.w1, b1, 10, W1, W1_E, cm.CommitmentStatus.ACTIVE, None)
        m(CC, cc, e.cd, e.gm, e.w1, b1, 10, W1, W1_E, cm.CommitmentStatus.DONE, NOW)
        db.commit()

    try:
        yield e
    finally:
        with Session(engine) as db:
            delete_test_organization(db, e.oid, e.foid, e.noid)
            cleanup_new_users(db, ex_uids)
            db.commit()


def _mode(db: Session, oid: UUID, app_m: str = "manager_routed") -> None:
    r = _q(db, CS, org_id=oid)[0]
    r.visibility_mode = cap.VisibilityMode.DEPARTMENT_SCOPED
    r.approval_mode = cap.ApprovalMode(app_m)
    db.add(r)
    db.commit()


def _call(
    c: TestClient, env: _Env, r: str, m: str, p: str, js: Any = None
) -> httpx.Response:
    kw: dict[str, Any] = {"headers": env.h[r]} | (
        {"json": js} if js is not None else {}
    )
    return cast(httpx.Response, getattr(c, m)(f"{env.url}{p}", **kw))


def test_c1_c2_self_approval_and_rejection_isolation(
    env: _Env, client: TestClient, db: Session
) -> None:
    b1 = env.eid["emp_b1"]

    def post(r: str, p: str, js: Any = None) -> httpx.Response:
        return _call(client, env, r, "post", p, js)

    _mode(db, env.oid, "direct_consent")

    try:
        assert (
            post(
                "owner", "/patches", {"goal_id": str(env.gm), "ops": [{"op": "bad"}]}
            ).status_code
            == 422
        )
        assert (
            post(
                "owner", "/patches", {"goal_id": str(u()), "ops": [_op(b1, env.w2, 20)]}
            ).status_code
            == 404
        )
        res = post(
            "owner",
            "/patches",
            {"goal_id": str(env.gm), "ops": [_op(b1, env.w2, 20)], "note": "C1C2"},
        )
        assert res.status_code == 201 and res.json()["status"] == "pending"
        pid = res.json()["id"]

        for dec in ("approved", "rejected"):
            assert (
                post(
                    "owner",
                    f"/patches/{pid}/decide",
                    {"decision": dec, "reason": "合成"},
                ).status_code
                == 403
            )
        assert (
            pr := db.get(CP, UUID(pid))
        ) is not None and pr.status == cm.PatchStatus.PENDING

        for bad in ({}, {"reason": None}, {"reason": ""}, {"reason": "   "}):
            rj = post(
                "emp_b1", f"/patches/{pid}/decide", {"decision": "rejected", **bad}
            )
            assert rj.status_code == 422  # NERE-2779: blank reason keeps the hold
        db.expire_all()
        assert db.get(CP, UUID(pid)).status == cm.PatchStatus.PENDING

        tbls = (em.Evidence, ProfileChangeRequest, ProfileVersion)
        before = tuple(len(_q(db, m, org_id=env.oid)) for m in tbls)
        sec = "个人健康及家庭原因不便加班"
        rj = post(
            "emp_b1", f"/patches/{pid}/decide", {"decision": "rejected", "reason": sec}
        )
        assert rj.status_code == 200 and rj.json()["status"] == "failed"
        a0 = rj.json()["approvals"][0]
        assert (
            a0["decision"] == "rejected"
            and a0["reason"] == sec
            and not a0["is_redacted"]
        )

        db.expire_all()
        assert tuple(len(_q(db, m, org_id=env.oid)) for m in tbls) == before
        for role in ("owner", "mgr_b", "admin"):
            rv = _call(client, env, role, "get", f"/patches/{pid}")
            assert (
                rv.status_code == 200
                and sec not in rv.text
                and "rejected" not in rv.text
            )
            jv = rv.json()
            assert jv["fail_reason"] == "not_reached"
            assert jv["approvals"][0]["decision"] == "not_reached"
            assert (
                jv["approvals"][0]["reason"] is None
                and jv["approvals"][0]["is_redacted"]
            )
    finally:
        _mode(db, env.oid)


def test_c3_concurrent_quota_race_and_commit_failure(
    env: _Env, client: TestClient, db: Session
) -> None:
    b2, b3, bar = env.eid["emp_b2"], env.eid["emp_b3"], Barrier(2)

    def _race(gid: UUID, wid: UUID) -> tuple[int, str | None]:
        with TestClient(app) as c:
            bar.wait(timeout=10)
            p = {"goal_id": str(gid), "ops": [_op(b3, wid, 40)]}
            res = _call(c, env, "mgr_b", "post", "/patches", p)
            return (
                res.status_code,
                res.json().get("id") if res.status_code == 201 else None,
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_race, env.gr2, env.wr2)
        f2 = pool.submit(_race, env.gr, env.wr)
        results = [f1.result(timeout=15), f2.result(timeout=15)]
    assert sorted(code for code, _ in results) == [201, 409]
    win_id = next(pid for code, pid in results if code == 201 and pid is not None)
    dec = _call(
        client,
        env,
        "emp_b3",
        "post",
        f"/patches/{win_id}/decide",
        {"decision": "approved"},
    )
    assert dec.status_code == 200 and dec.json()["status"] == "committed"
    db.expire_all()
    cmts = _q(db, CC, org_id=env.oid, employee_id=b3)
    assert len(cmts) == 1 and cmts[0].allocation_percent == 40

    def post(r: str, p: str, js: Any = None) -> httpx.Response:
        return _call(client, env, r, "post", p, js)

    r1 = post(
        "owner", "/patches", {"goal_id": str(env.gm), "ops": [_op(b2, env.w2, 40)]}
    )
    assert r1.status_code == 201 and (p_id := r1.json()["id"])
    assert (
        post(
            "owner", "/patches", {"goal_id": str(env.gm), "ops": [_op(b2, env.w2, 20)]}
        ).status_code
        == 409
    )
    assert (
        post(
            "mgr_b", f"/patches/{p_id}/decide", {"decision": "approved", "reason": " "}
        ).status_code
        == 200
    )
    wk = _q(db, CWk, org_id=env.oid, employee_id=b2, week_start=W2)[0]
    wk.other_percent = 50
    db.add(wk)
    db.commit()

    try:
        assert (
            post(
                "emp_b2", f"/patches/{p_id}/decide", {"decision": "approved"}
            ).status_code
            == 409
        )
        db.expire_all()
        assert (
            pr := db.get(CP, UUID(p_id))
        ) is not None and pr.status == cm.PatchStatus.FAILED
    finally:
        wk.other_percent = 20
        db.add(wk)
        db.commit()


def test_c4_completion_feedback_guards_and_evidence(
    env: _Env, client: TestClient, db: Session
) -> None:
    js = {"text": FB, "capability_keys": ["backend"]}

    def fb(r: str, cid: UUID) -> int:
        return _call(
            client, env, r, "post", f"/commitments/{cid}/feedback", js
        ).status_code

    assert fb("mgr_b", env.ca) == 409
    assert fb("emp_b1", env.cd) == 403
    assert fb("owner", env.cd) == 403
    assert fb("mgr_b", env.cd) == 201
    db.expire_all()
    evs = _q(db, em.Evidence, org_id=env.oid, source_ref=str(env.cd))
    assert len(evs) == 1 and evs[0].source == em.ASSIGNMENT_FEEDBACK_SOURCE
    assert fb("mgr_b", env.cd) == 409


def test_c5_collab_settings_permissions_and_isolation(
    env: _Env, client: TestClient, db: Session
) -> None:
    nb, nh = f"/api/v1/orgs/{env.noid}/collab", env.h["n_adm"]
    rd = client.get(f"{nb}/settings", headers=nh)
    exp = {
        "enabled": False,
        "visibility_mode": "department_scoped",
        "approval_mode": "manager_routed",
    }
    assert rd.status_code == 200 and rd.json() == exp
    assert (
        client.post(
            f"{nb}/patches", headers=nh, json={"goal_id": str(u()), "ops": []}
        ).status_code
        == 404
    )
    assert (
        client.put(
            f"{nb}/settings",
            headers=nh,
            json={"visibility_mode": "open", "approval_mode": "manager_routed"},
        ).status_code
        == 200
    )

    upd = {"visibility_mode": "open", "approval_mode": "direct_consent"}
    for role in ("emp_a", "mgr_b"):
        assert _call(client, env, role, "put", "/settings", upd).status_code == 403
    cs = _q(db, CS, org_id=env.oid)[0]
    cs.requester_policy, cs.default_allocation_cap_percent = (
        cap.RequesterPolicy.MANAGERS,
        80,
    )
    db.add(cs)
    db.commit()

    try:
        rk = _call(client, env, "admin", "put", "/settings", upd)
        assert rk.status_code == 200 and rk.json() == {"enabled": True, **upd}
        db.expire_all()
        cs2 = _q(db, CS, org_id=env.oid)[0]
        assert cs2.enabled and cs2.requester_policy == cap.RequesterPolicy.MANAGERS
        assert cs2.default_allocation_cap_percent == 80
        assert (
            len(_q(db, AuditEvent, org_id=env.oid, action="collab.settings_updated"))
            == 1
        )
    finally:
        cs = _q(db, CS, org_id=env.oid)[0]
        cs.requester_policy, cs.default_allocation_cap_percent = (
            cap.RequesterPolicy.EVERYONE,
            70,
        )
        db.add(cs)
        db.commit()
        _mode(db, env.oid)


def test_c6_withdraw_and_expired_authz_order(
    env: _Env, client: TestClient, db: Session
) -> None:
    def psc(r: str, p: str, js: Any = None) -> int:
        return _call(client, env, r, "post", p, js).status_code

    p_js = {"goal_id": str(env.gm), "ops": [_op(env.eid["emp_b2"], env.w2, 40)]}
    r1 = _call(client, env, "owner", "post", "/patches", p_js)
    assert r1.status_code == 201 and (pid := r1.json()["id"])
    for role in ("emp_a", "mgr_b"):
        assert psc(role, f"/patches/{pid}/withdraw") == 403
    assert db.get(CP, UUID(pid)).status == cm.PatchStatus.PENDING  # type: ignore[union-attr]

    wd = _call(client, env, "owner", "post", f"/patches/{pid}/withdraw")
    assert wd.status_code == 200 and wd.json()["status"] == "withdrawn"
    assert wd.json()["hold_expires_at"] is None
    assert (
        len(
            _q(
                db,
                AuditEvent,
                org_id=env.oid,
                action="collab.patch_withdrawn",
                target_id=pid,
            )
        )
        == 1
    )
    assert psc("owner", f"/patches/{pid}/withdraw") == 409

    r2 = _call(client, env, "owner", "post", "/patches", p_js)
    assert r2.status_code == 201 and (pid2 := r2.json()["id"])
    pr2 = db.get(CP, UUID(pid2))
    assert pr2 is not None
    pr2.hold_expires_at = datetime(2020, 1, 1, tzinfo=UTC)
    db.add(pr2)
    db.commit()

    for r, p, js in (
        ("owner", f"/patches/{pid2}/decide", {"decision": "approved"}),
        ("emp_a", f"/patches/{pid2}/decide", {"decision": "approved"}),
        ("emp_a", f"/patches/{pid2}/withdraw", None),
    ):
        assert psc(r, p, js) == 403
    db.expire_all()
    assert db.get(CP, UUID(pid2)).status == cm.PatchStatus.PENDING  # type: ignore[union-attr]
    assert not _q(
        db, AuditEvent, org_id=env.oid, action="collab.patch_failed", target_id=pid2
    )

    assert psc("emp_b2", f"/patches/{pid2}/decide", {"decision": "approved"}) == 409
    db.expire_all()
    pr_f = db.get(CP, UUID(pid2))
    assert (
        pr_f is not None
        and pr_f.status == cm.PatchStatus.FAILED
        and pr_f.fail_reason == "expired"
    )
    evs = _q(
        db, AuditEvent, org_id=env.oid, action="collab.patch_failed", target_id=pid2
    )
    assert (
        len(evs) == 1
        and evs[0].actor_type == ActorKind.SYSTEM_WORKER
        and evs[0].actor_id is None
    )
    assert psc("foreign", "/patches", {"goal_id": str(env.gm), "ops": []}) == 404


def test_cb7_allow_elastic_persists_and_blocks_escalation(
    env: _Env, client: TestClient, db: Session
) -> None:
    b3, g = env.eid["emp_b3"], str(env.gm)

    wk = _q(db, CWk, org_id=env.oid, employee_id=b3, week_start=W2)[0]
    cmts = _q(db, CC, org_id=env.oid, employee_id=b3)
    used = wk.other_percent + sum(
        c.allocation_percent for c in cmts if c.end_date >= W2
    )
    el_pct, rg_pct, orig_other = 80 - used, 70 - used, wk.other_percent

    def h(r: str, m: str, pt: str, js: Any = None) -> httpx.Response:
        return _call(client, env, r, m, pt, js)

    def prop(el: bool, pct: int = el_pct, **kw: Any) -> httpx.Response:
        js = {"goal_id": g, "ops": [_op(b3, env.w2, pct)], "allow_elastic": el, **kw}
        return h("owner", "post", "/patches", js)

    def dec(r: str, pid: str, **kw: Any) -> httpx.Response:
        return h(r, "post", f"/patches/{pid}/decide", {"decision": "approved", **kw})

    def clean(pid: str) -> None:
        db.exec(CC.__table__.delete().where(CC.source_patch_id == UUID(pid)))  # type: ignore[attr-defined]
        db.commit()

    try:
        _mode(db, env.oid, "manager_routed")
        pid = (rp := prop(True, note="弹性")).json()["id"]
        assert rp.status_code == 201 and rp.json()["allow_elastic"]
        rv = h("mgr_b", "get", f"/patches/{pid}").json()
        meta = {"op": "patch_meta", "note_redacted": True, "allow_elastic": True}
        assert rv["allow_elastic"] and meta in rv["ops"]
        assert dec("emp_b3", pid).status_code == 200
        rj = (rf := dec("mgr_b", pid)).json()
        assert (
            rf.status_code == 200
            and rj["status"] == "committed"
            and rj["allow_elastic"]
        )
        clean(pid)

        _mode(db, env.oid, "direct_consent")
        dc_id = (rdc := prop(True)).json()["id"]
        assert rdc.status_code == 201
        assert (rr := dec("emp_b3", dc_id)).status_code == 200
        assert rr.json()["status"] == "committed"
        clean(dc_id)

        ne_id = (rne := prop(False, pct=rg_pct)).json()["id"]
        assert rne.status_code == 201 and not rne.json()["allow_elastic"]
        wk.other_percent = orig_other + 10
        db.add(wk)
        db.commit()
        assert dec("emp_b3", ne_id, allow_elastic=True).status_code == 409
        db.expire_all()
        assert db.get(CP, UUID(ne_id)).status == cm.PatchStatus.FAILED  # type: ignore[union-attr]
    finally:
        wk.other_percent = orig_other
        db.add(wk)
        db.commit()
        _mode(db, env.oid, "manager_routed")


def test_cb8_complete_commitment_and_task_link_lifecycle(
    env: _Env, client: TestClient, db: Session
) -> None:
    ck: dict[str, Any] = {"org_id": env.oid, "goal_id": env.gm, "work_id": env.w1}
    ck |= {"start_date": W1, "end_date": W1_E}
    cmt = CC(employee_id=env.eid["emp_b2"], allocation_percent=20, **ck)
    own = CC(employee_id=env.eid["mgr_b"], allocation_percent=10, **ck)
    st0: dict[str, Any] = {"status_category": "indeterminate"}
    k1, k2 = f"OP-{u().hex[:6]}", f"FR-{u().hex[:6]}"
    t1 = Task(org_id=env.oid, source="jira", external_key=k1, title=k1, attributes=st0)
    t2 = Task(org_id=env.foid, source="jira", external_key=k2, title=k2, attributes=st0)
    db.add_all([cmt, own, t1, t2])
    db.commit()

    p0, cs_id = f"/commitments/{cmt.id}", str(cmt.id)

    def h(r: str, m: str, pt: str, js: Any = None) -> httpx.Response:
        return _call(client, env, r, m, pt, js)

    def au_n(act: str) -> int:
        return len(_q(db, AuditEvent, org_id=env.oid, action=act, target_id=cs_id))

    try:
        tp, cp_ = f"{p0}/task", f"{p0}/complete"
        bad_t = (("emp_b2", t1.id, 403), ("owner", t1.id, 403), ("mgr_b", t2.id, 404))
        for r, tid, code in bad_t:
            assert h(r, "put", tp, {"task_id": str(tid)}).status_code == code
        rl = h("mgr_b", "put", tp, {"task_id": str(t1.id)})
        assert rl.status_code == 200 and rl.json()["linked_task_id"] == str(t1.id)
        assert au_n("collab.commitment_task_linked") == 1

        t1.attributes = {"status_category": "done"}
        db.add(t1)
        db.commit()
        assert refresh_tracking_for_org(db, env.oid, now=NOW) >= 1
        db.commit()
        db.expire_all()
        ct = db.get(CC, cmt.id)
        assert ct and ct.tracking_state == cm.CommitmentTrackingState.TASKS_DONE
        assert ct.status == cm.CommitmentStatus.ACTIVE

        for r, cid in (("emp_b2", cmt.id), ("owner", cmt.id), ("mgr_b", own.id)):
            assert h(r, "post", f"/commitments/{cid}/complete").status_code == 403
        gd = h("mgr_b", "get", f"/goals/{env.gm}").json()["commitments"]
        row = next(x for x in gd if x.get("id") == cs_id)
        assert row["can_complete"] and not row["can_submit_feedback"]

        cj = h("mgr_b", "post", cp_).json()
        assert cj["status"] == "done" and not cj["can_complete"]
        assert cj["can_submit_feedback"] and au_n("collab.commitment_completed") == 1
        assert h("mgr_b", "post", cp_).status_code == 409
        assert h("mgr_b", "put", tp, {"task_id": None}).status_code == 409
        fb = {"text": FB, "capability_keys": ["backend"]}
        assert h("mgr_b", "post", f"{p0}/feedback", fb).status_code == 201
    finally:
        db.exec(CC.__table__.delete().where(CC.id.in_([cmt.id, own.id])))  # type: ignore[attr-defined]
        db.exec(Task.__table__.delete().where(Task.id.in_([t1.id, t2.id])))  # type: ignore[attr-defined]
        db.commit()


def test_b1_new_goal_api_preview_draft_card_and_atomic_commit(
    env: _Env, client: TestClient, db: Session
) -> None:
    import json

    from app.core.secrets import encrypt_secret
    from app.domains.bot.models import BotMessage, BotSession

    sw, ew = W2.isoformat(), W2_E.isoformat()
    ng = {"title": "新目标", "target_start": sw, "target_end": ew, "priority": 10}
    wk = {"work_id": "tw", "goal_id": "d", "title": "联调", "deliverable": "D"}
    w_op = {"op": "add_work", "work": wk | {"window_start": sw, "window_end": ew}}

    def _cop(k: str, pct: int) -> dict[str, Any]:
        c = _op(env.eid[k], env.w2, pct)["commitment"] | {"work_id": "tw"}
        return {"op": "upsert_commitment", "commitment": c}

    c_op = _cop("emp_b1", 20)
    rl_s = {"source_id": str(env.eid["emp_a"]), "target_id": str(env.eid["emp_b1"])}
    rl = rl_s | {"relation_id": "tr", "relation_type": "person_collaboration"}
    r_op = {
        "op": "add_relation",
        "relation": rl | {"work_id": "tw", "kind": "co_create"},
    }

    def p(r: str, pt: str, js: Any = None, m: str = "post") -> Any:
        return _call(client, env, r, m, pt, js)

    def ap(r: str, pid: Any) -> Any:
        return p(r, f"/patches/{pid}/decide", {"decision": "approved"})

    def cnt(*ms: type[Any]) -> tuple[int, ...]:
        return tuple(len(_q(db, m, org_id=env.oid)) for m in ms)

    bads = (
        {"goal_id": str(env.gm), "new_goal": ng, "ops": [w_op]},
        {"ops": [w_op]},
        {"new_goal": ng | {"target_end": W1.isoformat()}, "ops": [w_op]},
        {"new_goal": ng | {"priority": 1001}, "ops": [w_op]},
    )
    assert all(
        p("admin", pt, b).status_code == 422
        for pt in ("/patches/preview", "/patches")
        for b in bads
    )

    (g0,), (p0,) = cnt(cm.CollabGoal), cnt(CP)
    pw = p("emp_a", "/patches/preview", {"new_goal": ng, "ops": [w_op, c_op]})
    pk = p("admin", "/patches/preview", {"new_goal": ng, "ops": [w_op, c_op, r_op]})
    assert pw.json()["verdict"] == "withheld"
    assert pk.json()["is_feasible"] and cnt(cm.CollabGoal) == (g0,)

    cid, cid2, bs = u(), u(), BotSession(org_id=env.oid, employee_id=env.eid["admin"])
    db.add(bs)
    db.flush()
    a1 = {"new_goal": ng, "ops": [w_op, c_op], "note": "草", "allow_elastic": False}
    a2 = {"new_goal": ng, "ops": [w_op], "note": "直", "allow_elastic": False}
    ct = {"type": "capacity_card", "kind": "collab_patch", "title": "确"}
    ms = [ct | {"card_id": str(i), "arguments": a} for i, a in ((cid, a1), (cid2, a2))]
    pl = {"messages": ms, "collab_draft_payloads": {str(cid): a1, str(cid2): a2}}
    cph = encrypt_secret(json.dumps(pl))
    bm = BotMessage(org_id=env.oid, session_id=bs.id, role="assistant", ciphertext=cph)
    ea_kw: dict[str, Any] = {
        "org_id": env.oid,
        "confirmed_by_user_id": env.uid["owner"],
    }
    wk_ea = CWk(employee_id=env.eid["emp_a"], week_start=W2, other_percent=10, **ea_kw)
    db.add_all([bm, wk_ea])
    db.commit()

    def _set_b1(pct: int) -> None:
        e_b1 = env.eid["emp_b1"]
        q = select(CWk).where(
            CWk.org_id == env.oid, CWk.employee_id == e_b1, CWk.week_start == W2
        )
        row = db.exec(q).one()
        row.other_percent = pct
        db.add(row)
        db.commit()

    gids, pids = list[UUID](), list[UUID]()

    def _rec(res: Any) -> dict[str, Any]:
        d = cast(dict[str, Any], res.json())
        pids.append(UUID(d["id"]))
        if d.get("goal_id"):
            gids.append(UUID(d["goal_id"]))
        return d

    try:
        dc = p("admin", f"/draft-cards/{cid}", m="get")
        dpv = p("admin", f"/draft-cards/{cid}/preview")
        assert dc.json()["goal_id"] is None and dc.json()["submittable"]
        assert dpv.json()["is_feasible"] and cnt(cm.CollabGoal) == (g0,)

        def sb(c: UUID) -> Any:
            return p("admin", f"/draft-cards/{c}/submit")

        s1r, s1d = sb(cid), sb(cid)
        s1 = _rec(s1r)
        assert s1r.status_code == 201 and s1["status"] == "pending"
        assert s1d.json()["id"] == s1["id"] and cnt(CP, cm.CollabGoal) == (p0 + 1, g0)
        assert ap("admin", s1["id"]).status_code == 403
        rb = {"decision": "rejected", "reason": "满"}
        rj = p("emp_b1", f"/patches/{s1['id']}/decide", rb)
        assert rj.json()["status"] == "failed"
        assert "满" not in p("admin", f"/patches/{s1['id']}", m="get").text
        assert sb(cid).status_code == 409 and cnt(cm.CollabGoal) == (g0,)

        s2r, s2d = sb(cid2), sb(cid2)
        s2 = _rec(s2r)
        assert s2r.status_code == 201 and s2["status"] == "committed"
        assert s2d.json()["id"] == s2["id"] and s2d.json()["goal_id"] == s2["goal_id"]
        assert cnt(cm.CollabGoal) == (g0 + 1,)

        pl_d = {"new_goal": ng, "ops": [w_op, _cop("emp_a", 20)]}
        pd = _rec(p("owner", "/patches", pl_d))
        assert pd["status"] == "pending"
        pd = _rec(ap("emp_a", pd["id"]))
        assert pd["status"] == "committed"
        gd_d = p("owner", f"/goals/{pd['goal_id']}", m="get").json()
        assert gd_d["status"] == "active"
        assert [len(gd_d[k]) for k in ("works", "commitments")] == [1, 1]

        p2 = _rec(p("admin", "/patches", {"new_goal": ng, "ops": [w_op, c_op, r_op]}))
        for act in ("owner", "emp_a", "mgr_b"):
            assert ap(act, p2["id"]).json()["status"] == "pending"
        fin = _rec(ap("emp_b1", p2["id"]))
        assert fin["status"] == "committed"
        gd = p("admin", f"/goals/{fin['goal_id']}", m="get").json()
        assert (gd["status"], gd["origin"]) == ("active", "assistant")
        assert [len(gd[k]) for k in ("works", "commitments", "relations")] == [1, 1, 1]

        pl_f = {"new_goal": ng, "ops": [w_op, _cop("emp_b1", 25)]}
        pf = _rec(p("admin", "/patches", pl_f))
        assert ap("mgr_b", pf["id"]).json()["status"] == "pending"
        cnt0 = cnt(cm.CollabGoal, cm.CollabWork, cm.CollabCommitment)
        _set_b1(50)
        assert ap("emp_b1", pf["id"]).status_code == 409
        db.expire_all()
        pfg = p("admin", f"/patches/{pf['id']}", m="get").json()
        assert pfg["status"] == "failed" and pfg["goal_id"] is None
        assert "over_capacity" in pfg["fail_reason"].split(",")
        (impact,) = pfg["load_impact"]
        assert impact["week_start"] == W2.isoformat()
        assert (impact["before_percent"], impact["after_percent"]) == (70, 95)
        assert impact["load_state"] == "elastic"
        assert impact["exceeds_effective_cap"] and not impact["exceeds_hard_cap"]
        assert cnt(cm.CollabGoal, cm.CollabWork, cm.CollabCommitment) == cnt0
    finally:
        _set_b1(20)
        if gids:
            for m in (cm.CollabCommitment, cm.CollabRelation, cm.CollabWork):
                db.exec(m.__table__.delete().where(m.goal_id.in_(gids)))  # type: ignore[attr-defined]
        cpa = cm.CollabPatchApproval
        db.exec(cpa.__table__.delete().where(cpa.patch_id.in_(pids)))  # type: ignore[attr-defined]
        for cls, vs in (
            (CP, pids),
            (cm.CollabGoal, gids),
            (CWk, [wk_ea.id]),
            (BotMessage, [bm.id]),
            (BotSession, [bs.id]),
        ):
            if vs:
                db.exec(cls.__table__.delete().where(cls.id.in_(vs)))  # type: ignore[attr-defined]
        db.commit()


def test_b2_patch_group_routes_and_privacy(
    env: _Env, client: TestClient, db: Session
) -> None:
    req = lambda r, m, p, js=None: _call(client, env, r, m, p, js)  # noqa: E731
    b1, b2 = env.eid["emp_b1"], env.eid["emp_b2"]
    wng = str(u())
    ng = {
        "title": "B2联创目标",
        "target_start": W2.isoformat(),
        "target_end": W2_E.isoformat(),
    }
    w_op = {
        "op": "add_work",
        "work": {
            "work_id": wng,
            "goal_id": "d",
            "title": "联合拆分",
            "deliverable": "D",
            "window_start": W2.isoformat(),
            "window_end": W2_E.isoformat(),
        },
    }
    pids, gids, cids = list[UUID](), list[UUID](), list[UUID]()
    _mode(db, env.oid, "direct_consent")

    try:
        fg = cm.CollabGoal(
            org_id=env.foid,
            id=u(),
            title="ForeignG",
            target_start=W2,
            target_end=W2_E,
            owner_user_id=env.uid["foreign"],
        )
        cb1 = CC(
            id=u(),
            org_id=env.oid,
            goal_id=env.gr,
            work_id=env.wr,
            employee_id=b1,
            allocation_percent=50,
            start_date=W2,
            end_date=W2_E,
        )
        db.add_all([fg, cb1])
        db.commit()
        gids.append(fg.id)
        cids.append(cb1.id)

        m_b1_on_g1 = {"goal_id": str(env.gm), "ops": [_op(b1, env.w2, 40)]}
        assert (
            req("owner", "post", "/patches/preview", m_b1_on_g1).json()["is_feasible"]
            is False
        )
        red_b1 = {
            "op": "upsert_commitment",
            "commitment": {
                "commitment_id": str(cb1.id),
                "person_id": str(b1),
                "work_id": str(env.wr),
                "allocation_percent": 10,
                "start_date": W2.isoformat(),
                "end_date": W2_E.isoformat(),
            },
        }
        assert (
            req(
                "admin", "post", "/patch-groups/preview", {"members": [m_b1_on_g1]}
            ).status_code
            == 422
        )
        assert (
            req(
                "admin",
                "post",
                "/patch-groups/preview",
                {"members": [m_b1_on_g1, m_b1_on_g1]},
            ).status_code
            == 422
        )
        assert (
            req(
                "owner",
                "post",
                "/patch-groups/preview",
                {
                    "members": [
                        m_b1_on_g1,
                        {"goal_id": str(fg.id), "ops": [_op(b2, env.w2, 10)]},
                    ]
                },
            ).status_code
            == 404
        )
        grp_pv = {"members": [{"goal_id": str(env.gr), "ops": [red_b1]}, m_b1_on_g1]}
        gpv_o = req("owner", "post", "/patch-groups/preview", grp_pv)
        assert gpv_o.status_code == 200 and gpv_o.json()["verdict"] == "withheld"
        assert gpv_o.json()["has_redacted_cross_department"] is True
        gpv_m = req("mgr_b", "post", "/patch-groups/preview", grp_pv)
        assert gpv_m.status_code == 200 and gpv_m.json()["is_feasible"] is True
        db.delete(cb1)
        db.commit()
        cids.clear()

        m_ng = {"new_goal": ng, "ops": [w_op, _op(b1, UUID(wng), 30)]}
        res = req(
            "owner",
            "post",
            "/patch-groups",
            {"members": [{"goal_id": str(env.gm), "ops": [_op(b2, env.w2, 30)]}, m_ng]},
        )
        assert res.status_code == 201
        grp1 = res.json()
        pgid1 = grp1["patch_group_id"]
        pids.extend(UUID(p["id"]) for p in grp1["patches"])
        assert grp1["status"] == "pending" and len(grp1["patches"]) == 2
        assert len(grp1["patches"][0]["group_members"]) == 2
        # NERE-2756: a source group with a not-yet-created project never matches by goal id
        changed = {
            "members": [
                {"goal_id": str(env.gm), "ops": [_op(b2, env.w2, 30)]},
                {**m_ng, "new_goal": {**ng, "title": "不同的新项目"}},
            ]
        }
        path = "/patch-groups/preview"
        normal = req("owner", "post", path, changed)
        sourced = req(
            "owner", "post", path, {**changed, "source_patch_group_id": pgid1}
        )
        assert normal.status_code == sourced.status_code == 200
        assert sourced.json()["graph_fingerprint"] == normal.json()["graph_fingerprint"]
        assert (
            req("owner", "get", f"/patches?patch_group_id={pgid1}").status_code == 200
        )
        assert len(req("owner", "get", f"/patches?patch_group_id={pgid1}").json()) == 2
        assert (
            req(
                "owner",
                "post",
                f"/patches/{grp1['patches'][0]['id']}/decide",
                {"decision": "approved"},
            ).status_code
            == 403
        )
        assert (
            req(
                "emp_b2",
                "post",
                f"/patches/{grp1['patches'][0]['id']}/decide",
                {"decision": "approved"},
            ).json()["status"]
            == "pending"
        )
        fin = req(
            "emp_b1",
            "post",
            f"/patches/{grp1['patches'][1]['id']}/decide",
            {"decision": "approved"},
        ).json()
        assert fin["status"] == "committed" and fin["goal_id"] is not None
        gids.append(UUID(fin["goal_id"]))
        assert (
            req("owner", "get", f"/patch-groups/{pgid1}").json()["status"]
            == "committed"
        )

        r2 = req(
            "admin",
            "post",
            "/patch-groups",
            {
                "members": [
                    {"goal_id": str(env.gm), "ops": [_op(b2, env.w2, 10)]},
                    {"goal_id": str(env.gr), "ops": [_op(b1, env.wr, 10)]},
                ]
            },
        )
        assert r2.status_code == 201
        grp2 = r2.json()
        pgid2 = grp2["patch_group_id"]
        pids.extend(UUID(p["id"]) for p in grp2["patches"])
        rj = req(
            "emp_b2",
            "post",
            f"/patches/{grp2['patches'][0]['id']}/decide",
            {"decision": "rejected", "reason": "身体原因暂不方便"},
        )
        assert (
            rj.json()["status"] == "failed"
            and rj.json()["fail_reason"] == "not_reached"
        )
        assert (
            req("emp_b2", "get", f"/patches/{grp2['patches'][0]['id']}").json()[
                "approvals"
            ][0]["reason"]
            == "身体原因暂不方便"
        )
        for role in ("admin", "owner", "mgr_b", "emp_b1"):
            d = req(role, "get", f"/patch-groups/{pgid2}").json()
            assert (
                d["status"] == "failed"
                and "身体原因暂不方便"
                not in req(role, "get", f"/patch-groups/{pgid2}").text
            )
            assert all(
                m["fail_reason"] == "not_reached"
                for pt in d["patches"]
                for m in pt["group_members"]
            )
    finally:
        if pids:
            db.exec(CC.__table__.delete().where(CC.source_patch_id.in_(pids)))  # type: ignore[attr-defined]
        if cids:
            db.exec(CC.__table__.delete().where(CC.id.in_(cids)))  # type: ignore[attr-defined]
        for gid in gids:
            if gid not in (env.gm, env.gr, env.gr2):
                for m in (CC, cm.CollabRelation, cm.CollabWork):
                    db.exec(m.__table__.delete().where(m.goal_id == gid))  # type: ignore[attr-defined]
        if pids:
            db.exec(
                cm.CollabPatchApproval.__table__.delete().where(
                    cm.CollabPatchApproval.patch_id.in_(pids)
                )
            )  # type: ignore[attr-defined]
            db.exec(CP.__table__.delete().where(CP.id.in_(pids)))  # type: ignore[attr-defined]
        for gid in gids:
            if gid not in (env.gm, env.gr, env.gr2):
                db.exec(cm.CollabGoal.__table__.delete().where(cm.CollabGoal.id == gid))  # type: ignore[attr-defined]
        db.commit()


@contextmanager
def _pub_ctx(env: _Env, client: TestClient, db: Session) -> Generator[tuple[Any, ...]]:
    _mode(db, env.oid, "direct_consent")
    r_set = _q(db, CS, org_id=env.oid)[0]
    r_set.visibility_mode = cap.VisibilityMode.OPEN
    db.add(r_set)
    db.commit()

    gids, pids = list[UUID](), list[UUID]()
    w2_s, w2_e = W2.isoformat(), W2_E.isoformat()
    ea = env.eid["emp_a"]

    def post(r: str, p: str, js: object = None):
        return _call(client, env, r, "post", p, js)

    def get(r: str, p: str):
        return _call(client, env, r, "get", p)

    def ib_of(r: str):
        return client.get(f"/api/v1/orgs/{env.oid}/me/inbox", headers=env.h[r]).json()[
            "data"
        ]

    def ib_det(r: str, iid: str):
        return client.get(
            f"/api/v1/orgs/{env.oid}/me/inbox/{iid}", headers=env.h[r]
        ).json()["collab_invitation"]

    def dec(r: str, pid: str, d: str, **kw: Any):
        return post(r, f"/patches/{pid}/decide", {"decision": d, **kw})

    def pub_aon(gid: str) -> dict[str, Any]:
        return post(
            "mgr_b",
            f"/goals/{gid}/publish",
            {"rejection_mode": "all_or_nothing", "allow_elastic": True},
        ).json()

    def by_w(ps: list[dict[str, Any]]) -> dict[str, str]:
        return {
            o["commitment"]["work_id"]: p["id"]
            for p in ps
            for o in p["ops"]
            if o.get("op") == "upsert_commitment"
        }

    def c_goal(role: str, ttl: str) -> str:
        r = post(
            role,
            "/goals",
            {
                "title": ttl,
                "description": "目标说明",
                "target_start": w2_s,
                "target_end": w2_e,
            },
        )
        assert r.status_code == 201
        gid = str(r.json()["id"])
        gids.append(UUID(gid))
        return gid

    def p_goal(role: str, gid: str, body: dict[str, Any]) -> None:
        assert (
            _call(client, env, role, "patch", f"/goals/{gid}", body).status_code == 200
        )

    def wk(
        wid: str,
        ttl: str,
        pct: int = 20,
        pid: str | None = None,
        eid: UUID | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        d: dict[str, Any] = {
            "id": wid,
            "title": ttl,
            "window_start": w2_s,
            "window_end": w2_e,
            "allocation_percent": pct,
        }
        if pid:
            d["parent_work_id"] = pid
        if eid:
            d["draft_spec"] = {"candidate_id": str(eid), **extra}
        return d

    try:
        yield (
            pids,
            post,
            get,
            ib_of,
            ib_det,
            dec,
            pub_aon,
            by_w,
            c_goal,
            p_goal,
            wk,
        )
    finally:
        db.exec(
            CWk.__table__.delete().where(CWk.org_id == env.oid, CWk.employee_id == ea)
        )  # type: ignore[attr-defined]
        if pids:
            pts = [InboxTargetType.COLLAB_PATCH, InboxTargetType.COLLAB_PATCH_ADJUST]
            db.exec(
                InboxItem.__table__.delete().where(
                    InboxItem.org_id == env.oid,
                    InboxItem.target_type.in_(pts),
                    InboxItem.target_id.in_(pids),
                )
            )  # type: ignore[attr-defined]
            for tbl, col_f in (
                (CC, CC.source_patch_id),
                (cm.CollabPatchApproval, cm.CollabPatchApproval.patch_id),
                (CP, CP.id),
            ):
                db.exec(tbl.__table__.delete().where(col_f.in_(pids)))  # type: ignore[attr-defined]
        for gid in gids:
            for m in (CC, cm.CollabRelation, cm.CollabWork, cm.CollabGoal):
                db.exec(
                    m.__table__.delete().where(
                        (m.id if m is cm.CollabGoal else m.goal_id) == gid
                    )
                )  # type: ignore[attr-defined]
        _mode(db, env.oid, "manager_routed")
        db.commit()


def test_publish_plan_preview_over_100_and_elastic_gate(
    env: _Env, client: TestClient, db: Session
) -> None:
    b1, b2, b3, ea = (env.eid[k] for k in ("emp_b1", "emp_b2", "emp_b3", "emp_a"))
    w2_s = W2.isoformat()
    with _pub_ctx(env, client, db) as (
        pids,
        post,
        get,
        _ib_of,
        _ib_det,
        _dec,
        _pub_aon,
        _by_w,
        c_goal,
        p_goal,
        wk,
    ):
        # 1a. C5 + C6 + elastic gate + cross-dept badge + mentor preview checks
        g1 = c_goal("mgr_b", "发布闭环测试")
        w2_end_2w = (W2 + timedelta(days=13)).isoformat()
        s1_id, w_over_id, w_el_id, w_ok_id, w_gap_id = (str(u()) for _ in range(5))
        p_goal(
            "mgr_b",
            g1,
            {
                "extend_project_dates": True,
                "upsert_stages": [
                    {
                        "id": s1_id,
                        "title": "做出小样",
                        "stage_goal": "能给采购演示的小样",
                        "window_start": w2_s,
                        "window_end": w2_end_2w,
                        "sort_order": 0,
                    }
                ],
                "upsert_works": [
                    wk(w_over_id, "超负荷项", 90, s1_id, b1),
                    wk(w_el_id, "赶工项", 60, s1_id, b2),
                    wk(
                        w_ok_id,
                        "带教项",
                        20,
                        s1_id,
                        b3,
                        mentor_employee_id=str(ea),
                        mentor_days_per_week=0.5,
                        mentor_checked=True,
                    ),
                    wk(w_gap_id, "采购验收", 20, s1_id),
                ],
            },
        )
        pv1 = post("mgr_b", f"/goals/{g1}/publish-preview", {}).json()
        assert (
            not pv1["can_publish"]
            and pv1["blocked_over_100"]
            and pv1["needs_elastic_confirm"]
        )
        assert [x["work_id"] for x in pv1["unassigned_works"]] == [w_gap_id]
        mentor_inv = next(
            x for x in pv1["invitations"] if x["role_in_work"] == "mentor"
        )
        assert mentor_inv["mentee_name"] == "B员工3" and mentor_inv["cross_department"]
        assert post(
            "mgr_b",
            f"/goals/{g1}/publish",
            {"rejection_mode": "vacate_one", "allow_elastic": True},
        ).status_code in (409, 422)
        assert get("mgr_b", f"/goals/{g1}").json()["status"] == "draft"
        p_goal(
            "mgr_b",
            g1,
            {
                "upsert_works": [
                    wk(w_over_id, "常规项1", 40, s1_id, b1),
                    wk(w_el_id, "赶工项", 60, s1_id, b2, sprint_quota_confirmed=True),
                ]
            },
        )

        def pv(el: bool):
            return post(
                "mgr_b", f"/goals/{g1}/publish-preview", {"allow_elastic": el}
            ).json()

        pv0, pv1_el = pv(False), pv(True)
        assert (
            not pv0["can_publish"]
            and pv0["needs_elastic_confirm"]
            and pv0["has_sprint_quota"]
        )
        assert (
            pv1_el["can_publish"]
            and not pv1_el["needs_elastic_confirm"]
            and pv1_el["has_sprint_quota"]
        )
        assert (
            post(
                "mgr_b",
                f"/goals/{g1}/publish",
                {"rejection_mode": "vacate_one", "allow_elastic": False},
            ).status_code
            == 422
        )
        retry = post(
            "mgr_b",
            f"/goals/{g1}/publish",
            {
                "rejection_mode": "vacate_one",
                "allow_elastic": True,
                "elastic_reason": "大客户交付赶工",
            },
        )
        assert retry.status_code == 200, retry.text
        result = retry.json()
        pids.extend(UUID(patch["id"]) for patch in result["patches"])
        assert result["goal"]["status"] == "active"


@pytest.mark.parametrize(
    ("sprint", "allow_el", "reason", "want_status"),
    [
        pytest.param(True, True, None, 422, id="sprint_missing_reason"),
        pytest.param(True, True, "   ", 422, id="sprint_blank_reason"),
        pytest.param(True, True, "  大客户交付赶工  ", 200, id="sprint_valid_reason"),
        pytest.param(False, False, None, 200, id="regular_no_reason"),
    ],
)
def test_publish_plan_elastic_reason_contract(
    env: _Env,
    client: TestClient,
    db: Session,
    sprint: bool,
    allow_el: bool,
    reason: str | None,
    want_status: int,
) -> None:
    b1, b2 = env.eid["emp_b1"], env.eid["emp_b2"]
    with _pub_ctx(env, client, db) as (
        pids,
        post,
        _get,
        ib_of,
        _ib_det,
        _dec,
        _pub_aon,
        _by_w,
        c_goal,
        p_goal,
        wk,
    ):
        title = "赶工契约验证"
        gid = c_goal("mgr_b", title)
        works = [wk(str(u()), "常规项", 20, eid=b1)]
        if sprint:
            works.append(
                wk(str(u()), "赶工项", 60, eid=b2, sprint_quota_confirmed=True)
            )
        p_goal("mgr_b", gid, {"upsert_works": works})
        body: dict[str, Any] = {
            "rejection_mode": "vacate_one",
            "allow_elastic": allow_el,
        }
        if reason is not None:
            body["elastic_reason"] = reason
        res = post("mgr_b", f"/goals/{gid}/publish", body)
        assert res.status_code == want_status, res.text
        if want_status == 422:
            if reason is None:
                assert res.json()["detail"]["code"] == "needs_elastic_reason"
            assert _q(db, CP, goal_id=UUID(gid)) == []
            return
        data = res.json()
        pids.extend(UUID(p["id"]) for p in data["patches"])
        db.expire_all()
        ev = db.exec(
            select(AuditEvent).where(
                AuditEvent.org_id == env.oid,
                AuditEvent.action == "collab.goal_published",
                AuditEvent.target_id == gid,
            )
        ).one()
        notes = [
            next(
                str(o.get("note", "")) for o in p["ops"] if o.get("op") == "patch_meta"
            )
            for p in data["patches"]
        ]
        if sprint:
            trimmed = (reason or "").strip()
            assert notes
            assert all(n.startswith(title) and trimmed in n for n in notes)
            assert ev.details.get("elastic_reason") == trimmed
            # Approver-side: the invitee's inbox must surface the reason.
            patch = next(
                p
                for p in data["patches"]
                if any(
                    o.get("op") == "upsert_commitment"
                    and o["commitment"]["person_id"] == str(b2)
                    for o in p["ops"]
                )
            )
            item = next(i for i in ib_of("emp_b2") if i["target_id"] == patch["id"])
            detail = client.get(
                f"/api/v1/orgs/{env.oid}/me/inbox/{item['id']}", headers=env.h["emp_b2"]
            )
            assert detail.status_code == 200, detail.text
            body_json = detail.json()
            assert body_json["collab_invitation"]["can_decide"] is True
            assert trimmed in (body_json["item"]["message"] or "")
        else:
            assert all(n == title for n in notes)
            assert "elastic_reason" not in ev.details


def test_publish_plan_vacate_one_mentor_adjust_and_rejection_privacy(
    env: _Env, client: TestClient, db: Session
) -> None:
    b1, b2, b3, ea = (env.eid[k] for k in ("emp_b1", "emp_b2", "emp_b3", "emp_a"))
    w2_s, w2_e = W2.isoformat(), W2_E.isoformat()
    with _pub_ctx(env, client, db) as (
        pids,
        post,
        get,
        ib_of,
        ib_det,
        dec,
        _pub_aon,
        _by_w,
        c_goal,
        p_goal,
        wk,
    ):
        # 1b. C6 + C3: vacate_one publish succeeds with unassigned w_gap + 4 invitees
        g1 = c_goal("mgr_b", "发布闭环测试")
        w2_end_2w = (W2 + timedelta(days=13)).isoformat()
        s1_id, w_over_id, w_el_id, w_ok_id, w_gap_id = (str(u()) for _ in range(5))
        p_goal(
            "mgr_b",
            g1,
            {
                "extend_project_dates": True,
                "upsert_stages": [
                    {
                        "id": s1_id,
                        "title": "做出小样",
                        "stage_goal": "能给采购演示的小样",
                        "window_start": w2_s,
                        "window_end": w2_end_2w,
                        "sort_order": 0,
                    }
                ],
                "upsert_works": [
                    wk(w_over_id, "常规项1", 40, s1_id, b1),
                    wk(w_el_id, "赶工项", 60, s1_id, b2, sprint_quota_confirmed=True),
                    wk(
                        w_ok_id,
                        "带教项",
                        20,
                        s1_id,
                        b3,
                        mentor_employee_id=str(ea),
                        mentor_days_per_week=0.5,
                        mentor_checked=True,
                    ),
                    wk(w_gap_id, "采购验收", 20, s1_id),
                ],
            },
        )
        pub_ok = post(
            "mgr_b",
            f"/goals/{g1}/publish",
            {
                "rejection_mode": "vacate_one",
                "allow_elastic": True,
                "elastic_reason": "大客户交付赶工",
            },
        )
        assert pub_ok.status_code == 200, pub_ok.text
        pub_j = pub_ok.json()
        assert pub_j["goal"]["status"] == "active" and pub_j["unassigned_work_ids"] == [
            w_gap_id
        ]
        assert all(w["draft_spec"] is None for w in pub_j["goal"]["works"])
        assert len(pub_j["patches"]) == 4 and all(
            p["patch_group_id"] is None for p in pub_j["patches"]
        )
        pids.extend(UUID(p["id"]) for p in pub_j["patches"])
        by_key = {
            (c["work_id"], c.get("role_in_work") or "mentor"): p["id"]
            for p in pub_j["patches"]
            for o in p["ops"]
            if o.get("op") == "upsert_commitment" and (c := o.get("commitment"))
        }
        p_b1, p_b2, p_b3, p_m = (
            by_key[(w_over_id, "execution")],
            by_key[(w_el_id, "execution")],
            by_key[(w_ok_id, "execution")],
            by_key[(w_ok_id, "mentor")],
        )

        for r in ("mgr_b", "admin", "owner"):
            assert dec(r, p_b1, "approved").status_code == 403
        assert (
            post(
                "mgr_b", f"/patches/{p_b1}/adjust-request", {"message": "代发"}
            ).status_code
            == 403
        )
        adj = post(
            "emp_b1",
            f"/patches/{p_b1}/adjust-request",
            {"message": "希望下周再开始", "suggested_days_per_week": 1.5},
        )
        assert adj.status_code == 200 and adj.json()["status"] == "pending"
        adj_item = next(
            it for it in ib_of("mgr_b") if "希望下周再开始" in it["message"]
        )
        assert (
            adj_item["target_type"] == "collab_patch_adjust"
            and adj_item["goal_id"] == g1
            and adj_item["read_at"] is None
        )
        assert (
            post(
                "emp_b2", f"/patches/{p_b2}/adjust-request", {"message": "周三才能开始"}
            ).status_code
            == 200
        )
        adj2_item = next(it for it in ib_of("mgr_b") if "周三才能开始" in it["message"])

        b1_ib = next(it for it in ib_of("emp_b1") if it.get("target_id") == p_b1)
        inv = ib_det("emp_b1", b1_ib["id"])
        assert inv["is_group"] is False
        assert (
            inv["goal_title"] == "发布闭环测试"
            and inv["can_decide"]
            and inv["items"][0]["stage_index"] == 1
        )
        it0 = inv["items"][0]
        assert (
            it0["stage_start"],
            it0["stage_end"],
            it0["window_start"],
            it0["window_end"],
        ) == (w2_s, w2_end_2w, w2_s, w2_e)
        assert (
            next(p for p in get("mgr_b", "/patches").json() if p["id"] == p_b3)[
                "stage_titles"
            ].get(w_ok_id)
            == "做出小样"
        )
        assert it0["stage_goal"] == "能给采购演示的小样" and (
            inv["current_percent"],
            inv["after_percent"],
        ) == (20, 60)
        b3_ib = next(it for it in ib_of("emp_b3") if it.get("target_id") == p_b3)
        assert ib_det("emp_b3", b3_ib["id"])["items"][0]["mentor_name"] == "A员工"

        sec = "近期身体不适需就医_SECRET_2535"
        assert (
            dec("emp_b1", p_b1, "rejected", reason=sec).json()["fail_reason"]
            == "not_reached"
        )
        assert ib_det("emp_b1", b1_ib["id"])["my_rejection_reason"] == sec
        for r in ("mgr_b", "admin", "emp_b2"):
            assert sec not in get(r, f"/patches/{p_b1}").text
        ev_q = select(AuditEvent).where(
            AuditEvent.org_id == env.oid, AuditEvent.target_id == p_b1
        )
        assert all(sec not in str(a.details) for a in db.exec(ev_q).all())
        b2_ib = next(it for it in ib_of("emp_b2") if it.get("target_id") == p_b2)
        for rk, pid_x in (("emp_b2", p_b2), ("emp_b3", p_b3), ("emp_a", p_m)):
            assert dec(rk, pid_x, "approved").json()["status"] == "committed"
        d2 = ib_det("emp_b2", b2_ib["id"])
        assert (
            d2["patch_status"],
            d2["current_percent"],
            d2["after_percent"],
            d2["needs_sprint_quota"],
            d2["overloaded"],
        ) == ("committed", 20, 80, True, False)
        unreads = {
            it["id"]
            for it in client.get(
                f"/api/v1/orgs/{env.oid}/me/inbox?unread_only=true",
                headers=env.h["mgr_b"],
            ).json()["data"]
        }
        assert adj_item["id"] in unreads and adj2_item["id"] in unreads
        assert (
            len(_q(db, CC, goal_id=UUID(g1))) == 3
            and _q(db, CC, work_id=UUID(w_over_id)) == []
        )


def test_publish_plan_all_or_nothing_rollback_and_pending_lock(
    env: _Env, client: TestClient, db: Session
) -> None:
    b1, b2, b3 = (env.eid[k] for k in ("emp_b1", "emp_b2", "emp_b3"))
    with _pub_ctx(env, client, db) as (
        pids,
        _post,
        get,
        ib_of,
        ib_det,
        dec,
        pub_aon,
        by_w,
        c_goal,
        p_goal,
        wk,
    ):
        # 2a. C4: all_or_nothing rollback, revision bump & pending lock
        g2 = c_goal("mgr_b", "全员同意才开始")
        wa_id, wb_id, wc_id = (str(u()) for _ in range(3))
        p_goal(
            "mgr_b",
            g2,
            {
                "upsert_works": [
                    wk(wid, nm, 10, eid=eid)
                    for wid, nm, eid in (
                        (wa_id, "项A", b1),
                        (wb_id, "项B", b2),
                        (wc_id, "项C", b3),
                    )
                ]
            },
        )
        rev_g2 = get("mgr_b", f"/goals/{g2}").json()["revision"]
        aon_j = pub_aon(g2)
        assert (
            aon_j["goal"]["status"] == "draft"
            and aon_j["patch_group_id"]
            and aon_j["goal"]["revision"] == rev_g2 + 1
        )
        for body_p in (
            {"title": "旧版覆盖", "expected_revision": rev_g2},
            {"title": "待确认期误编辑"},
        ):
            assert (
                _call(client, env, "mgr_b", "patch", f"/goals/{g2}", body_p).status_code
                == 409
            )
        pids.extend(UUID(p["id"]) for p in aon_j["patches"])
        aon_by_w = by_w(aon_j["patches"])
        aon_ib = next(
            it for it in ib_of("emp_b1") if it.get("target_id") == aon_by_w[wa_id]
        )
        assert ib_det("emp_b1", aon_ib["id"])["is_group"] is True
        assert (
            dec("emp_b1", aon_by_w[wa_id], "approved").json()["status"] == "pending"
            and _q(db, CC, goal_id=UUID(g2)) == []
        )
        assert (
            dec("emp_b2", aon_by_w[wb_id], "rejected", reason="个人原因_AON").json()[
                "status"
            ]
            == "failed"
        )
        grp = get("mgr_b", f"/patch-groups/{aon_j['patch_group_id']}").json()
        assert grp["status"] == "failed" and all(
            p["status"] == "failed" and p["fail_reason"] == "not_reached"
            for p in grp["patches"]
        )
        assert "个人原因_AON" not in str(grp) and _q(db, CC, goal_id=UUID(g2)) == []


def test_publish_plan_all_or_nothing_full_commit(
    env: _Env, client: TestClient, db: Session
) -> None:
    b1, b2 = (env.eid[k] for k in ("emp_b1", "emp_b2"))
    with _pub_ctx(env, client, db) as (
        pids,
        _post,
        get,
        _ib_of,
        _ib_det,
        dec,
        pub_aon,
        by_w,
        c_goal,
        p_goal,
        wk,
    ):
        # 2b. C4: all_or_nothing positive full commit
        g2_ok = c_goal("mgr_b", "全员同意正式激活")
        wa2, wb2 = str(u()), str(u())
        p_goal(
            "mgr_b",
            g2_ok,
            {
                "upsert_works": [
                    wk(wa2, "正项A", 10, eid=b1),
                    wk(wb2, "正项B", 10, eid=b2),
                ]
            },
        )
        ok_ps = pub_aon(g2_ok)["patches"]
        pids.extend(UUID(p["id"]) for p in ok_ps)
        ok_m = by_w(ok_ps)
        assert dec("emp_b1", ok_m[wa2], "approved").json()["status"] == "pending"
        assert (
            get("mgr_b", f"/goals/{g2_ok}").json()["status"] == "draft"
            and _q(db, CC, goal_id=UUID(g2_ok)) == []
        )
        assert dec("emp_b2", ok_m[wb2], "approved").json()["status"] == "committed"
        assert (
            get("mgr_b", f"/goals/{g2_ok}").json()["status"] == "active"
            and len(_q(db, CC, goal_id=UUID(g2_ok))) == 2
        )


@pytest.mark.parametrize("delay", [0, 3])
def test_publish_all_or_nothing_external_owner_gate_nere2750(
    env: _Env,
    client: TestClient,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    delay: int,
) -> None:
    """CB2: persisted same-goal group shows the gap on read and is gated on commit."""
    from dataclasses import replace

    from app.domains import scheduling_core as sc
    from app.domains.collab import commit_gate

    b1, b2 = env.eid["emp_b1"], env.eid["emp_b2"]
    with _pub_ctx(env, client, db) as (
        pids,
        post,
        get,
        _i,
        _d,
        dec,
        _pub_aon,
        by_w,
        c_goal,
        p_goal,
        wk,
    ):
        ext, g = c_goal("owner", "外部项目"), c_goal("mgr_b", "整组发布")
        # active outside project sharing b1 in W2: 20 other + 40 + 20 > regular cap
        ext_g = db.get_one(cm.CollabGoal, UUID(ext))
        ext_g.status = cm.GoalStatus.ACTIVE
        wk_ext = cm.CollabWork(
            org_id=env.oid,
            goal_id=ext_g.id,
            title="外部工作",
            window_start=W2,
            window_end=W2_E,
            allocation_percent=40,
        )
        db.add_all([ext_g, wk_ext])
        db.flush()
        ck = {"org_id": env.oid, "goal_id": ext_g.id, "work_id": wk_ext.id}
        db.add(
            CC(
                **ck,
                employee_id=b1,
                allocation_percent=40,
                start_date=W2,
                end_date=W2_E,
            )
        )
        db.commit()
        wa, wb = str(u()), str(u())
        p_goal(
            "mgr_b",
            g,
            {"upsert_works": [wk(wa, "A", 20, eid=b1), wk(wb, "B", 10, eid=b2)]},
        )
        real = commit_gate.preview_patch_group_with_impact

        def _delayed(
            *a: Any, **kw: Any
        ) -> Any:  # real group resolution, injected delay
            pv, diff, bh, after = real(*a, **kw)
            if delay:
                gi = sc.GoalImpact(ext, W2_E, W2_E + timedelta(days=delay), delay)
                diff = replace(diff, goal_impacts=(*diff.goal_impacts, gi))
            return pv, diff, bh, after

        monkeypatch.setattr(commit_gate, "preview_patch_group_with_impact", _delayed)
        body = {"rejection_mode": "all_or_nothing", "allow_elastic": True}
        body["elastic_reason"] = "整组赶工"
        ps = post("mgr_b", f"/goals/{g}/publish", body).json()["patches"]
        pids.extend(UUID(x["id"]) for x in ps)
        by = by_w(ps)
        # NERE-2756 CB5: a persisted same-goal group previews; an ordinary repeated goal is rejected
        mem = [{"goal_id": g, "ops": x["ops"]} for x in ps]
        pre = {"members": mem, "allow_elastic": True}
        gid_src = ps[0]["patch_group_id"]
        ok = post(
            "mgr_b", "/patch-groups/preview", {**pre, "source_patch_group_id": gid_src}
        )
        assert ok.status_code == 200, ok.text
        for bad in ({}, {"source_patch_group_id": str(u())}):
            r_bad = post("mgr_b", "/patch-groups/preview", {**pre, **bad})
            assert r_bad.status_code in (400, 422), r_bad.text
        shown = get("admin", f"/patches/{by[wa]}").json()["displaced_projects"]
        gaps = {d["goal_id"]: d["goal_owner_approval_missing"] for d in shown}
        assert ext in gaps and gaps[ext] is (delay > 0)
        assert dec("emp_b1", by[wa], "approved").json()["status"] == "pending"

        def _snap() -> tuple[tuple[str, ...], ...]:
            db.expire_all()
            ms = (cm.CollabGoal, cm.CollabWork, cm.CollabRelation, CC, CP)
            ms += (cm.CollabPatchApproval, AuditEvent)
            return tuple(
                tuple(
                    r.model_dump_json()
                    for r in sorted(_q(db, m, org_id=env.oid), key=lambda r: r.id)
                )
                for m in ms
            )

        before = _snap()
        last = dec("emp_b2", by[wb], "approved")
        if delay:
            assert last.status_code == 409
            assert last.json()["detail"]["codes"] == ["goal_owner_approval_required"]
            assert _snap() == before  # approvals, audit and commitments untouched
            assert {r.status for r in _q(db, CP, goal_id=UUID(g))} == {
                cm.PatchStatus.PENDING
            }
            assert _q(db, cm.CollabGoal, id=UUID(g))[0].status == cm.GoalStatus.DRAFT
            assert _q(db, CC, goal_id=UUID(g)) == []
        else:
            assert last.status_code == 200 and last.json()["status"] == "committed"
            assert _q(db, cm.CollabGoal, id=UUID(g))[0].status == cm.GoalStatus.ACTIVE
            assert len(_q(db, CC, goal_id=UUID(g))) == 2


@pytest.mark.parametrize("size", [11, 201])
def test_persisted_group_over_member_cap_previews_nere2756(
    env: _Env,
    client: TestClient,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    size: int,
) -> None:
    """A verified persisted group previews at its real size; ordinary groups stay capped at 10."""
    gid, pgid, b2 = env.gm, u(), env.eid["emp_b2"]
    ops = [[_op(b2, env.w2, 1)] for _ in range(size)]
    rows = [
        CP(
            org_id=env.oid,
            goal_id=gid,
            kind=cm.PatchKind.PROPOSE,
            status=cm.PatchStatus.PENDING,
            ops=o,
            proposed_by_user_id=env.uid["owner"],
            patch_group_id=pgid,
        )
        for o in ops
    ]
    db.add_all(rows)
    db.commit()
    try:
        body = {"members": [{"goal_id": str(gid), "ops": o} for o in ops]}
        path = "/patch-groups/preview"
        src = {**body, "source_patch_group_id": str(pgid)}
        seen: dict[str, Any] = {}
        if (
            size > 11
        ):  # keep the 201-member case cheap: assert the gate, stub the simulation
            from app.domains.collab import commit_gate, queries

            def _stub(*_a: Any, **kw: Any) -> Any:
                seen.update(kw)
                raise commit_gate.PatchValidationFailed(codes=("stub",))

            monkeypatch.setattr(commit_gate, "preview_patch_group_with_impact", _stub)
            queries.PatchGroupPreviewInput.model_validate(src)
            with pytest.raises(ValueError, match="10"):
                queries.PatchGroupPreviewInput.model_validate(body)
        ok = _call(client, env, "owner", "post", path, src)
        if size > 11:
            assert ok.status_code == 422 and ok.json()["detail"]["codes"] == ["stub"]
            assert seen["allow_same_goal"] is True
            assert len(seen["exclude_patch_ids"]) == size
        else:
            assert ok.status_code == 200, ok.text
        for bad in ({}, {"source_patch_group_id": str(u())}):
            r = _call(client, env, "owner", "post", path, {**body, **bad})
            assert r.status_code == 422, r.text
    finally:
        db.exec(CP.__table__.delete().where(CP.patch_group_id == pgid))  # type: ignore[attr-defined]
        db.commit()


def test_publish_plan_unknown_workload_self_fill_on_approval(
    env: _Env, client: TestClient, db: Session
) -> None:
    ea = env.eid["emp_a"]
    with _pub_ctx(env, client, db) as (
        pids,
        post,
        _get,
        ib_of,
        ib_det,
        dec,
        _pub_aon,
        _by_w,
        c_goal,
        p_goal,
        wk,
    ):
        # 3. Unknown workload self-fill on approval
        g3 = c_goal("admin", "忙闲未知补填")
        p_goal("admin", g3, {"upsert_works": [wk(str(u()), "未知忙闲项", 40, eid=ea)]})
        pu_id = post(
            "admin", f"/goals/{g3}/publish", {"rejection_mode": "vacate_one"}
        ).json()["patches"][0]["id"]
        pids.append(UUID(pu_id))
        ea_ib = next(it for it in ib_of("emp_a") if it.get("target_id") == pu_id)
        assert ib_det("emp_a", ea_ib["id"])["workload_unknown"] is True
        assert (
            dec("emp_a", pu_id, "approved", self_workload_percent=50).status_code == 409
        )
        assert (
            dec("emp_a", pu_id, "approved", self_workload_percent=20).json()["status"]
            == "committed"
        )
        assert (
            _q(db, CWk, org_id=env.oid, employee_id=ea, week_start=W2)[0].other_percent
            == 20
        )


@pytest.mark.parametrize("mode", ["vacate_one", "all_or_nothing"])
def test_publish_unknown_load_without_reason_stays_regular_quota(
    env: _Env, client: TestClient, db: Session, mode: str
) -> None:
    ea, eo = env.eid["emp_a"], env.eid["owner"]
    with _pub_ctx(env, client, db) as (
        pids,
        post,
        _get,
        _ib_of,
        _ib_det,
        dec,
        _pub_aon,
        _by_w,
        c_goal,
        p_goal,
        wk,
    ):
        gid = c_goal("admin", "忙闲未知无理由")
        p_goal(
            "admin",
            gid,
            {
                "upsert_works": [
                    wk(str(u()), "核心联调", 40, eid=ea),
                    wk(str(u()), "配合联调", 40, eid=eo),
                ]
            },
        )
        res = post(
            "admin",
            f"/goals/{gid}/publish",
            {"rejection_mode": mode, "allow_elastic": True, "elastic_reason": None},
        )
        assert res.status_code == 200, res.text
        patches = res.json()["patches"]
        pids.extend(UUID(p["id"]) for p in patches)
        assert len(patches) == 2
        assert all(p["allow_elastic"] is False for p in patches)
        mine = next(
            p
            for p in patches
            if any(
                o.get("op") == "upsert_commitment"
                and o["commitment"]["person_id"] == str(ea)
                for o in p["ops"]
            )
        )
        # 40% + self-filled 50% = 90% would pass only with elastic quota.
        assert (
            dec("emp_a", mine["id"], "approved", self_workload_percent=50).status_code
            == 409
        )
        assert _q(db, CC, goal_id=UUID(gid), employee_id=ea) == []


def test_nere2535_closing_redacted_mentor_and_draft_stage_titles(
    env: _Env, client: TestClient, db: Session
) -> None:
    r_set = _q(db, CS, org_id=env.oid)[0]
    prev_vis = r_set.visibility_mode
    r_set.visibility_mode = cap.VisibilityMode.DEPARTMENT_SCOPED
    _mode(db, env.oid, "manager_routed")
    db.commit()

    gids, pids = list[UUID](), list[UUID]()
    w2_s, w2_e = W2.isoformat(), W2_E.isoformat()
    b1, b2, ea = env.eid["emp_b1"], env.eid["emp_b2"], env.eid["emp_a"]

    def post(r: str, p: str, js: object = None):
        return _call(client, env, r, "post", p, js)

    def get(r: str, p: str):
        return _call(client, env, r, "get", p)

    try:
        # 1. Redacted mentor vs redacted execution work-level projection
        gm = cm.CollabGoal(
            org_id=env.oid,
            title="脱敏带教空位测试",
            target_start=W2,
            target_end=W2_E,
            owner_user_id=env.uid["owner"],
            status=cm.GoalStatus.ACTIVE,
        )
        db.add(gm)
        db.flush()
        gids.append(gm.id)
        wm = cm.CollabWork(
            org_id=env.oid,
            goal_id=gm.id,
            title="仅脱敏带教项",
            deliverable="d",
            window_start=W2,
            window_end=W2_E,
            work_kind=cm.WorkKind.EXECUTION,
        )
        we = cm.CollabWork(
            org_id=env.oid,
            goal_id=gm.id,
            title="脱敏执行项",
            deliverable="d",
            window_start=W2,
            window_end=W2_E,
            work_kind=cm.WorkKind.EXECUTION,
        )
        db.add_all([wm, we])
        db.flush()
        db.add_all(
            [
                CC(
                    org_id=env.oid,
                    goal_id=gm.id,
                    work_id=wm.id,
                    employee_id=b1,
                    role_in_work="mentor",
                    allocation_percent=10,
                    start_date=W2,
                    end_date=W2_E,
                ),
                CC(
                    org_id=env.oid,
                    goal_id=gm.id,
                    work_id=we.id,
                    employee_id=b2,
                    role_in_work="execution",
                    allocation_percent=20,
                    start_date=W2,
                    end_date=W2_E,
                ),
            ]
        )
        db.commit()

        gd = get("owner", f"/goals/{gm.id}")
        assert gd.status_code == 200
        g_json = gd.json()
        works_by_id = {w["id"]: w for w in g_json["works"]}
        assert works_by_id[str(wm.id)]["has_execution_commitment"] is False
        assert works_by_id[str(we.id)]["has_execution_commitment"] is True
        cmts_m = [c for c in g_json["commitments"] if c["work_id"] == str(wm.id)]
        assert len(cmts_m) == 1 and cmts_m[0]["person_redacted"] is True
        assert (
            cmts_m[0]["employee_id"] is None
            and cmts_m[0]["role_in_work"] is None
            and cmts_m[0]["allocation_percent"] is None
        )

        # 2. PatchOut.stage_titles draft & redaction guard under department_scoped
        cg_r = post(
            "admin",
            "/goals",
            {
                "title": "部门A绝密草案",
                "description": "d",
                "target_start": w2_s,
                "target_end": w2_e,
            },
        )
        assert cg_r.status_code == 201
        g_priv = str(cg_r.json()["id"])
        gids.append(UUID(g_priv))
        s_a, w_da, w_db = str(u()), str(u()), str(u())
        assert (
            _call(
                client,
                env,
                "admin",
                "patch",
                f"/goals/{g_priv}",
                {
                    "upsert_stages": [
                        {
                            "id": s_a,
                            "title": "部门A绝密阶段_STAGE",
                            "window_start": w2_s,
                            "window_end": w2_e,
                            "sort_order": 0,
                        }
                    ],
                    "upsert_works": [
                        {
                            "id": w_da,
                            "title": "A部工作",
                            "parent_work_id": s_a,
                            "window_start": w2_s,
                            "window_end": w2_e,
                            "allocation_percent": 20,
                            "draft_spec": {"candidate_id": str(ea)},
                        },
                        {
                            "id": w_db,
                            "title": "跨部门支援工作",
                            "parent_work_id": s_a,
                            "window_start": w2_s,
                            "window_end": w2_e,
                            "allocation_percent": 20,
                            "draft_spec": {"candidate_id": str(b1)},
                        },
                    ],
                },
            ).status_code
            == 200
        )
        pub_p = post(
            "admin",
            f"/goals/{g_priv}/publish",
            {"rejection_mode": "all_or_nothing", "allow_elastic": True},
        )
        assert pub_p.status_code == 200
        pids.extend(UUID(p["id"]) for p in pub_p.json()["patches"])

        assert get("emp_b3", f"/goals/{g_priv}").status_code == 403
        b3_priv = [
            p for p in get("emp_b3", "/patches").json() if p["goal_id"] == g_priv
        ]
        assert b3_priv and all(p["stage_titles"] == {} for p in b3_priv)

        admin_st = {
            k: v
            for p in get("admin", "/patches").json()
            if p["goal_id"] == g_priv
            for k, v in p["stage_titles"].items()
        }
        assert (
            admin_st.get(w_da) == "部门A绝密阶段_STAGE"
            and admin_st.get(w_db) == "部门A绝密阶段_STAGE"
        )

        for role in ("emp_b1", "mgr_b"):
            ps_role = [
                p for p in get(role, "/patches").json() if p["goal_id"] == g_priv
            ]
            by_wid = {
                op["commitment"]["work_id"]: p["stage_titles"]
                for p in ps_role
                for op in p["ops"]
                if op.get("op") == "upsert_commitment"
            }
            assert by_wid[w_db].get(w_db) == "部门A绝密阶段_STAGE"
            assert by_wid[w_da] == {}
    finally:
        if pids:
            pts = [InboxTargetType.COLLAB_PATCH, InboxTargetType.COLLAB_PATCH_ADJUST]
            db.exec(
                InboxItem.__table__.delete().where(
                    InboxItem.org_id == env.oid,
                    InboxItem.target_type.in_(pts),
                    InboxItem.target_id.in_(pids),
                )
            )  # type: ignore[attr-defined]
            for tbl, col_f in (
                (CC, CC.source_patch_id),
                (cm.CollabPatchApproval, cm.CollabPatchApproval.patch_id),
                (CP, CP.id),
            ):
                db.exec(tbl.__table__.delete().where(col_f.in_(pids)))  # type: ignore[attr-defined]
        for gid in gids:
            for m in (CC, cm.CollabRelation, cm.CollabWork, cm.CollabGoal):
                db.exec(
                    m.__table__.delete().where(
                        (m.id if m is cm.CollabGoal else m.goal_id) == gid
                    )
                )  # type: ignore[attr-defined]
        r_set.visibility_mode = prev_vis
        _mode(db, env.oid, "manager_routed")
        db.commit()


@contextmanager
def _inv_goal_ctx(
    env: _Env, client: TestClient, db: Session
) -> Generator[tuple[str, str, UUID, list[UUID], Any, Any]]:
    _mode(db, env.oid, "direct_consent")
    b2, g_id, s_id, w_id, pids = env.eid["emp_b2"], "", str(u()), str(u()), list[UUID]()
    w1_s, w1_e, w2_e = W1.isoformat(), W1_E.isoformat(), W2_E.isoformat()
    res = _call(
        client,
        env,
        "mgr_b",
        "post",
        "/goals",
        {"title": "邀请卡边界测试", "target_start": w1_s, "target_end": w2_e},
    )
    assert res.status_code == 201
    g_id = str(res.json()["id"])
    try:
        pr = _call(
            client,
            env,
            "mgr_b",
            "patch",
            f"/goals/{g_id}",
            {
                "upsert_stages": [
                    {
                        "id": s_id,
                        "title": "联调阶段",
                        "stage_goal": "打通联调",
                        "window_start": w1_s,
                        "window_end": w2_e,
                        "sort_order": 0,
                    }
                ],
                "upsert_works": [
                    {
                        "id": w_id,
                        "title": "核心联调",
                        "parent_work_id": s_id,
                        "window_start": w1_s,
                        "window_end": w1_e,
                        "allocation_percent": 40,
                    }
                ],
            },
        )
        assert pr.status_code == 200
        c_id = u()
        db.add(
            CC(
                id=c_id,
                org_id=env.oid,
                goal_id=UUID(g_id),
                work_id=UUID(w_id),
                employee_id=b2,
                role_in_work="execution",
                allocation_percent=40,
                start_date=W1,
                end_date=W1_E,
                status=cm.CommitmentStatus.ACTIVE,
            )
        )
        db.commit()

        def ib_det_for(pid: str, role: str = "emp_b2") -> dict[str, Any]:
            url = f"/api/v1/orgs/{env.oid}/me/inbox"
            items = client.get(url, headers=env.h[role]).json()["data"]
            iid = next(it for it in items if it.get("target_id") == pid)["id"]
            return client.get(f"{url}/{iid}", headers=env.h[role]).json()[
                "collab_invitation"
            ]

        def mk_patch(
            ops: list[dict[str, Any]], note: str = "调整", role: str = "mgr_b"
        ) -> str:
            r = _call(
                client,
                env,
                role,
                "post",
                "/patches",
                {"goal_id": g_id, "kind": "adjust", "note": note, "ops": ops},
            )
            assert r.status_code == 201, r.text
            pid = str(r.json()["id"])
            pids.append(UUID(pid))
            return pid

        yield g_id, w_id, c_id, pids, mk_patch, ib_det_for
    finally:
        if pids:
            pts = [InboxTargetType.COLLAB_PATCH, InboxTargetType.COLLAB_PATCH_ADJUST]
            db.exec(
                InboxItem.__table__.delete().where(
                    InboxItem.org_id == env.oid,
                    InboxItem.target_type.in_(pts),
                    InboxItem.target_id.in_(pids),
                )
            )  # type: ignore[attr-defined]
            for tbl, col_f in (
                (CC, CC.source_patch_id),
                (cm.CollabPatchApproval, cm.CollabPatchApproval.patch_id),
                (CP, CP.id),
            ):
                db.exec(tbl.__table__.delete().where(col_f.in_(pids)))  # type: ignore[attr-defined]
        for m in (CC, cm.CollabRelation, cm.CollabWork, cm.CollabGoal):
            db.exec(
                m.__table__.delete().where(
                    (m.id if m is cm.CollabGoal else m.goal_id) == UUID(g_id)
                )
            )  # type: ignore[attr-defined]
        _mode(db, env.oid, "manager_routed")
        db.commit()


def _reuse_op(cid: UUID, eid: UUID, wid: str, pct: int = 50) -> dict[str, Any]:
    return {
        "op": "upsert_commitment",
        "commitment": {
            "commitment_id": str(cid),
            "person_id": str(eid),
            "work_id": wid,
            "allocation_percent": pct,
            "start_date": W1.isoformat(),
            "end_date": W1_E.isoformat(),
            "role_in_work": "execution",
        },
    }


def _sh_op(wid: str, delta: int = 7, shift_c: bool = True) -> dict[str, Any]:
    return {
        "op": "shift_work_window",
        "work_id": wid,
        "delta_days": delta,
        "shift_commitments": shift_c,
    }


def test_cb6_reuse_commitment_id_and_bilingual_adjust(
    env: _Env, client: TestClient, db: Session
) -> None:
    with _inv_goal_ctx(env, client, db) as (_g, w_id, c_id, _p, mk_patch, ib_det):
        pid = mk_patch([_reuse_op(c_id, env.eid["emp_b2"], w_id)], note="加量不双计")
        d = ib_det(pid)
        assert (d["current_percent"], d["after_percent"], d["overloaded"]) == (
            60,
            70,
            False,
        )
        assert [i["is_shift"] for i in d["items"]] == [False]
        res = client.post(
            f"/api/v1/orgs/{env.oid}/collab/patches/{pid}/adjust-request",
            json={"message": "Need shift", "suggested_days_per_week": 1.5},
            headers={**env.h["emp_b2"], "Accept-Language": "en"},
        )
        assert res.status_code == 200
        row = db.exec(
            select(InboxItem).where(
                InboxItem.org_id == env.oid,
                InboxItem.target_type == InboxTargetType.COLLAB_PATCH_ADJUST,
                InboxItem.target_id == UUID(pid),
            )
        ).one()
        assert "建议每周 1.5 天" in row.message and "Suggested" not in row.message
        assert "Suggested 1.5d/wk" in (row.message_en or "") and "建议每周" not in (
            row.message_en or ""
        )


def test_cb5_shift_work_window_invitation_details(
    env: _Env, client: TestClient, db: Session
) -> None:
    with _inv_goal_ctx(env, client, db) as (_g, w_id, _c, _p, mk_patch, ib_det):
        d = ib_det(mk_patch([_sh_op(w_id, 7)], note="延后一周"))
        assert d["can_decide"] is True and len(d["items"]) == 1
        it = d["items"][0]
        assert (
            it["previous_window_start"],
            it["previous_window_end"],
            it["window_start"],
            it["window_end"],
            it["stage_title"],
            it["stage_goal"],
            it["days_per_week"],
        ) == (
            W1.isoformat(),
            W1_E.isoformat(),
            W2.isoformat(),
            W2_E.isoformat(),
            "联调阶段",
            "打通联调",
            2.0,
        )
        assert it["is_own"] is True and it["is_shift"] is True


def test_nere2796_invitation_items_flag_only_the_viewers_own_commitments(
    env: _Env, client: TestClient, db: Session
) -> None:
    b1, b2 = env.eid["emp_b1"], env.eid["emp_b2"]
    with _inv_goal_ctx(env, client, db) as (_g, wid, cid, _p, mk_patch, _ib):
        inbox = f"/api/v1/orgs/{env.oid}/me/inbox"

        # The viewer's inbox row id comes straight from the table; only the
        # detail read under test goes through HTTP.
        def card(role: str, pid: str) -> dict[str, Any]:
            iid = db.exec(
                select(InboxItem.id)
                .where(
                    InboxItem.org_id == env.oid,
                    InboxItem.target_type == InboxTargetType.COLLAB_PATCH,
                    InboxItem.target_id == UUID(pid),
                    InboxItem.recipient_user_id == env.uid[role],
                )
                .limit(1)
            ).one()
            return client.get(f"{inbox}/{iid}", headers=env.h[role]).json()[
                "collab_invitation"
            ]

        multi = mk_patch(
            [_reuse_op(u(), b1, wid, 10), _reuse_op(u(), b2, wid, 10)], role="admin"
        )
        mixed = mk_patch(
            [_reuse_op(cid, b2, wid, 41), _sh_op(wid, 7), _reuse_op(u(), b1, wid, 10)],
            role="admin",
        )

        def own(role: str, pid: str) -> list[tuple[Any, ...]]:
            return [
                (r["allocation_percent"], r["window_start"])
                for r in card(role, pid)["items"]
                if r["is_own"]
            ]

        # Multi-person upsert: each viewer owns only the row that names them.
        assert own("emp_b1", multi) == [(10, W1.isoformat())]
        # Own non-half-day shift (exact 41% survives) plus a colleague's new commitment.
        assert own("emp_b2", mixed) == [(41, W2.isoformat())]
        assert own("emp_b1", mixed) == [(10, W1.isoformat())]
        mgr = card("mgr_b", mixed)
        assert mgr["items"] and not any(r["is_own"] for r in mgr["items"])


def test_nere2796_shift_invitation_spans_known_and_unknown_weeks(
    env: _Env, client: TestClient, db: Session
) -> None:
    b2 = env.eid["emp_b2"]
    with _inv_goal_ctx(env, client, db) as (_g, wid, cid, _ps, propose, read):
        # Propose while W1 and W2 both have a confirmed load, then lose W2's record.
        pid = propose([_reuse_op(cid, b2, wid, 41), _sh_op(wid, 3)], role="admin")
        (known,) = _q(db, CWk, org_id=env.oid, employee_id=b2, week_start=W2)
        saved = known.model_dump()
        db.delete(known)
        db.commit()
        try:
            card = read(pid)
            assert card["workload_unknown"] is True
            (row,) = [r for r in card["items"] if r["is_own"]]
            assert (
                row["allocation_percent"],
                row["window_start"],
                row["window_end"],
            ) == (41, "2026-12-10", "2026-12-14")
            mgr = read(pid, "mgr_b")
            assert mgr["items"] and not any(r["is_own"] for r in mgr["items"])
        finally:
            db.add(CWk.model_validate(saved))
            db.commit()


def test_nere2796_projection_failure_is_explicit(
    env: _Env, client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_projection(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("synthetic projection failure")

    with _inv_goal_ctx(env, client, db) as (_g, wid, _c, _ps, mk_patch, _ib):
        pid = mk_patch([_sh_op(wid, 7)])
        ok = _call(client, env, "emp_b2", "get", f"/patches/{pid}")
        assert ok.status_code == 200 and ok.json()["impact_available"] is True
        monkeypatch.setattr(q, "_project_load_impact", fail_projection)
        res = _call(client, env, "emp_b2", "get", f"/patches/{pid}")
        assert res.status_code >= 400 or res.json()["impact_available"] is False


def test_cb6_two_shifts_project_one_final_commitment(
    env: _Env, client: TestClient, db: Session
) -> None:
    with _inv_goal_ctx(env, client, db) as (_, wid, _, _, propose, read):
        op = _sh_op(wid, 1)
        card = read(propose([op, dict(op)]))
        assert (card["current_percent"], card["after_percent"]) == (60, 60)
        assert card["needs_sprint_quota"] is False
        (row,) = card["items"]
        assert (
            row["previous_window_start"],
            row["previous_window_end"],
            row["window_start"],
            row["window_end"],
        ) == ("2026-12-07", "2026-12-11", "2026-12-09", "2026-12-13")


def test_cb5_work_delay_invitation_has_actionable_details(
    env: _Env, client: TestClient, db: Session
) -> None:
    with _inv_goal_ctx(env, client, db) as (_, wid, _, _, propose, read):
        op = {
            "op": "inject_rt_feedback",
            "kind": "work_delay",
            "work_id": wid,
            "delay_days": 7,
            "shift_commitments": True,
        }
        card = read(propose([op]))
        assert card["is_self_consent"] and card["can_decide"]
        (row,) = card["items"]
        assert (row["previous_window_start"], row["window_start"]) == (
            "2026-12-07",
            "2026-12-14",
        )


def test_cb5_goal_owner_managed_shift_and_mentor_redaction(
    env: _Env, client: TestClient, db: Session
) -> None:
    r_set = _q(db, CS, org_id=env.oid)[0]
    prev_vis = r_set.visibility_mode
    r_set.visibility_mode = cap.VisibilityMode.DEPARTMENT_SCOPED
    db.commit()
    try:
        for ws in (W1, W2):
            db.add(
                CWk(
                    org_id=env.oid,
                    employee_id=env.eid["emp_a"],
                    week_start=ws,
                    other_percent=20,
                    confirmed_by_user_id=env.uid["admin"],
                )
            )
        with _inv_goal_ctx(env, client, db) as (gid, wid, _, _, mk_patch, ib_det):
            db.add(
                CC(
                    org_id=env.oid,
                    goal_id=UUID(gid),
                    work_id=UUID(wid),
                    employee_id=env.eid["emp_a"],
                    role_in_work="mentor",
                    allocation_percent=10,
                    start_date=W1,
                    end_date=W1_E,
                    status=cm.CommitmentStatus.ACTIVE,
                )
            )
            db.commit()
            card = ib_det(mk_patch([_sh_op(wid, 7)], role="admin"), "mgr_b")
            assert card["can_decide"] and len(card["items"]) == 1
            assert card["items"][0]["mentor_days_per_week"] is None
            assert card["items"][0]["mentor_name"] == "其他部门成员（细节已隐藏）"
            c2 = ib_det(mk_patch([_sh_op(wid, 7, False)], role="admin"), "mgr_b")
            assert c2["items"] == [] and c2["can_decide"] is False
    finally:
        db.exec(
            CWk.__table__.delete().where(
                CWk.org_id == env.oid, CWk.employee_id == env.eid["emp_a"]
            )
        )  # type: ignore[attr-defined]
        r_set.visibility_mode = prev_vis
        db.commit()


def _approve_b2(client: TestClient, env: _Env, pid: str) -> None:
    r = _call(
        client,
        env,
        "emp_b2",
        "post",
        f"/patches/{pid}/decide",
        {"decision": "approved"},
    )
    assert r.status_code == 200 and r.json()["status"] == "committed"


def test_cb6_committed_shift_then_replace_keeps_original_comparison(
    env: _Env, client: TestClient, db: Session
) -> None:
    with _inv_goal_ctx(env, client, db) as (_, wid, cid, _, propose, read):
        pid = propose([_sh_op(wid, 1), _reuse_op(cid, env.eid["emp_b2"], wid)])
        pending = read(pid)
        assert (pending["current_percent"], pending["after_percent"]) == (60, 70)
        _approve_b2(client, env, pid)
        card = read(pid)
        assert (card["current_percent"], card["after_percent"]) == (60, 70)
        (row,) = card["items"]
        assert row["window_start"] == "2026-12-07"
        assert row["previous_window_start"] is None


def test_cb5_shift_then_remove_work_has_no_surviving_reschedule(
    env: _Env, client: TestClient, db: Session
) -> None:
    with _inv_goal_ctx(env, client, db) as (_, wid, _, _, propose, read):
        card = read(propose([_sh_op(wid, 1), {"op": "remove_work", "work_id": wid}]))
        assert not any(
            row["work_id"] == wid and row["window_start"] == "2026-12-08"
            for row in card["items"]
        )


def test_cb6_legacy_committed_without_diff_omits_unreliable_comparison(
    env: _Env, client: TestClient, db: Session
) -> None:
    from app.domains.collab import patch_codec

    with _inv_goal_ctx(env, client, db) as (_, wid, cid, _, propose, read):
        pid = propose([_sh_op(wid, 1), _reuse_op(cid, env.eid["emp_b2"], wid)])
        _approve_b2(client, env, pid)
        pr = db.get(CP, UUID(pid))
        assert pr is not None
        pr.ops = [
            {k: v for k, v in op.items() if k != "committed_diff"}
            if op.get("op") == "patch_meta"
            else op
            for op in pr.ops
            if not (
                op.get("op") == "patch_meta" and set(op) <= {"op", "committed_diff"}
            )
        ]
        db.add(pr)
        db.commit()
        card = read(pid)
        assert card["current_percent"] is None and card["current_days_per_week"] is None
        assert card["after_percent"] == 70
        (row,) = card["items"]
        assert row["window_start"] == "2026-12-07"
        assert (
            row["previous_window_start"] is None and row["previous_window_end"] is None
        )
        bad_row = {
            "commitment_id": str(cid),
            "employee_id": str(env.eid["emp_b2"]),
            "work_id": wid,
            "role_in_work": "execution",
            "from_upsert": True,
            "person_name": "PII",
            "before": None,
            "after": None,
        }
        with pytest.raises(patch_codec.PatchInvalid):
            patch_codec.decode_patch(
                [{"op": "patch_meta", "committed_diff": [bad_row]}]
            )


def test_cb6_committed_replacement_keeps_cancelled_baseline(
    env: _Env, client: TestClient, db: Session
) -> None:
    from app.domains.collab import commit_gate

    with _inv_goal_ctx(env, client, db) as (gid, wid, cid, pids, _, read):
        goal = db.get(cm.CollabGoal, UUID(gid))
        assert goal is not None
        goal.status = cm.GoalStatus.ACTIVE
        db.add(goal)
        db.commit()
        mgr = Principal(
            ActorKind.USER,
            env.oid,
            env.uid["mgr_b"],
            env.eid["mgr_b"],
            False,
            frozenset({env.db_}),
        )
        _, [patch], _ = commit_gate.apply_active_plan_changes(
            mgr,
            db,
            goal.id,
            {
                "cancel_commitment_ids": [str(cid)],
                "add_commitments": [
                    {
                        "work_id": wid,
                        "employee_id": str(env.eid["emp_b2"]),
                        "allocation_percent": 50,
                        "replaces_commitment_id": str(cid),
                    }
                ],
            },
        )
        pids.append(patch.id)
        pid = str(patch.id)
        db.commit()
        before = read(pid)
        _approve_b2(client, env, pid)
        after = read(pid)
        assert (before["current_percent"], before["after_percent"]) == (60, 70)
        assert (after["current_percent"], after["after_percent"]) == (60, 70)


def test_cb6_committed_temp_id_is_counted_once(
    env: _Env, client: TestClient, db: Session
) -> None:
    with _inv_goal_ctx(env, client, db) as (gid, _, _, _, propose, read):
        wid = str(u())
        insert = {
            "op": "add_work",
            "work": {
                "work_id": wid,
                "goal_id": gid,
                "title": "补充联调",
                "deliverable": "",
                "window_start": W1.isoformat(),
                "window_end": W1_E.isoformat(),
                "allocation_percent": 10,
            },
        }
        assign = _reuse_op(u(), env.eid["emp_b2"], wid, 10)
        assign["commitment"]["commitment_id"] = "tmp-c1"
        pid = propose([insert, assign])
        before = read(pid)
        _approve_b2(client, env, pid)
        after = read(pid)
        assert (before["current_percent"], before["after_percent"]) == (60, 70)
        assert (after["current_percent"], after["after_percent"]) == (60, 70)


def test_cb5_redacted_participant_dedups_work_and_clears_personal_fields(
    env: _Env, client: TestClient, db: Session
) -> None:
    r_set = _q(db, CS, org_id=env.oid)[0]
    prev_vis = r_set.visibility_mode
    r_set.visibility_mode = cap.VisibilityMode.DEPARTMENT_SCOPED
    db.commit()
    try:
        for k in ("emp_a", "owner"):
            db.add(
                CWk(
                    org_id=env.oid,
                    employee_id=env.eid[k],
                    week_start=W1,
                    other_percent=20,
                    confirmed_by_user_id=env.uid["admin"],
                )
            )
        with _inv_goal_ctx(env, client, db) as (_g, wid, _, _, mk_patch, ib_det):
            op1 = _reuse_op(u(), env.eid["emp_a"], wid, 20)
            op2 = _reuse_op(u(), env.eid["owner"], wid, 10)
            op2["commitment"]["role_in_work"] = "mentor"
            card = ib_det(mk_patch([op1, op2], role="admin"), "mgr_b")
            (row,) = card["items"]
            assert row["person_redacted"] is True and row["role_in_work"] == "execution"
            assert row["is_own"] is False
            cleared = (
                "previous_window_start previous_window_end window_start window_end "
                "days_per_week allocation_percent mentor_name mentor_days_per_week "
                "mentee_name subject_employee_name"
            ).split()
            assert all(row[fk] is None for fk in cleared)
    finally:
        db.exec(
            CWk.__table__.delete().where(
                CWk.org_id == env.oid,
                CWk.employee_id.in_([env.eid["emp_a"], env.eid["owner"]]),
            )
        )  # type: ignore[attr-defined]
        r_set.visibility_mode = prev_vis
        db.commit()


def test_decide_idempotency_key_and_subgraph_differential_nere2693(
    env: _Env, client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:

    from sqlalchemy import insert
    from sqlmodel import col

    from app.domains.collab import commit_gate, graph_store
    from app.domains.org.models import Department, Employee, EmploymentStatus

    oid, ow = env.oid, env.uid["owner"]
    n_d, n_e, n_g = 3, 12, 4
    d_ids, e_ids = [u() for _ in range(n_d)], [u() for _ in range(n_e)]
    g_ids, w_ids, c_ids, p_ids, cw_ids = ([u() for _ in range(n_g)] for _ in range(5))

    def _ins(tbl: Any, ck: str, cv: tuple[Any, ...], rk: str, rows: list[Any]) -> None:
        base = {"org_id": oid, **dict(zip(ck.split(), cv, strict=True))}
        ks = rk.split()
        db.execute(
            insert(tbl), [{**base, **dict(zip(ks, r, strict=True))} for r in rows]
        )

    _ins(Department, "", (), "id name", [(d, f"SD-{i}") for i, d in enumerate(d_ids)])
    er = [
        (e, f"S-{i:04d}", f"SE-{i}", f"s{i}@e.com", d_ids[i % n_d])
        for i, e in enumerate(e_ids)
    ]
    _ins(
        Employee,
        "employment_status",
        (EmploymentStatus.ACTIVE,),
        "id employee_number display_name email department_id",
        er,
    )
    cwc = "week_start other_percent confirmed_by_user_id"
    _ins(
        cap.CapacityWeek,
        cwc,
        (W1, 20, ow),
        "id employee_id",
        [(cw_ids[i], e_ids[i]) for i in range(n_g)],
    )
    gc = "description target_start target_end priority owner_user_id origin status revision"
    gv = ("", W1, W1_E, 0, ow, "web", cm.GoalStatus.ACTIVE, 1)
    _ins(
        cm.CollabGoal, gc, gv, "id title", [(g, f"SG-{i}") for i, g in enumerate(g_ids)]
    )
    wc = "deliverable window_start window_end work_kind status"
    wv = ("", W1, W1_E, cm.WorkKind.EXECUTION, cm.WorkStatus.OPEN)
    _ins(
        cm.CollabWork,
        wc,
        wv,
        "id goal_id title",
        [(w_ids[i], g_ids[i], f"SW-{i}") for i in range(n_g)],
    )
    cc = "role_in_work allocation_percent start_date end_date status tracking_state"
    cv = (
        "execution",
        20,
        W1,
        W1_E,
        cm.CommitmentStatus.ACTIVE,
        cm.CommitmentTrackingState.NO_TASKS,
    )
    _ins(
        cm.CollabCommitment,
        cc,
        cv,
        "id goal_id work_id employee_id",
        [(c_ids[i], g_ids[i], w_ids[i], e_ids[i]) for i in range(n_g)],
    )
    pc = "kind status proposed_by_user_id base_revision hold_expires_at"
    pv = (
        cm.PatchKind.PROPOSE,
        cm.PatchStatus.PENDING,
        ow,
        1,
        datetime(2099, 1, 1, tzinfo=UTC),
    )
    # background patch 0 holds 1% of the employee under test (overlap case)
    bg = [(env.eid["emp_b3"], 1), *((e_ids[i], 10) for i in range(1, n_g))]
    pr = [
        (p_ids[i], g_ids[i], [_reuse_op(u(), e, str(w_ids[i]), pct)])
        for i, (e, pct) in enumerate(bg)
    ]
    _ins(cm.CollabPatch, pc, pv, "id goal_id ops", pr)
    db.commit()
    try:
        from app.domains.audit.models import ActorKind, AuditEvent
        from app.domains.collab import outputs as collab_outputs

        with _inv_goal_ctx(env, client, db) as (gid, wid, _, _, mk_patch, _):
            op2 = [
                _reuse_op(u(), env.eid["emp_b3"], wid, 5),
                _reuse_op(u(), env.eid["emp_b2"], wid, 5),
            ]
            pid2 = mk_patch(op2)
            # NERE-2756: one two-approver patch serves both the differential (b2's final,
            # committing approval) and the idempotency replay.
            p_b2 = Principal(
                ActorKind.USER,
                oid,
                env.uid["emp_b2"],
                env.eid["emp_b2"],
                False,
                frozenset(),
            )
            lwg = graph_store.load_world_graph

            def _run_dec(force_full: bool) -> tuple[Any, ...]:
                if force_full:
                    monkeypatch.setattr(
                        graph_store,
                        "load_world_graph",
                        lambda s, o, **kw: lwg(s, o, **{**kw, "employee_ids": None}),
                    )
                db.expire_all()
                sp = db.begin_nested()
                try:
                    row = commit_gate.decide_patch(
                        p_b2,
                        db,
                        UUID(pid2),
                        decision=cm.ApprovalDecision.APPROVED,
                        now=NOW,
                    )
                    db.flush()
                    cs = _q(
                        db, cm.CollabCommitment, org_id=oid, source_patch_id=UUID(pid2)
                    )
                    cmts = sorted(
                        (c.employee_id, c.work_id, c.allocation_percent, c.status)
                        for c in cs
                    )
                    ap = _q(db, cm.CollabPatchApproval, org_id=oid, patch_id=UUID(pid2))
                    apprs = sorted(
                        (a.approver_user_id, a.approval_role, a.decision) for a in ap
                    )
                    auds = sorted(
                        e.action
                        for e in _q(db, AuditEvent, org_id=oid, target_id=UUID(pid2))
                    )
                    return row.status, cmts, apprs, auds
                finally:
                    sp.rollback()
                    if force_full:
                        monkeypatch.undo()

            wg_s: list[tuple[int, set[str], set[str]]] = []
            sn_p: list[set[UUID]] = []
            ppl_s: list[tuple[int, int]] = []
            wl_n = 0
            o_snap, o_wl = (
                commit_gate._load_pending_snapshot,
                collab_outputs.get_workload_output,
            )
            from app.domains.collab import queries as collab_queries

            o_ppl = collab_queries._people

            def _spy_wg(s: Any, o: Any, **kw: Any) -> Any:
                g = lwg(s, o, **kw)
                wg_s.append(
                    (
                        len(g.people),
                        {w.work_id for w in g.works},
                        {c.commitment_id for c in g.all_commitments()},
                    )
                )
                return g

            def _spy_snap(s: Any, o: Any, ga: Any, eff: Any, **kw: Any) -> Any:
                res = o_snap(s, o, ga, eff, **kw)
                sn_p.append({r.id for r in res[0]})
                return res

            def _spy_ppl(s: Any, o: Any, **kw: Any) -> Any:
                es, um = o_ppl(s, o, **kw)
                ppl_s.append((len(es), len(um)))
                return es, um

            def _spy_wl(*a: Any, **kw: Any) -> Any:
                nonlocal wl_n
                wl_n += 1
                return o_wl(*a, **kw)

            def _spy_on() -> None:
                monkeypatch.setattr(graph_store, "load_world_graph", _spy_wg)
                monkeypatch.setattr(commit_gate, "_load_pending_snapshot", _spy_snap)
                monkeypatch.setattr(collab_queries, "_people", _spy_ppl)
                monkeypatch.setattr(collab_outputs, "get_workload_output", _spy_wl)

            _spy_on()
            dec = f"{env.url}/patches/{pid2}/decide"
            r_p = client.post(
                dec, headers=env.h["emp_b3"], json={"decision": "approved"}
            )
            assert r_p.status_code == 200 and r_p.json()["status"] == "pending"
            pend_ppl = list(ppl_s)
            monkeypatch.undo()
            assert _run_dec(False) == _run_dec(True)
            _spy_on()
            hdrs = {**env.h["emp_b2"], "Idempotency-Key": "nere2693-idem-1"}
            r1 = client.post(dec, headers=hdrs, json={"decision": "approved"})
            r2 = client.post(dec, headers=hdrs, json={"decision": "approved"})
            r3 = client.post(
                dec, headers=hdrs, json={"decision": "rejected", "reason": "x"}
            )
            monkeypatch.undo()
            assert (r1.status_code, r2.status_code, r3.status_code) == (200, 200, 409)
            assert (
                r1.json()["status"] == "committed"
                and r2.json()["id"] == r1.json()["id"]
            )
            assert (
                wl_n == 0 and wg_s and sn_p and pend_ppl and len(ppl_s) > len(pend_ppl)
            )
            assert all(ne < n_e and nu < n_e for ne, nu in ppl_s)
            ws0, cs0 = {str(x) for x in w_ids[1:]}, {str(x) for x in c_ids[1:]}
            assert all(
                n < n_e and not (ws & ws0) and not (cs & cs0) for n, ws, cs in wg_s
            )
            assert all(not (ps & set(p_ids[1:])) for ps in sn_p)
            assert any(p_ids[0] in ps for ps in sn_p)  # overlapping hold is in scope
            apprs = _q(db, cm.CollabPatchApproval, org_id=oid, patch_id=UUID(pid2))
            assert sum(1 for a in apprs if a.approver_user_id == env.uid["emp_b2"]) == 1
    finally:
        db.rollback()
        try:
            for tbl, ids in (
                (cm.CollabPatch, p_ids),
                (cm.CollabCommitment, c_ids),
                (cm.CollabWork, w_ids),
                (cm.CollabGoal, g_ids),
                (cap.CapacityWeek, cw_ids),
                (Employee, e_ids),
                (Department, d_ids),
            ):
                db.exec(tbl.__table__.delete().where(col(tbl.id).in_(ids)))  # type: ignore[attr-defined]
            db.commit()
        except Exception:
            db.rollback()
            raise


def _cleanup_patches(db: Session, pids: list[UUID]) -> None:
    if not pids:
        return
    db.exec(CC.__table__.delete().where(CC.source_patch_id.in_(pids)))  # type: ignore[attr-defined]
    db.exec(
        cm.CollabPatchApproval.__table__.delete().where(
            cm.CollabPatchApproval.patch_id.in_(pids)
        )
    )  # type: ignore[attr-defined]
    db.exec(CP.__table__.delete().where(CP.id.in_(pids)))  # type: ignore[attr-defined]
    db.commit()


def test_nere2711_required_approvals_full_chain_both_viewers(
    env: _Env, client: TestClient, db: Session
) -> None:
    """Spec #1: full 3-role chain visible to both proposer and approver before first sign."""
    b1 = env.eid["emp_b1"]
    pids: list[UUID] = []
    _mode(db, env.oid, "manager_routed")

    def h(r: str, m: str, pt: str, js: Any = None) -> httpx.Response:
        return _call(client, env, r, m, pt, js)

    try:
        res = h(
            "admin",
            "post",
            "/patches",
            {"goal_id": str(env.gm), "ops": [_op(b1, env.w2, 10)]},
        )
        assert res.status_code == 201, res.text
        pid = res.json()["id"]
        pids.append(UUID(pid))
        for role in ("admin", "owner", "mgr_b"):
            ra = h(role, "get", f"/patches/{pid}").json()["required_approvals"]
            roles = sorted(a["approval_role"] for a in ra)
            assert roles == ["goal_owner", "manager_of_person", "self_consent"]
            assert all(a["decision"] == "pending" for a in ra)
        ra_admin = h("admin", "get", f"/patches/{pid}").json()["required_approvals"]
        assert all(not a["is_redacted"] for a in ra_admin)
        appr = h("owner", "post", f"/patches/{pid}/decide", {"decision": "approved"})
        assert appr.status_code == 200
        by_role = {a["approval_role"]: a for a in appr.json()["required_approvals"]}
        assert by_role["goal_owner"]["decision"] == "approved"
        assert by_role["manager_of_person"]["decision"] == "pending"
        assert by_role["self_consent"]["decision"] == "pending"
    finally:
        _cleanup_patches(db, pids)
        _mode(db, env.oid)


def test_nere2809_inbox_projects_each_viewers_collab_roles(
    env: _Env, client: TestClient, db: Session
) -> None:
    """Spec #1/#3/#4/#5: per-viewer roles, flat query cost, scoped graph, degraded graph."""
    pids: list[UUID] = []
    _mode(db, env.oid, "manager_routed")

    def flags(role: str, pid: str) -> tuple[bool, bool]:
        rows = client.get(
            f"/api/v1/orgs/{env.oid}/me/inbox",
            headers=env.h[role],
            params={"pending_only": True},
        ).json()["data"]
        row = next(r for r in rows if r["target_id"] == pid)
        return row["is_self_consent"], row["is_manager_approval"]

    try:
        res = _call(
            client,
            env,
            "admin",
            "post",
            "/patches",
            {"goal_id": str(env.gm), "ops": [_op(env.eid["emp_b1"], env.w2, 10)]},
        )
        assert res.status_code == 201, res.text
        pid = res.json()["id"]
        pids.append(UUID(pid))
        assert {r: flags(r, pid) for r in ("emp_b1", "mgr_b", "owner")} == {
            "emp_b1": (True, False),
            "mgr_b": (False, True),
            "owner": (False, True),
        }

        # Role lookups must cost the same for one patch and for many.
        second = _call(
            client,
            env,
            "admin",
            "post",
            "/patches",
            {"goal_id": str(env.gm), "ops": [_op(env.eid["emp_b2"], env.w2, 10)]},
        )
        assert second.status_code == 201 and second.json()["status"] == "pending"
        pids.append(UUID(second.json()["id"]))
        manager = db.get(User, env.uid["mgr_b"])
        assert manager is not None
        principal = get_org_principal(env.oid, manager, db)
        conn = db.connection()
        seen: dict[str, list[str]] = {"all": [], "approvals": [], "settings": []}

        def record(*args: Any) -> None:
            sql = args[2].lower()
            if sql.lstrip().startswith("select"):
                seen["all"].append(sql)
            for key, table in (
                ("approvals", "from collab_patch_approval"),
                ("settings", "from capacity_setting"),
            ):
                if table in sql:
                    seen[key].append(sql)

        def costs(ids: list[UUID]) -> dict[str, int]:
            for v in seen.values():
                v.clear()
            got = q.get_inbox_patch_roles(principal, db, ids)
            assert got == dict.fromkeys(ids, (False, True))
            return {k: len(v) for k, v in seen.items()}

        event.listen(conn, "before_cursor_execute", record)
        try:
            assert costs(pids[:1]) == costs(pids)
        finally:
            event.remove(conn, "before_cursor_execute", record)

        # The graph is scoped to the page's people, never the whole org's history.
        from unittest.mock import patch as mock_patch

        from app.domains.collab import graph_store

        original = graph_store._load_history

        def scoped_history(session: Session, org_id: UUID, *, employee_ids=None):
            assert employee_ids is not None
            return original(session, org_id, employee_ids=employee_ids)

        with mock_patch.object(graph_store, "_load_history", scoped_history):
            assert q.get_inbox_patch_roles(principal, db, pids[:1]) == {
                pids[0]: (False, True)
            }

        # Clashing capability level orders must degrade the role flags, not the inbox.
        sv = capm.CapabilitySchemaVersion
        sid = db.exec(
            select(sv.id).where(
                sv.org_id == env.oid, sv.status == capm.SchemaStatus.ACTIVE
            )
        ).one()
        rubrics = [
            capm.CapabilityDefinition(
                org_id=env.oid,
                schema_version_id=sid,
                key=f"cyclic_{i}",
                name=f"Cycle {i}",
                level_rubric={"levels": [{"key": k} for k in keys]},
            )
            for i, keys in enumerate((("low", "high"), ("high", "low")))
        ]
        db.add_all(rubrics)
        db.commit()
        try:
            response = client.get(
                f"/api/v1/orgs/{env.oid}/me/inbox",
                headers=env.h["mgr_b"],
                params={"pending_only": True},
            )
            assert response.status_code == 200
            row = next(
                r for r in response.json()["data"] if r["target_id"] == str(pids[0])
            )
            assert (row["is_self_consent"], row["is_manager_approval"]) == (
                False,
                False,
            )
        finally:
            for rubric in rubrics:
                db.delete(rubric)
            db.commit()
    finally:
        _cleanup_patches(db, pids)
        _mode(db, env.oid)


def test_nere2809_batch_roles_match_patch_detail(
    env: _Env, client: TestClient, db: Session
) -> None:
    """The page-level batch agrees with the per-patch `my_pending_roles` oracle."""
    sw, ew = W2.isoformat(), W2_E.isoformat()
    ng = {"title": "新目标", "target_start": sw, "target_end": ew, "priority": 10}
    wk = {"work_id": "tw", "goal_id": "d", "title": "联调", "deliverable": "D"}
    w_op = {"op": "add_work", "work": wk | {"window_start": sw, "window_end": ew}}
    c_op = _op(env.eid["emp_b1"], env.w2, 20)["commitment"] | {"work_id": "tw"}
    bodies = (
        {"goal_id": str(env.gm), "ops": [_op(env.eid["emp_b1"], env.w2, 10)]},
        {
            "new_goal": ng,
            "ops": [w_op, {"op": "upsert_commitment", "commitment": c_op}],
        },
    )
    pids: list[UUID] = []
    _mode(db, env.oid, "manager_routed")
    try:
        for body in bodies:
            res = _call(client, env, "admin", "post", "/patches", body)
            assert res.status_code == 201 and res.json()["status"] == "pending"
            pids.append(UUID(res.json()["id"]))
        sc_role, with_roles = "self_consent", set[UUID]()
        for viewer in ("emp_b1", "mgr_b", "owner", "emp_a", "admin"):
            user = db.get(User, env.uid[viewer])
            assert user is not None
            got = q.get_inbox_patch_roles(
                get_org_principal(env.oid, user, db), db, pids
            )
            for pid in pids:
                roles = _call(client, env, viewer, "get", f"/patches/{pid}").json()[
                    "my_pending_roles"
                ]
                want = (sc_role in roles, any(r != sc_role for r in roles))
                assert got.get(pid, (False, False)) == want, (viewer, pid, roles)
                if roles:
                    with_roles.add(pid)
        assert with_roles == set(pids)  # both goal and draft-goal paths are non-trivial
    finally:
        _cleanup_patches(db, pids)
        _mode(db, env.oid)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("person_id", "retired-person-key"),
        ("work_id", "work::hold::legacy"),
    ],
)
def test_nere2809_corrupt_patch_only_drops_its_own_roles(
    env: _Env, client: TestClient, db: Session, field: str, value: str
) -> None:
    """Spec #6: a patch naming a non-UUID person must not fail the whole inbox page."""
    pids: list[UUID] = []
    _mode(db, env.oid, "manager_routed")
    try:
        for emp in ("emp_b1", "emp_b2"):
            res = _call(
                client,
                env,
                "admin",
                "post",
                "/patches",
                {"goal_id": str(env.gm), "ops": [_op(env.eid[emp], env.w2, 10)]},
            )
            assert res.status_code == 201 and res.json()["status"] == "pending"
            pids.append(UUID(res.json()["id"]))
        bad = db.get(CP, pids[1])
        assert bad is not None
        bad.ops = [
            {
                "op": op["op"],
                "commitment": op["commitment"] | {field: value},
            }
            for op in bad.ops
        ]
        db.add(bad)
        db.commit()
        response = client.get(
            f"/api/v1/orgs/{env.oid}/me/inbox",
            headers=env.h["mgr_b"],
            params={"pending_only": True},
        )
        assert response.status_code == 200, response.text
        flags = {
            r["target_id"]: (r["is_self_consent"], r["is_manager_approval"])
            for r in response.json()["data"]
            if r["target_id"] in {str(p) for p in pids}
        }
        assert flags == {str(pids[0]): (False, True), str(pids[1]): (False, False)}
    finally:
        _cleanup_patches(db, pids)
        _mode(db, env.oid)


def test_nere2711_required_approvals_cross_department_redaction(
    env: _Env, client: TestClient, db: Session
) -> None:
    """Spec #2: cross-dept viewer gets real dedup (2 same-week same-state subjects
    collapse to 1 redacted entry each) while a visible viewer sees real projections."""
    b1, b2 = env.eid["emp_b1"], env.eid["emp_b2"]
    pids: list[UUID] = []
    _mode(db, env.oid, "manager_routed")

    def h(r: str, m: str, pt: str, js: Any = None) -> httpx.Response:
        return _call(client, env, r, m, pt, js)

    try:
        res = h(
            "emp_b1",
            "post",
            "/patches",
            {"goal_id": str(env.gr), "ops": [_op(b1, env.wr, 10), _op(b2, env.wr, 10)]},
        )
        assert res.status_code == 201, res.text
        pid = res.json()["id"]
        pids.append(UUID(pid))

        mgr_view = h("mgr_b", "get", f"/patches/{pid}").json()
        ra_vis = mgr_view["required_approvals"]
        assert not mgr_view["has_redacted_cross_department"]
        assert any(a["approval_role"] == "manager_of_person" for a in ra_vis)
        assert any(a["approval_role"] == "self_consent" for a in ra_vis)
        assert any(a["subject_employee_id"] == str(b1) for a in ra_vis)
        assert any(a["subject_employee_id"] == str(b2) for a in ra_vis)
        assert mgr_view["load_impact"], "visible viewer must see real load_impact rows"

        owner_view = h("owner", "get", f"/patches/{pid}").json()
        ra = owner_view["required_approvals"]
        mgr_entries = [a for a in ra if a["approval_role"] == "manager_of_person"]
        assert len(mgr_entries) == 1, "2 same-state subjects must dedup to 1 entry"
        assert mgr_entries[0]["is_redacted"] is True
        for a in ra:
            if a["is_redacted"]:
                assert a["subject_employee_id"] is None
                assert a["subject_employee_name"] is None
        assert owner_view["has_redacted_cross_department"] is True
        li = owner_view["load_impact"]
        assert li, "cross-department viewer must still see redacted load_impact rows"
        assert all(item["is_redacted"] for item in li)
        assert len({(item["week_start"], item["load_state"]) for item in li}) == len(
            li
        ), "2 same-state subjects must dedup to 1 redacted load_impact row"
        for item in li:
            assert item["employee_id"] is None
            assert item["employee_name"] is None
            assert item["before_percent"] is None
            assert item["after_percent"] is None
        assert str(b1) not in str(owner_view) and str(b2) not in str(owner_view)
    finally:
        _cleanup_patches(db, pids)
        _mode(db, env.oid)


def test_nere2711_failed_group_load_impact_computed_once_per_group(
    env: _Env, client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spec #6: a failed linked group's before/after preview is computed once per
    group, not once per failed member row, when listing all members."""

    b1, b2 = env.eid["emp_b1"], env.eid["emp_b2"]
    pids: list[UUID] = []
    _mode(db, env.oid, "direct_consent")

    def h(r: str, m: str, pt: str, js: Any = None) -> httpx.Response:
        return _call(client, env, r, m, pt, js)

    def bump(pct: int) -> None:
        for cw in (b1, b2):
            row = _q(db, CWk, org_id=env.oid, employee_id=cw, week_start=W2)[0]
            row.other_percent = pct
            db.add(row)
        db.commit()

    try:
        res = h(
            "admin",
            "post",
            "/patch-groups",
            {
                "members": [
                    {"goal_id": str(env.gm), "ops": [_op(b1, env.w2, 10)]},
                    {"goal_id": str(env.gr), "ops": [_op(b2, env.wr, 10)]},
                ]
            },
        )
        assert res.status_code == 201, res.text
        grp = res.json()
        pgid = grp["patch_group_id"]
        pids.extend(UUID(m["id"]) for m in grp["patches"])
        bump(95)
        for m in grp["patches"]:
            is_gm = m["goal_id"] == str(env.gm)
            for role in ("emp_b1", "owner") if is_gm else ("emp_b2", "mgr_b"):
                dres = h(
                    role, "post", f"/patches/{m['id']}/decide", {"decision": "approved"}
                )
                assert dres.status_code in (200, 409), (m, dres.status_code, dres.text)
        db.expire_all()

        calls = 0
        original = q._patch_displaced_and_alternatives

        def spy(*args: Any, **kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            return original(*args, **kwargs)

        build_calls = 0
        orig_build = q._build_displaced_and_alternatives

        def build_spy(*args: Any, **kwargs: Any) -> Any:
            nonlocal build_calls
            build_calls += 1
            return orig_build(*args, **kwargs)

        monkeypatch.setattr(q, "_patch_displaced_and_alternatives", spy)
        monkeypatch.setattr(q, "_build_displaced_and_alternatives", build_spy)
        lst = h("owner", "get", f"/patches?patch_group_id={pgid}").json()
        assert len(lst) == 2
        monkeypatch.undo()
        assert any("over_capacity" in (m["fail_reason"] or "") for m in lst), [
            (m["status"], m["fail_reason"]) for m in lst
        ]
        assert calls == 1, "same group must only preview once across its member rows"
        assert build_calls == 0, (
            "failed branch must skip _build_displaced_and_alternatives"
        )
    finally:
        _cleanup_patches(db, pids)
        bump(20)
        _mode(db, env.oid)


def test_nere2711_required_approval_uses_revalidated_done() -> None:
    """Regression: a stale APPROVED row whose approver lost eligibility (excluded
    from the re-verified `done` set) must surface as pending, not approved."""
    from app.domains.collab import policy as qcp

    oid, viewer, subject = u(), u(), u()
    p = Principal(ActorKind.USER, oid, viewer, viewer, True, frozenset())
    req = qcp.RequiredApproval(qcp.ApprovalRole.MANAGER_OF_PERSON, subject, frozenset())
    plan = qcp.ApprovalPlan(
        qcp.ApprovalMode.MANAGER_ROUTED, (req,), False, frozenset({subject}), True
    )
    employee = om.Employee(id=subject, org_id=oid, display_name="Fixture")
    approval = cm.CollabPatchApproval(
        org_id=oid,
        patch_id=u(),
        approver_user_id=u(),
        subject_employee_id=subject,
        approval_role=cm.ApprovalRole.MANAGER_OF_PERSON,
        decision=cm.ApprovalDecision.APPROVED,
        reason="recorded",
        via="web",
    )
    (row,) = q._full_required_approvals(
        plan,
        set(),
        (approval,),
        p,
        qcp.VisibilityMode.OPEN,
        {subject: employee},
        False,
        is_group=False,
    )
    assert (row.decision, row.reason) == ("pending", None)


@pytest.mark.parametrize(
    (
        "before_other",
        "after_other",
        "add_pct",
        "allow_elastic",
        "confirmed",
        "want_before",
        "want_after",
        "want_state",
        "want_eff",
        "want_hard",
    ),
    [
        # Spec #3: 65->85 and 95->100 are elastic (hard cap not exceeded); 95->105 is over_limit.
        pytest.param(
            65, 65, 20, True, True, 65, 85, "elastic", False, False, id="65_to_85"
        ),
        pytest.param(
            95, 95, 5, True, True, 95, 100, "elastic", False, False, id="95_to_100"
        ),
        pytest.param(
            95, 95, 10, True, True, 95, 105, "over_limit", True, True, id="95_to_105"
        ),
        # Spec #4: allow_elastic=False + 65->85 is elastic-quota-exceeded, not hard-capped.
        pytest.param(
            65,
            65,
            20,
            False,
            True,
            65,
            85,
            "elastic",
            True,
            False,
            id="allow_elastic_false_65_to_85",
        ),
        # Spec #5: other_percent=None (unconfirmed) uses known-load lower bound, never fabricated.
        pytest.param(
            None,
            None,
            60,
            True,
            False,
            None,
            None,
            "unconfirmed",
            False,
            False,
            id="unconfirmed_below_cap",
        ),
        pytest.param(
            None,
            None,
            110,
            True,
            False,
            None,
            None,
            "over_limit",
            True,
            True,
            id="unconfirmed_over_hard_cap",
        ),
    ],
)
def test_nere2711_load_impact_threshold_matrix(
    env: _Env,
    db: Session,
    before_other: int | None,
    after_other: int | None,
    add_pct: int,
    allow_elastic: bool,
    confirmed: bool,
    want_before: int | None,
    want_after: int | None,
    want_state: str,
    want_eff: bool,
    want_hard: bool,
) -> None:
    """Spec #3/#4/#5: before/after percent, load_state, and cap-exceedance thresholds."""

    eid = env.eid["emp_b1"]
    pstr, wk_s, src = str(eid), W2, "confirmed" if confirmed else "unconfirmed"
    wa = sc.WeeklyAvailability(
        week_start=wk_s, capacity_percent=100, other_percent=before_other, source=src
    )
    wa_a = sc.WeeklyAvailability(
        week_start=wk_s, capacity_percent=100, other_percent=after_other, source=src
    )
    before = sc.WorldGraph(people=(sc.PersonNode(pstr, weekly_availability=(wa,)),))
    after = sc.WorldGraph(
        people=(
            sc.PersonNode(
                pstr,
                weekly_availability=(wa_a,),
                active_commitments=(
                    sc.CommitmentEdge(
                        "c1",
                        pstr,
                        "w1",
                        add_pct,
                        wk_s,
                        wk_s + timedelta(days=4),
                        "member",
                    ),
                ),
            ),
        )
    )
    p = Principal(
        ActorKind.USER, env.oid, env.uid["owner"], env.eid["owner"], False, frozenset()
    )
    emps = {e.id: e for e in _q(db, om.Employee, org_id=env.oid, id=eid)}
    out = q._project_load_impact(
        p, cap.VisibilityMode.OPEN, emps, True, before, after, {eid}, allow_elastic
    )
    row = next((x for x in out if x.week_start == wk_s), None)
    assert row is not None, out
    assert row.before_percent == want_before
    assert row.after_percent == want_after
    assert row.load_state == want_state
    assert row.exceeds_effective_cap is want_eff
    assert row.exceeds_hard_cap is want_hard


@pytest.mark.parametrize(
    ("availability", "added", "expected"),
    [
        pytest.param((), 20, [], id="no_availability_record_lower_bound"),
        pytest.param(
            (
                sc.WeeklyAvailability(
                    W2, 100, forecast_other_percent=45, source="manager_override"
                ),
            ),
            20,
            [(W2, None, None)],
            id="forecast_not_shown_as_confirmed",
        ),
        pytest.param(
            (
                sc.WeeklyAvailability(W1, 100, other_percent=75, source="confirmed"),
                sc.WeeklyAvailability(W2, 100, other_percent=60, source="confirmed"),
            ),
            5,
            [(W2, 60, 65)],
            id="only_affected_week_w2_reported",
        ),
    ],
)
def test_load_impact_uses_affected_weeks_and_confirmed_values(
    availability: tuple[Any, ...],
    added: int,
    expected: list[tuple[date, int, int]],
) -> None:
    """Regression: only genuinely-affected weeks are reported, and forecast/unconfirmed
    values are never displayed as confirmed before/after percents."""

    oid, eid = u(), u()
    p = Principal(ActorKind.USER, oid, u(), eid, True, frozenset())
    emp = om.Employee(id=eid, org_id=oid, display_name="Fixture")
    edge = sc.CommitmentEdge("c", str(eid), "w", added, W2, W2_E)
    before = sc.WorldGraph(
        people=(sc.PersonNode(str(eid), weekly_availability=availability),)
    )
    after = sc.WorldGraph(
        people=(
            sc.PersonNode(
                str(eid), weekly_availability=availability, active_commitments=(edge,)
            ),
        )
    )
    rows = q._project_load_impact(
        p, cap.VisibilityMode.OPEN, {eid: emp}, False, before, after, {eid}, False
    )
    assert [
        (row.week_start, row.before_percent, row.after_percent) for row in rows
    ] == expected


@pytest.mark.parametrize(
    ("availability", "expected"),
    [
        pytest.param(
            (sc.WeeklyAvailability(W2, capacity_percent=60, regular_cap_percent=70),),
            [(W2, 60)],
            id="s1_unconfirmed_week_keeps_effective_cap",
        ),
        pytest.param(
            (
                sc.WeeklyAvailability(
                    W2, 100, forecast_other_percent=20, source="manager_override"
                ),
            ),
            [(W2, 70)],
            id="forecast_is_not_known_self_report_base",
        ),
        pytest.param((), [], id="s3_no_availability_record_falls_back_client_side"),
    ],
)
def test_unconfirmed_invitation_projects_effective_week_cap(
    availability: tuple[Any, ...], expected: list[tuple[date, int]]
) -> None:
    """NERE-2824 CB-1: an unknown load still reports the cap the write gate applies."""
    oid, eid = u(), u()
    principal = Principal(ActorKind.USER, oid, u(), eid, True, frozenset())
    employee = om.Employee(id=eid, org_id=oid, display_name="Fixture")
    people = (sc.PersonNode(str(eid), weekly_availability=availability),)
    before = sc.WorldGraph(people=people)
    edge = sc.CommitmentEdge("c", str(eid), "w", 40, W2, W2_E)
    after = sc.WorldGraph(people=people, commitments=(edge,))
    rows = q._project_load_impact(
        principal,
        cap.VisibilityMode.OPEN,
        {eid: employee},
        False,
        before,
        after,
        {eid},
        False,
    )
    assert [(r.week_start, r.regular_cap) for r in rows] == expected
    assert all(r.before_percent is None and r.after_percent is None for r in rows)
    assert all(r.self_report_base_percent == 0 for r in rows)
    assert all(r.load_state == "unconfirmed" for r in rows)


@pytest.mark.parametrize(
    ("other", "elastic", "want"), [(65, False, "elastic"), (85, True, "over_limit")]
)
def test_over_capacity_week_survives_equal_load_transfer(
    other: int, elastic: bool, want: str
) -> None:
    """Regression: a same-week equal-amount reassignment (total load unchanged)
    must still surface over_capacity instead of being filtered as unaffected."""
    oid, eid = u(), u()
    p = Principal(ActorKind.USER, oid, u(), eid, True, frozenset())
    employee = om.Employee(id=eid, org_id=oid, display_name="Fixture")
    pid = str(eid)
    wa = sc.WeeklyAvailability(W2, 100, other_percent=other, source="confirmed")
    a = sc.CommitmentEdge("a", pid, "wa", 20, W2, W2_E)
    b = sc.CommitmentEdge("b", pid, "wb", 20, W2, W2_E)
    before = sc.WorldGraph(
        people=(sc.PersonNode(pid, weekly_availability=(wa,)),),
        goals=(sc.GoalNode("g", "Fixture", W2, W2_E),),
        works=tuple(sc.WorkNode(w, "g", w, "", W2, W2_E) for w in ("wa", "wb")),
        commitments=(a,),
    )
    after = sc.apply_patch(
        before, sc.GraphPatch((sc.RemoveCommitment("a"), sc.UpsertCommitment(b)))
    )
    assert any(
        f.code == "over_capacity"
        for f in sc.validate(after, allow_elastic=elastic).hard_findings
    )
    (row,) = q._project_load_impact(
        p,
        cap.VisibilityMode.OPEN,
        {eid: employee},
        False,
        before,
        after,
        {eid},
        elastic,
    )
    assert (row.week_start, row.before_percent, row.after_percent) == (
        W2,
        other + 20,
        other + 20,
    )
    assert (row.load_state, row.exceeds_effective_cap, row.exceeds_hard_cap) == (
        want,
        True,
        elastic,
    )
