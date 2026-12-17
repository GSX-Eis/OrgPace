"""Spec-First adversarial & matrix tests (C1/C4/C5/C6/C7) for collab outputs API."""

from __future__ import annotations

from collections.abc import Generator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, col, select

from app.authz.principal import Principal
from app.core.db import engine
from app.core.security import create_access_token
from app.domains.audit.models import ActorKind
from app.domains.capability import models as capm
from app.domains.capacity import calendar
from app.domains.capacity import models as cap
from app.domains.collab import models as cm
from app.domains.collab import outputs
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
class _EmpRef:
    id: UUID
    display_name: str


class _Env:
    def __init__(self) -> None:
        self.oid, self.foid = u(), u()
        self.url = f"/api/v1/orgs/{self.oid}/collab"
        self.auth: dict[str, dict[str, str]] = {}
        self.emps: dict[str, _EmpRef] = {}
        self.gid, self.w1, self.w2, self.w3, self.w4 = u(), u(), u(), u(), u()
        self.uids: list[UUID] = []


def _mk[T](db: Session, oid: UUID, cls: type[T], **kw: Any) -> T:
    row = cast(Any, cls)(org_id=oid, **kw)
    db.add(row)
    db.flush()
    return cast(T, row)


def _emp(
    db: Session,
    oid: UUID,
    did: UUID,
    nm: str,
    role: om.Role | None = None,
    rdid: UUID | None = None,
) -> tuple[UUID, _EmpRef, dict[str, str]]:
    uid, eid = u(), u()
    ml = f"c-{uid.hex[:8]}@t.local"
    db.add(User(id=uid, username=ml, email=ml, hashed_password="unused"))
    db.flush()
    _mk(db, oid, om.Employee, id=eid, department_id=did, display_name=nm)
    mem = _mk(db, oid, om.OrgMembership, user_id=uid, employee_id=eid)
    if role:
        _mk(db, oid, om.RoleGrant, membership_id=mem.id, role=role, department_id=rdid)
    tok = create_access_token(uid, expires_delta=timedelta(minutes=30))
    return uid, _EmpRef(eid, nm), {"Authorization": f"Bearer {tok}"}


def _cap(
    db: Session,
    oid: UUID,
    sv: UUID,
    cds: dict[str, UUID],
    eid: UUID,
    specs: tuple[tuple[str, str, tuple[str, ...]], ...],
) -> None:
    evs: dict[str, str] = {}
    for _, _, srcs in specs:
        for s in srcs:
            if s not in evs:
                r = f"{eid.hex[:6]}-{s}"
                kw: dict[str, Any] = {
                    "subject_employee_id": eid,
                    "source": s,
                    "source_ref": r,
                    "title": r,
                    "content": {"k": "v"},
                    "content_hash": r,
                    "kind": em.EvidenceKind.SELF_REPORT,
                    "provenance": {},
                    "visibility": em.Visibility.RESTRICTED,
                    "status": em.EvidenceStatus.ACTIVE,
                    "occurred_at": NOW - timedelta(days=2),
                }
                evs[s] = str(_mk(db, oid, em.Evidence, **kw).id)
    cls = [
        {
            "id": str(u()),
            "capability_definition_id": str(cds[ck]),
            "level": lvl,
            "assessment_status": "confirmed",
            "evidence": [{"id": evs[s]} for s in srcs],
        }
        for ck, lvl, srcs in specs
    ]
    pvk: dict[str, Any] = {
        "subject_employee_id": eid,
        "revision": 1,
        "schema_version_id": sv,
        "snapshot": {"claims": cls},
        "published_at": NOW - timedelta(days=1),
        "published_by": {"actor_type": "user"},
    }
    _mk(db, oid, ProfileVersion, **pvk)


@pytest.fixture(scope="module")
def collab_env() -> Generator[_Env]:
    env = _Env()
    with Session(engine) as db:
        ex_uids = set(db.exec(select(User.id)).all())
        for oid, slug, nm in ((env.oid, "co", "Collab"), (env.foid, "cf", "Foreign")):
            db.add(om.Organization(id=oid, slug=f"{slug}-{oid.hex[:6]}", name=nm))
        db.flush()

        da = _mk(db, env.oid, om.Department, name="DeptA")
        da_s = _mk(
            db, env.oid, om.Department, name="DeptA-Sub", parent_department_id=da.id
        )
        db_ = _mk(db, env.oid, om.Department, name="DeptB")
        dc = _mk(db, env.oid, om.Department, name="DeptC")
        df = _mk(db, env.foid, om.Department, name="ForeignDept")

        A, M, CS = om.Role.ORG_ADMIN, om.Role.DEPT_MANAGER, cap.CapacitySetting
        specs: tuple[Any, ...] = (
            ("adm", "admin", env.oid, da.id, "管理员甲", A, None),
            ("mgr", "manager", env.oid, da.id, "部门经理乙", M, da.id),
            ("a", "employee", env.oid, da.id, "本部门员工丙", None, None),
            ("a_sub", None, env.oid, da_s.id, "下级部门丁", None, None),
            ("b1", None, env.oid, db_.id, "跨部王芳", None, None),
            ("b2", None, env.oid, db_.id, "跨部李强", None, None),
            ("c", None, env.oid, dc.id, "独苗赵敏", None, None),
            ("f", "foreign", env.foid, df.id, "外租户陈工", A, None),
        )
        for key, akey, oid, did, nm, role, rdid in specs:
            uid, emp, hdr = _emp(db, oid, did, nm, role, rdid)
            env.uids.append(uid)
            env.emps[key] = emp
            if akey:
                env.auth[akey] = hdr

        u0, uf = env.uids[0], env.uids[-1]
        oid, emps = env.oid, env.emps
        csk: dict[str, Any] = {"visibility_mode": "department_scoped"}
        db.add(CS(org_id=oid, enabled=True, updated_by_user_id=u0, **csk))
        db.add(CS(org_id=env.foid, enabled=True, updated_by_user_id=uf))
        SV, CD = capm.CapabilitySchemaVersion, capm.CapabilityDefinition
        CW = cap.CapacityWeek
        sv = _mk(db, oid, SV, version=1, status=capm.SchemaStatus.ACTIVE)
        ks = ("junior", "mid", "senior")
        rb = {"levels": [{"key": k, "label": k, "description": k} for k in ks]}
        cdk: dict[str, Any] = {"schema_version_id": sv.id, "level_rubric": rb}
        c_keys = ("cap_dual", "cap_pass", "cap_single", "cap_same_src", "cap_lvl")
        all_keys = (*c_keys, "cap_noise", "cap_subdept")
        cds = {
            k: _mk(db, oid, CD, key=k, name=k, position=i, **cdk).id
            for i, k in enumerate(all_keys)
        }
        b1_s = ("cap_dual", "cap_pass", "cap_same_src", "cap_lvl")
        b1_sp = (
            *((k, "senior", ("jira",)) for k in b1_s),
            ("cap_noise", "senior", ("github",)),
        )
        b2_sp = (
            ("cap_dual", "senior", ("github",)),
            ("cap_pass", "senior", ("github",)),
            ("cap_lvl", "junior", ("github",)),
        )
        c_sp = (
            ("cap_single", "senior", ("jira",)),
            ("cap_same_src", "senior", ("jira",)),
        )
        for ek, sp in (
            ("a_sub", (("cap_subdept", "senior", ("jira",)),)),
            ("b1", b1_sp),
            ("b2", b2_sp),
            ("c", c_sp),
        ):
            _cap(db, oid, sv.id, cds, emps[ek].id, sp)
        cwk: dict[str, Any] = {"other_percent": 20, "confirmed_by_user_id": u0}
        for k in ("a", "a_sub", "b1", "b2", "c"):
            for ws in (W1, W2):
                db.add(CW(org_id=oid, employee_id=emps[k].id, week_start=ws, **cwk))

        CG, CWk, CC = cm.CollabGoal, cm.CollabWork, cm.CollabCommitment
        gk: dict[str, Any] = {
            "id": env.gid,
            "title": "跨部门重构目标",
            "target_start": W1,
            "target_end": W2_E,
            "status": cm.GoalStatus.ACTIVE,
            "owner_user_id": env.uids[1],
        }
        _mk(db, oid, CG, **gk)
        for wid, title, ckey, ws, we, pct in (
            (env.w1, "核心接口设计", "cap_single", W1, W1_E, 40),
            (env.w2, "集成验证交付", "cap_dual", W2, W2_E, 50),
            (env.w3, "高可信基线", "cap_pass", W1, W1_E, 40),
            (env.w4, "等级门槛验证", "cap_lvl", W1, W1_E, 40),
        ):
            r_ls = [{"key": ckey, "minimum_level": "mid", "required": True}]
            wk = {"goal_id": env.gid, "required_capabilities": r_ls, "title": title}
            wt = {"window_start": ws, "window_end": we, "allocation_percent": pct}
            _mk(db, oid, CWk, id=wid, **wk, **wt)
        for k, wid, pct, s, e in (
            ("a", env.w1, 30, W1, W1_E),
            ("a_sub", env.w1, 20, W1, W1_E),
            ("b1", env.w1, 40, W1, W1_E),
            ("b1", env.w2, 40, W2, W2_E),
            ("b2", env.w2, 40, W2, W2_E),
            ("a", env.w3, 20, W1, W1_E),
        ):
            ckw = {"goal_id": env.gid, "work_id": wid, "employee_id": emps[k].id}
            _mk(db, oid, CC, allocation_percent=pct, start_date=s, end_date=e, **ckw)
        CR, RK = cm.CollabRelation, cm.RelationKind
        _mk(
            db,
            oid,
            CR,
            goal_id=env.gid,
            relation_kind=RK.WORK_DEPENDENCY,
            source_work_id=env.w1,
            target_work_id=env.w2,
            dependency_kind=cm.DependencyKind.FINISH_TO_START,
        )
        for wid, sk, tk, ck_ in (
            (env.w1, "a", "b1", cm.CollaborationKind.MENTOR_REVIEW),
            (env.w2, "b1", "b2", cm.CollaborationKind.CO_CREATE),
        ):
            _mk(
                db,
                oid,
                CR,
                goal_id=env.gid,
                relation_kind=RK.PERSON_COLLABORATION,
                work_id=wid,
                source_employee_id=emps[sk].id,
                target_employee_id=emps[tk].id,
                collaboration_kind=ck_,
            )
        db.commit()
    try:
        yield env
    finally:
        with Session(engine) as db:
            delete_test_organization(db, env.oid, env.foid)
            cleanup_new_users(db, ex_uids)
            db.commit()


def _set_mode(
    db: Session, oid: UUID, *, enabled: bool = True, vis: str = "department_scoped"
) -> None:
    row = db.exec(
        select(cap.CapacitySetting).where(cap.CapacitySetting.org_id == oid)
    ).one()
    row.enabled, row.visibility_mode = enabled, cap.VisibilityMode(vis)
    db.add(row)
    db.commit()


def _get(
    c: TestClient, env: _Env, role: str, path: str, **params: Any
) -> httpx.Response:
    return c.get(f"{env.url}{path}", headers=env.auth[role], params=params or None)


def _no_leaks(text: str, env: _Env, keys: tuple[str, ...]) -> None:
    for k in keys:
        assert str(env.emps[k].id) not in text and env.emps[k].display_name not in text


def test_c1_department_scoped_outputs_redact_cross_dept(
    collab_env: _Env, client: TestClient
) -> None:
    hidden = ("a_sub", "b1", "b2", "c")
    win = {"window_start": W1.isoformat(), "window_end": W2_E.isoformat()}
    rs = _get(client, collab_env, "employee", "/outputs/schedule", **win)
    assert rs.status_code == 200 and rs.json()["has_redacted_cross_department"]
    assert rs.json()["total_person_weeks"] is None
    _no_leaks(rs.text, collab_env, hidden)
    aid, red = str(collab_env.emps["a"].id), outputs.REDACTED_PERSON_ID
    by_w = {x["work_id"]: x["people"] for x in rs.json()["goals"][0]["works"]}
    w1p, w2p = by_w[str(collab_env.w1)], by_w[str(collab_env.w2)]
    assert any(x["person_id"] == aid and x["segments"] for x in w1p)
    assert any(x["person_id"] == red and x["segments"] == [] for x in w1p)
    assert len(w2p) == 1 and w2p[0]["person_id"] == red and w2p[0]["segments"] == []

    rw = _get(client, collab_env, "employee", "/outputs/workload", **win)
    assert rw.status_code == 200
    _no_leaks(rw.text, collab_env, hidden)
    dw = rw.json()
    assert {r["person_id"] for r in dw["person_summaries"]} == {aid}
    bns = {b["capability_key"]: b for b in dw["capability_bottlenecks"]}
    null_f = (
        "demand_percent_weeks",
        "available_regular_percent_weeks",
        "shortage_percent_weeks",
        "is_bottleneck",
    )
    for k, nom in (("cap_single", 40), ("cap_dual", 50), ("cap_lvl", 40)):
        assert bns[k]["withheld"] and bns[k]["nominal_demand_percent_weeks"] == nom
        assert all(bns[k][f] is None for f in null_f)
    bp = bns["cap_pass"]
    assert not bp["withheld"] and bp["demand_percent_weeks"] == 40
    assert bp["available_regular_percent_weeks"] is not None
    idles = {i["capability_key"]: i for i in dw["idle_capabilities"]}
    assert idles["cap_single"]["withheld"] and idles["cap_same_src"]["withheld"]
    assert not idles["cap_dual"]["withheld"]

    p1 = {"person_ids": [str(collab_env.emps["b1"].id)]}
    probe = _get(client, collab_env, "employee", "/outputs/workload", **p1)
    assert probe.status_code == 200 and probe.json()["person_weeks"] == []
    _no_leaks(probe.text, collab_env, hidden)


def test_c4_manager_sees_descendant_dept_only(
    collab_env: _Env, client: TestClient
) -> None:
    win = {"window_start": W1.isoformat(), "window_end": W2_E.isoformat()}
    rs = _get(client, collab_env, "manager", "/outputs/schedule", **win)
    rw = _get(client, collab_env, "manager", "/outputs/workload", **win)
    assert rs.status_code == 200 and rw.status_code == 200
    _no_leaks(rs.text, collab_env, ("b1", "b2", "c"))
    _no_leaks(rw.text, collab_env, ("b1", "b2", "c"))
    want = {str(collab_env.emps["a"].id), str(collab_env.emps["a_sub"].id)}
    ds = rs.json()
    assert want <= set(ds["person_names"])
    by_w = {x["work_id"]: x["people"] for x in ds["goals"][0]["works"]}
    w1p = by_w[str(collab_env.w1)]
    w1_vis = {x["person_id"]: x["segments"] for x in w1p if x["person_id"] in want}
    assert set(w1_vis) == want and all(w1_vis.values())
    assert want <= set(rw.json()["person_names"])
    assert want <= {r["person_id"] for r in rw.json()["person_summaries"]}


@pytest.mark.parametrize("role", ["admin", "manager", "employee"])
def test_c5_open_mode_shows_same_org_members(
    collab_env: _Env, client: TestClient, db: Session, role: str
) -> None:
    _set_mode(db, collab_env.oid, enabled=True, vis="open")
    try:
        rs = _get(client, collab_env, role, "/outputs/schedule")
        rw = _get(client, collab_env, role, "/outputs/workload", allow_elastic=True)
        assert rs.status_code == 200 and not rs.json()["has_redacted_cross_department"]
        assert rw.status_code == 200 and not rw.json()["has_redacted_cross_department"]
        emps = collab_env.emps
        assert emps["b1"].display_name in rs.text and emps["b2"].display_name in rw.text
        assert rw.json()["person_weeks"][0]["elastic_cap_percent"] == 100
    finally:
        _set_mode(db, collab_env.oid, enabled=True, vis="department_scoped")


@pytest.mark.parametrize("suffix", ["/outputs/schedule", "/outputs/workload"])
def test_c6_c7_cross_tenant_disabled_and_window_guards(
    collab_env: _Env, client: TestClient, db: Session, suffix: str
) -> None:
    hdr = collab_env.auth["foreign"]
    for bad_org in (collab_env.oid, u()):
        r = client.get(f"/api/v1/orgs/{bad_org}/collab{suffix}", headers=hdr)
        assert r.status_code == 404
    bad_w = {"window_start": W2.isoformat(), "window_end": W1.isoformat()}
    assert _get(client, collab_env, "admin", suffix, **bad_w).status_code == 422
    _set_mode(db, collab_env.oid, enabled=False)
    try:
        assert _get(client, collab_env, "admin", suffix).status_code == 404
    finally:
        _set_mode(db, collab_env.oid, enabled=True)


def test_c6_domain_layer_cross_tenant_forbidden(collab_env: _Env, db: Session) -> None:
    uf, ef = collab_env.uids[-1], collab_env.emps["f"].id
    fp = Principal(ActorKind.USER, collab_env.foid, uf, ef, True, frozenset())
    for fn in (
        outputs.get_schedule_output,
        outputs.get_workload_output,
        outputs.get_dependency_output,
    ):
        with pytest.raises(CollabForbidden):
            fn(fp, db, org_id=collab_env.oid, window_start=W2, window_end=W1)
    bad_body = outputs.FeasibilityInput(window_start=W2, window_end=W1)
    with pytest.raises(CollabForbidden):
        outputs.evaluate_feasibility(fp, db, bad_body, org_id=collab_env.oid)


def _pf(c: TestClient, env: _Env, role: str, **b: Any) -> httpx.Response:
    return c.post(f"{env.url}/feasibility", headers=env.auth[role], json=b)


def _fq(
    ck: str, ws: date = W1, we: date = W1_E, el: bool = False, pct: int = 40
) -> dict[str, Any]:
    return {
        "window_start": ws.isoformat(),
        "window_end": we.isoformat(),
        "required_capabilities": [{"key": ck, "minimum_level": "mid"}],
        "allocation_percent": pct,
        "allow_elastic": el,
    }


def test_c2_c3_feasibility_withheld_and_k_anonymity(
    collab_env: _Env, client: TestClient
) -> None:
    e, c, hid = collab_env, client, ("a_sub", "b1", "b2", "c")
    for key in ("cap_single", "cap_same_src", "cap_lvl", "cap_missing"):
        r = _pf(c, e, "employee", **_fq(key))
        d = r.json()
        assert r.status_code == 200 and d["withheld"] and d["conclusion"] is None
        assert not d["schedule_phases"] and d["matched_count"] is None
        assert not d["visible_people"]
        _no_leaks(r.text, e, hid)

    ok = _pf(c, e, "employee", **_fq("cap_dual"))
    od = ok.json()
    assert (
        ok.status_code == 200 and not od["withheld"] and od["conclusion"] == "feasible"
    )
    assert len(od["schedule_phases"]) == 1 and not od["visible_people"]
    assert od["matched_count"] is None and od["has_redacted_cross_department"]
    _no_leaks(ok.text, e, hid)

    inf = _pf(c, e, "employee", **_fq("cap_dual", W2, W2_E)).json()
    el = _pf(c, e, "employee", **_fq("cap_dual", W2, W2_E, el=True)).json()
    fut = _pf(c, e, "employee", **_fq("cap_dual", date(2027, 3, 1), date(2027, 3, 5)))
    assert inf["conclusion"] == "infeasible" and not inf["schedule_phases"]
    assert el["conclusion"] == "feasible" and len(el["schedule_phases"]) == 1
    assert (
        not fut.json()["withheld"] and fut.json()["conclusion"] == "insufficient_data"
    )


def test_c4_dependency_and_feasibility_manager_scope(
    collab_env: _Env, client: TestClient
) -> None:
    e, c = collab_env, client
    fd = _pf(c, e, "manager", **_fq("cap_subdept", pct=30)).json()
    assert not fd["withheld"] and fd["conclusion"] == "feasible"
    assert fd["matched_count"] == 1 and not fd["has_redacted_cross_department"]
    assert [p["employee_id"] for p in fd["visible_people"]] == [str(e.emps["a_sub"].id)]
    rf2 = _pf(c, e, "manager", **_fq("cap_dual")).json()
    assert rf2["has_redacted_cross_department"] and not rf2["visible_people"]
    assert rf2["matched_count"] is None

    rd = _get(c, e, "manager", "/outputs/dependency")
    dd = rd.json()
    assert rd.status_code == 200 and dd["has_redacted_cross_department"]
    _no_leaks(rd.text, e, ("b1", "b2", "c"))
    assert str(e.emps["a"].id) in dd["person_names"]
    assert dd["logic_critical_path"] == [str(e.w1), str(e.w2)]
    assert len(dd["work_dependencies"]) == 1


@pytest.mark.parametrize("role", ["admin", "manager", "employee"])
def test_c5_open_mode_dependency_and_feasibility(
    collab_env: _Env, client: TestClient, db: Session, role: str
) -> None:
    e, c = collab_env, client
    _set_mode(db, e.oid, enabled=True, vis="open")
    try:
        rd = _get(c, e, role, "/outputs/dependency")
        fd = _pf(c, e, role, **_fq("cap_dual")).json()
        assert rd.status_code == 200 and not rd.json()["has_redacted_cross_department"]
        assert e.emps["b1"].display_name in rd.text
        assert not fd["withheld"] and not fd["has_redacted_cross_department"]
        assert fd["matched_count"] == 2 and len(fd["visible_people"]) == 2
    finally:
        _set_mode(db, e.oid, enabled=True, vis="department_scoped")


def test_c6_c7_dependency_and_feasibility_guards(
    collab_env: _Env, client: TestClient, db: Session
) -> None:
    e, c, hdr = collab_env, client, collab_env.auth["foreign"]
    for bo in (e.oid, u()):
        assert (
            c.get(
                f"/api/v1/orgs/{bo}/collab/outputs/dependency", headers=hdr
            ).status_code
            == 404
        )
        assert (
            c.post(
                f"/api/v1/orgs/{bo}/collab/feasibility",
                headers=hdr,
                json=_fq("cap_dual"),
            ).status_code
            == 404
        )
    bw = {"window_start": W2.isoformat(), "window_end": W1.isoformat()}
    assert _get(c, e, "admin", "/outputs/dependency", **bw).status_code == 422
    assert _pf(c, e, "admin", **_fq("cap_dual", W2, W1_E)).status_code == 422
    assert (
        _get(c, e, "admin", "/outputs/dependency", delay_work_id=str(e.w1)).status_code
        == 422
    )
    assert (
        _get(c, e, "admin", "/outputs/dependency", patch_id=str(u())).status_code == 404
    )
    assert (
        _get(
            c, e, "admin", "/outputs/dependency", delay_work_id=str(u()), delay_days=3
        ).status_code
        == 422
    )
    _set_mode(db, e.oid, enabled=False)
    try:
        assert _get(c, e, "admin", "/outputs/dependency").status_code == 404
        assert _pf(c, e, "admin", **_fq("cap_dual")).status_code == 404
    finally:
        _set_mode(db, e.oid, enabled=True)


def _freeze_rows(
    db: Session, oid: UUID, models: tuple[type[Any], ...]
) -> tuple[tuple[str, ...], ...]:
    db.expire_all()
    return tuple(
        tuple(
            r.model_dump_json()
            for r in db.exec(
                select(cls).where(col(cls.org_id) == oid).order_by(col(cls.id))
            ).all()
        )
        for cls in models
    )


@pytest.mark.unit
def test_snapshot_is_value_based() -> None:
    import sqlalchemy as sa
    from sqlmodel import Field, SQLModel, create_engine

    class SnapshotProbe(SQLModel, table=True):
        metadata = sa.MetaData()
        id: int = Field(primary_key=True)
        org_id: UUID
        amount: int

    eng = create_engine("sqlite://")
    SnapshotProbe.__table__.create(eng)
    oid = u()
    with Session(eng) as a:
        a.add(SnapshotProbe(id=1, org_id=oid, amount=40))
        a.commit()
        before = _freeze_rows(a, oid, (SnapshotProbe,))
        with Session(eng) as b:
            row = b.get(SnapshotProbe, 1)
            assert row is not None
            row.amount = 80
            b.commit()
        assert before != _freeze_rows(a, oid, (SnapshotProbe,))


def test_c8_dependency_sandbox_zero_write_and_redaction(
    collab_env: _Env, client: TestClient, db: Session
) -> None:
    e, c = collab_env, client
    tbls = (cm.CollabWork, cm.CollabCommitment, cm.CollabPatch)
    b1_id, red, w2s = str(e.emps["b1"].id), outputs.REDACTED_PERSON_ID, W2.isoformat()
    pk: dict[str, Any] = {
        "goal_id": e.gid,
        "kind": cm.PatchKind.ADJUST,
        "status": cm.PatchStatus.PENDING,
        "hold_expires_at": NOW + timedelta(hours=24),
        "proposed_by_user_id": e.uids[0],
    }
    p_ok = [{"op": "shift_work_window", "work_id": str(e.w1), "delta_days": 7}]
    cur_mon = date.today() - timedelta(days=date.today().weekday())
    oob_week = (cur_mon + timedelta(weeks=calendar.MAX_WORKLOAD_WEEKS + 4)).isoformat()
    p_app = [
        {
            "op": "inject_rt_feedback",
            "kind": "leave",
            "person_id": b1_id,
            "week_start": oob_week,
            "capacity_deduction_percent": 20,
        }
    ]
    p_app_err, p_dec_err = [
        _mk(db, e.oid, cm.CollabPatch, ops=x, **pk).id
        for x in (p_app, [{"op": "bad_op", "person_id": b1_id}])
    ]
    pid: UUID | None = None
    db.commit()
    try:
        hid = ("a_sub", "b1", "b2", "c")

        def _chk(pm: dict[str, str], frozen: Any) -> None:
            re = _get(c, e, "employee", "/outputs/dependency", **pm)
            assert re.status_code == 200
            _no_leaks(re.text, e, hid)
            de = re.json()
            di = de["diff_impact"]
            assert (
                de["has_redacted_cross_department"]
                and di
                and di["max_cascade_delay_days"] >= 7
            )
            assert any(
                x["person_id"] == red
                and x["combined_load_percent"] is None
                and x["overloaded"]
                for x in di["new_resource_conflict_chains"]
            )
            assert [red, w2s] in di["new_overloaded_weeks"]

            ra = _get(c, e, "admin", "/outputs/dependency", **pm)
            da = ra.json()
            assert ra.status_code == 200 and not da["has_redacted_cross_department"]
            assert any(
                x["person_id"] == b1_id
                and x["combined_load_percent"] == 100
                and x["cap_percent"] == 70
                for x in da["diff_impact"]["new_resource_conflict_chains"]
            )
            assert [b1_id, w2s] in da["diff_impact"]["new_overloaded_weeks"]
            assert _freeze_rows(db, e.oid, tbls) == frozen

        _chk(
            {"delay_work_id": str(e.w1), "delay_days": "7"},
            _freeze_rows(db, e.oid, tbls),
        )
        pid = _mk(db, e.oid, cm.CollabPatch, ops=p_ok, **pk).id
        db.commit()
        before = _freeze_rows(db, e.oid, tbls)
        _chk({"patch_id": str(pid)}, before)

        for bad_pid in (p_app_err, p_dec_err):
            err = _get(c, e, "employee", "/outputs/dependency", patch_id=str(bad_pid))
            assert err.status_code == 422 and oob_week not in err.text
            _no_leaks(err.text, e, ("b1",))
            assert _freeze_rows(db, e.oid, tbls) == before

        bs = (cm.PatchStatus.COMMITTED, cm.PatchStatus.FAILED, cm.PatchStatus.WITHDRAWN)
        bp: dict[str, Any] = {"ops": p_ok, "goal_id": e.gid, "hold_expires_at": None}
        bp |= {"kind": cm.PatchKind.ADJUST, "proposed_by_user_id": e.uids[0]}
        np_ids = [_mk(db, e.oid, cm.CollabPatch, status=st, **bp).id for st in bs]
        db.commit()
        try:
            for npid in np_ids:
                r = _get(c, e, "admin", "/outputs/dependency", patch_id=str(npid))
                assert r.status_code == 422
        finally:
            tb = cm.CollabPatch.__table__  # type: ignore[attr-defined]
            db.exec(tb.delete().where(col(cm.CollabPatch.id).in_(np_ids)))
            db.commit()

        ap = Principal(
            ActorKind.USER, e.oid, e.uids[2], e.emps["a"].id, False, frozenset()
        )
        oo = outputs.get_dependency_output(
            ap,
            db,
            sandbox_ops=[
                {
                    "op": "inject_rt_feedback",
                    "kind": "person_offboard",
                    "person_id": b1_id,
                }
            ],
        )
        assert (
            oo.diff_impact
            and (red, str(e.w1)) in oo.diff_impact.inactive_assigned_works
        )
        assert _freeze_rows(db, e.oid, tbls) == before
    finally:
        cleanup_ids = [i for i in (pid, p_app_err, p_dec_err) if i is not None]
        db.exec(
            cm.CollabPatch.__table__.delete().where(
                col(cm.CollabPatch.id).in_(cleanup_ids)
            )  # type: ignore[attr-defined]
        )
        db.commit()


def test_nere2017_and_nere2014_cross_goal_conflict_and_idle_status(
    collab_env: _Env, client: TestClient, db: Session
) -> None:
    e, c, g2, w2, c2 = collab_env, client, u(), u(), u()
    b1 = db.get_one(om.Employee, e.emps["b1"].id)
    OM, CG, CW, CC = (
        om.OrgMembership,
        cm.CollabGoal,
        cm.CollabWork,
        cm.CollabCommitment,
    )
    b1_u = db.exec(
        select(OM.user_id).where(OM.org_id == e.oid, OM.employee_id == b1.id)
    ).one()
    _mk(
        db,
        e.oid,
        CG,
        id=g2,
        title="机密目标",
        target_start=W1,
        target_end=W1_E,
        status=cm.GoalStatus.ACTIVE,
        owner_user_id=b1_u,
        context_department_id=b1.department_id,
    )
    _mk(
        db,
        e.oid,
        CW,
        id=w2,
        goal_id=g2,
        title="机密任务",
        window_start=W1,
        window_end=W2_E,
        allocation_percent=35,
    )
    _mk(
        db,
        e.oid,
        CC,
        id=c2,
        goal_id=g2,
        work_id=w2,
        employee_id=e.emps["a"].id,
        allocation_percent=35,
        start_date=W1,
        end_date=W2_E,
    )
    sv = db.exec(
        select(capm.CapabilitySchemaVersion).where(
            capm.CapabilitySchemaVersion.org_id == e.oid
        )
    ).one()
    cds = {
        d.key: d.id
        for d in db.exec(
            select(capm.CapabilityDefinition).where(
                capm.CapabilityDefinition.org_id == e.oid
            )
        ).all()
    }
    cls = [
        {
            "id": str(u()),
            "capability_definition_id": str(cds[k]),
            "level": "mid",
            "assessment_status": st,
            "evidence": [],
        }
        for k, st in (("cap_pass", "tentative"), ("cap_noise", "unverified"))
    ]
    pv = ProfileVersion(
        org_id=e.oid,
        subject_employee_id=e.emps["a_sub"].id,
        revision=2,
        schema_version_id=sv.id,
        snapshot={"claims": cls},
        published_at=NOW,
        published_by={"actor_type": "user"},
    )
    db.add(pv)
    db.commit()
    try:
        aid, secs = str(e.emps["a"].id), ("机密目标", "机密任务", str(g2), str(w2))
        for role in ("manager", "employee"):
            for pm in ({"goal_ids": [str(e.gid)]}, {}):
                r = _get(c, e, role, "/outputs/dependency", **pm)
                d = r.json()
                assert (
                    r.status_code == 200
                    and d["has_redacted_cross_department"]
                    and all(s not in r.text for s in secs)
                )
                assert any(
                    {rc["work_a"], rc["work_b"]}
                    == {str(e.w1), outputs.REDACTED_WORK_ID}
                    and rc["person_id"] == aid
                    and rc["overloaded"]
                    and rc["combined_load_percent"] == 105
                    for rc in d["resource_conflicts"]
                )
        rg2 = _get(c, e, "employee", "/outputs/dependency", goal_ids=[str(g2)])
        assert rg2.status_code == 200 and rg2.json()["has_redacted_cross_department"]
        assert (
            all(s not in rg2.text for s in secs)
            and str(g2) not in rg2.json()["goal_titles"]
        )
        wid_n = str(u())
        ng = {
            "title": "新目标",
            "target_start": W2.isoformat(),
            "target_end": W2_E.isoformat(),
        }
        w_new = {
            "work_id": wid_n,
            "goal_id": "tg",
            "title": "新任务",
            "deliverable": "D",
            "window_start": W2.isoformat(),
            "window_end": W2_E.isoformat(),
            "required_capabilities": [],
        }
        c_new = {
            "op": "upsert_commitment",
            "commitment": {
                "commitment_id": str(u()),
                "work_id": wid_n,
                "person_id": aid,
                "allocation_percent": 20,
                "start_date": W2.isoformat(),
                "end_date": W2_E.isoformat(),
            },
        }
        ng_ops = [{"op": "add_work", "work": w_new}, c_new]
        rpv = c.post(
            f"/api/v1/orgs/{e.oid}/collab/patches/preview",
            headers=e.auth["manager"],
            json={"new_goal": ng, "allow_elastic": True, "ops": ng_ops},
        )
        assert (
            rpv.status_code == 200
            and rpv.json()["has_redacted_cross_department"]
            and all(s not in rpv.text for s in secs)
            and any(
                outputs.REDACTED_WORK_ID in ch["work_ids"]
                for ch in rpv.json()["diff_impact"]["new_resource_conflict_chains"]
            )
        )
        ng2 = {
            "title": "新目标2",
            "target_start": W2.isoformat(),
            "target_end": W2_E.isoformat(),
        }
        rgrp = c.post(
            f"/api/v1/orgs/{e.oid}/collab/patch-groups/preview",
            headers=e.auth["manager"],
            json={
                "allow_elastic": True,
                "members": [
                    {"new_goal": ng, "kind": "propose", "ops": ng_ops},
                    {"new_goal": ng2, "kind": "propose", "ops": []},
                ],
            },
        )
        assert (
            rgrp.status_code == 200
            and rgrp.json()["has_redacted_cross_department"]
            and all(s not in rgrp.text for s in secs)
            and any(
                outputs.REDACTED_WORK_ID in ch["work_ids"]
                for ch in rgrp.json()["diff_impact"]["new_resource_conflict_chains"]
            )
        )
        emps_m = {
            r.id: r
            for r in db.exec(
                select(om.Employee).where(col(om.Employee.org_id) == e.oid)
            ).all()
        }
        me = emps_m[e.emps["mgr"].id]
        mgr_p = Principal(
            ActorKind.USER,
            e.oid,
            e.uids[1],
            me.id,
            False,
            frozenset({me.department_id} if me.department_id else ()),
        )
        sc_, cp_, rid = outputs.sc, outputs.cp, str(u())
        raw_nest = sc_.ImpactDiff(
            (sc_.WorkImpact(str(e.w1), str(e.gid), 1, 1, W1_E, (str(e.w1), str(w2))),),
            (sc_.GoalImpact(str(g2), W1_E, W1_E, 0),),
            1,
            (),
            (),
            (),
            (),
            (rid,),
            (),
            (),
        )
        di_n, dr_n = outputs._redact_diff(
            raw_nest,
            mgr_p,
            cp_.VisibilityMode.DEPARTMENT_SCOPED,
            emps_m,
            False,
            {},
            db=db,
            extra_rels={rid: (str(e.w1), str(w2))},
        )
        assert (
            dr_n
            and di_n.work_impacts[0].blocked_by_work_ids
            == (str(e.w1), outputs.REDACTED_WORK_ID)
            and not di_n.goal_impacts
            and not di_n.inverted_dependencies
        )
        for role, vis_m in (("admin", "department_scoped"), ("employee", "open")):
            _set_mode(db, e.oid, enabled=True, vis=vis_m)
            d = _get(c, e, role, "/outputs/dependency", goal_ids=[str(e.gid)]).json()
            assert (
                not d["has_redacted_cross_department"]
                and d["work_titles"][str(w2)] == "机密任务"
                and d["goal_titles"][str(g2)] == "机密目标"
            )
            assert any(
                {rc["work_a"], rc["work_b"]} == {str(e.w1), str(w2)}
                and rc["overloaded"]
                for rc in d["resource_conflicts"]
            )
        rw = _get(
            c,
            e,
            "manager",
            "/outputs/workload",
            window_start=W1.isoformat(),
            window_end=W2_E.isoformat(),
        )
        idle = next(
            p
            for p in rw.json()["visible_idle_people"]
            if p["person_id"] == str(e.emps["a_sub"].id)
        )
        assert (
            rw.status_code == 200
            and idle["capability_keys"] == ["cap_pass"]
            and idle["capability_statuses"] == [["cap_pass", "tentative"]]
        )
    finally:
        _set_mode(db, e.oid, enabled=True, vis="department_scoped")
        for tbl, rid in ((CC, c2), (CW, w2), (CG, g2), (ProfileVersion, pv.id)):
            db.exec(tbl.__table__.delete().where(col(tbl.id) == rid))  # type: ignore[attr-defined]
        db.commit()


def test_group_preview_keeps_own_inverted_draft_relation(
    collab_env: _Env, client: TestClient
) -> None:
    e = collab_env
    ng = {
        "title": "Draft A",
        "target_start": W1.isoformat(),
        "target_end": W1_E.isoformat(),
    }
    ops = [
        {
            "op": "add_work",
            "work": {
                "work_id": w,
                "goal_id": "tg",
                "title": w,
                "deliverable": "D",
                "window_start": W1.isoformat(),
                "window_end": W1_E.isoformat(),
                "required_capabilities": [],
            },
        }
        for w in ("a", "b")
    ]
    ops.append(
        {
            "op": "add_relation",
            "relation": {
                "relation_id": "r1",
                "relation_type": "work_dependency",
                "source_id": "a",
                "target_id": "b",
                "kind": "finish_to_start",
            },
        }
    )
    r = client.post(
        f"/api/v1/orgs/{e.oid}/collab/patch-groups/preview",
        headers=e.auth["manager"],
        json={
            "members": [
                {"kind": "propose", "new_goal": ng, "ops": ops},
                {"kind": "propose", "new_goal": dict(ng, title="Draft B"), "ops": []},
            ]
        },
    )
    assert (
        r.status_code == 200
        and not r.json()["has_redacted_cross_department"]
        and r.json()["diff_impact"]["inverted_dependencies"] == ["m0::r1"]
    )


def test_nere2017_single_goal_rcp_and_delay_impact_redaction(
    collab_env: _Env, client: TestClient, db: Session
) -> None:
    e, c = collab_env, client
    g_in, g_ext = u(), u()
    w_in, w_ext, c_in, c_ext = u(), u(), u(), u()
    b1 = db.get_one(om.Employee, e.emps["b1"].id)
    OM, CG, CW, CC = (
        om.OrgMembership,
        cm.CollabGoal,
        cm.CollabWork,
        cm.CollabCommitment,
    )
    b1_u = db.exec(
        select(OM.user_id).where(OM.org_id == e.oid, OM.employee_id == b1.id)
    ).one()
    _mk(
        db,
        e.oid,
        CG,
        id=g_in,
        title="本部门目标",
        target_start=W1,
        target_end=W2_E,
        status=cm.GoalStatus.ACTIVE,
        owner_user_id=e.uids[1],
    )
    _mk(
        db,
        e.oid,
        CG,
        id=g_ext,
        title="机密平行目标",
        target_start=W1,
        target_end=W2_E,
        status=cm.GoalStatus.ACTIVE,
        owner_user_id=b1_u,
        context_department_id=b1.department_id,
    )
    _mk(
        db,
        e.oid,
        CW,
        id=w_in,
        goal_id=g_in,
        title="本部门任务",
        window_start=W1,
        window_end=W1_E,
        allocation_percent=60,
    )
    _mk(
        db,
        e.oid,
        CW,
        id=w_ext,
        goal_id=g_ext,
        title="机密平行任务",
        window_start=W1,
        window_end=W1_E,
        allocation_percent=60,
    )
    _mk(
        db,
        e.oid,
        CC,
        id=c_in,
        goal_id=g_in,
        work_id=w_in,
        employee_id=e.emps["c"].id,
        allocation_percent=60,
        start_date=W1,
        end_date=W1_E,
    )
    _mk(
        db,
        e.oid,
        CC,
        id=c_ext,
        goal_id=g_ext,
        work_id=w_ext,
        employee_id=e.emps["c"].id,
        allocation_percent=60,
        start_date=W1,
        end_date=W1_E,
    )
    db.commit()
    try:
        secs = ("机密平行目标", "机密平行任务", str(g_ext), str(w_ext))
        r_mgr = _get(c, e, "manager", "/outputs/dependency", goal_ids=[str(g_in)])
        d_mgr = r_mgr.json()
        assert r_mgr.status_code == 200 and d_mgr["has_redacted_cross_department"]
        assert all(s not in r_mgr.text for s in secs)
        assert d_mgr["resource_constrained_critical_path_days"] == 10
        assert set(d_mgr["resource_constrained_critical_path"]) == {
            str(w_in),
            outputs.REDACTED_WORK_ID,
        }

        _set_mode(db, e.oid, enabled=True, vis="open")
        d_open = _get(
            c, e, "manager", "/outputs/dependency", goal_ids=[str(g_in)]
        ).json()
        assert not d_open["has_redacted_cross_department"]
        assert d_open["resource_constrained_critical_path_days"] == 10
        assert set(d_open["resource_constrained_critical_path"]) == {
            str(w_in),
            str(w_ext),
        }
        assert d_open["work_titles"][str(w_ext)] == "机密平行任务"

        _set_mode(db, e.oid, enabled=True, vis="department_scoped")
        db.exec(
            CW.__table__.update()  # type: ignore[attr-defined]
            .where(col(CW.id) == w_ext)
            .values(window_start=W2, window_end=W2_E)
        )
        db.exec(
            CC.__table__.update()  # type: ignore[attr-defined]
            .where(col(CC.id) == c_ext)
            .values(start_date=W2, end_date=W2_E)
        )
        db.commit()

        r_del = _get(
            c,
            e,
            "manager",
            "/outputs/dependency",
            goal_ids=[str(g_in)],
            delay_work_id=str(w_in),
            delay_days=7,
        )
        d_del = r_del.json()
        assert r_del.status_code == 200 and d_del["has_redacted_cross_department"]
        assert all(s not in r_del.text for s in secs)
        wi = d_del["diff_impact"]["work_impacts"][0]
        assert wi["work_id"] == str(w_in)
        assert wi["blocked_by_work_ids"] == [outputs.REDACTED_WORK_ID]
        assert wi["after_effective_end"] > W2_E.isoformat()

        d_adm = _get(
            c,
            e,
            "admin",
            "/outputs/dependency",
            goal_ids=[str(g_in)],
            delay_work_id=str(w_in),
            delay_days=7,
        ).json()
        assert not d_adm["has_redacted_cross_department"]
        assert d_adm["work_titles"][str(w_ext)] == "机密平行任务"
        assert d_adm["diff_impact"]["work_impacts"][0]["blocked_by_work_ids"] == [
            str(w_ext)
        ]
    finally:
        _set_mode(db, e.oid, enabled=True, vis="department_scoped")
        for tbl, rid in (
            (CC, c_in),
            (CC, c_ext),
            (CW, w_in),
            (CW, w_ext),
            (CG, g_in),
            (CG, g_ext),
        ):
            db.exec(tbl.__table__.delete().where(col(tbl.id) == rid))  # type: ignore[attr-defined]
        db.commit()


def test_r5_multi_project_dependency_preserves_per_project_critical_paths(
    collab_env: _Env, client: TestClient, db: Session
) -> None:
    e, CG, CWk, CR = collab_env, cm.CollabGoal, cm.CollabWork, cm.CollabRelation
    created: list[tuple[type[Any], UUID]] = []
    chains: dict[UUID, list[str]] = {}
    for ttl, uidx, end_d, d1, d2 in (
        ("P1-Long14", 1, W2_E, 6, 13),
        ("P2-Short8Overdue", 4, W1_E, 3, 7),
    ):
        g = _mk(
            db,
            e.oid,
            CG,
            title=ttl,
            target_start=W1,
            target_end=end_d,
            status=cm.GoalStatus.ACTIVE,
            owner_user_id=e.uids[uidx],
        )
        ws = [
            _mk(
                db,
                e.oid,
                CWk,
                goal_id=g.id,
                title=f"{ttl}-{s}",
                window_start=W1 + timedelta(days=a),
                window_end=W1 + timedelta(days=b),
            )
            for a, b, s in ((0, d1, "W1"), (d1 + 1, d2, "W2"))
        ]
        rel = _mk(
            db,
            e.oid,
            CR,
            goal_id=g.id,
            relation_kind=cm.RelationKind.WORK_DEPENDENCY,
            source_work_id=ws[0].id,
            target_work_id=ws[1].id,
            dependency_kind=cm.DependencyKind.FINISH_TO_START,
        )
        chains[g.id] = [str(ws[0].id), str(ws[1].id)]
        created.extend([(CR, rel.id), (CWk, ws[0].id), (CWk, ws[1].id), (CG, g.id)])
    p1_id, p2_id = list(chains)
    db.commit()
    try:
        gids = [str(p1_id), str(p2_id)]
        d_adm = _get(client, e, "admin", "/outputs/dependency", goal_ids=gids).json()
        assert d_adm["logic_critical_path"] == chains[p1_id]
        assert d_adm["project_critical_paths"][str(p1_id)] == chains[p1_id]
        assert d_adm["project_critical_paths"][str(p2_id)] == chains[p2_id]

        _set_mode(db, e.oid, enabled=True, vis="department_scoped")
        r_mgr = _get(client, e, "manager", "/outputs/dependency", goal_ids=gids)
        d_mgr = r_mgr.json()
        assert r_mgr.status_code == 200 and d_mgr["has_redacted_cross_department"]
        assert d_mgr["project_critical_paths"] == {str(p1_id): chains[p1_id]}
        assert "P2-Short8Overdue" not in r_mgr.text
    finally:
        _set_mode(db, e.oid, enabled=True, vis="department_scoped")
        for tbl, rid in created:
            db.exec(tbl.__table__.delete().where(col(tbl.id) == rid))  # type: ignore[attr-defined]
        db.commit()


def test_schedule_goal_stages_and_conflict_alerts_redaction(
    collab_env: _Env, client: TestClient, db: Session
) -> None:
    e, CG, CWk, CC = collab_env, cm.CollabGoal, cm.CollabWork, cm.CollabCommitment
    created: list[tuple[type[Any], UUID]] = []

    def add(tbl: type[Any], **kw: Any) -> Any:
        row = _mk(db, e.oid, tbl, **kw)
        created.append((tbl, row.id))
        return row

    def add_p(t: str, ow: int, ek: str, wt: str, st: str | None = None) -> Any:
        g = add(
            CG,
            title=t,
            target_start=W1,
            target_end=W2_E,
            status=cm.GoalStatus.ACTIVE,
            owner_user_id=e.uids[ow],
        )
        s = (
            add(
                CWk,
                goal_id=g.id,
                title=st,
                is_stage=True,
                stage_goal="Goal1",
                window_start=W1,
                window_end=W1_E,
            )
            if st
            else None
        )
        w = add(
            CWk,
            goal_id=g.id,
            parent_work_id=s.id if s else None,
            title=wt,
            window_start=W1,
            window_end=W1_E,
            allocation_percent=50,
        )
        add(
            CC,
            goal_id=g.id,
            work_id=w.id,
            employee_id=e.emps[ek].id,
            allocation_percent=50,
            start_date=W1,
            end_date=W1_E,
        )
        return g

    g1 = add_p("Visible-P1", 1, "a", "W1", "Stage1")
    add_p("Secret-OtherDept-P2", 4, "a", "Secret-Work-2")
    g3 = add_p("Secret-Hidden-P3", 4, "b1", "Secret-Hidden-W3")
    db.commit()
    try:
        _set_mode(db, e.oid, enabled=True, vis="department_scoped")
        res = _get(
            client,
            e,
            "manager",
            "/outputs/schedule",
            window_start=W1.isoformat(),
            window_end=W2_E.isoformat(),
        )
        assert res.status_code == 200
        body = res.json()
        assert (
            str(g1.id) in body["goal_stages"] and str(g3.id) not in body["goal_stages"]
        )
        assert body["goal_stages"][str(g1.id)][0]["title"] == "Stage1"
        alerts = [
            a for a in body["conflict_alerts"] if a["person_id"] == str(e.emps["a"].id)
        ]
        assert (
            len(alerts) == 1
            and alerts[0]["total_load_percent"] >= 100
            and alerts[0]["target_goal_id"] == str(g1.id)
        )
        for secret in ("Secret-OtherDept-P2", "Secret-Work-2"):
            assert secret not in str(alerts)
        for out in (body["goal_stages"], body["conflict_alerts"]):
            assert "Secret-Hidden" not in str(out)
        plan_goals = _get(client, e, "manager", "/goals", plan_scope="true")
        assert plan_goals.status_code == 200 and "Secret-Hidden" not in plan_goals.text
        res_other_p = _get(
            client,
            e,
            "manager",
            "/outputs/schedule",
            window_start=W1.isoformat(),
            window_end=W2_E.isoformat(),
            person_ids=str(e.emps["a_sub"].id),
        )
        assert (
            res_other_p.status_code == 200
            and res_other_p.json()["conflict_alerts"] == []
        )
        gd = add(
            CG,
            title="Draft-MultiStage",
            target_start=W1,
            target_end=W2_E,
            status=cm.GoalStatus.DRAFT,
            owner_user_id=e.uids[1],
        )
        add(
            CWk,
            goal_id=gd.id,
            title="DraftStage1",
            is_stage=True,
            window_start=W1,
            window_end=W1_E,
        )
        add(
            CWk,
            goal_id=gd.id,
            title="DraftStage2",
            is_stage=True,
            window_start=W2,
            window_end=W2_E,
        )
        db.commit()
        res_d = _get(
            client,
            e,
            "manager",
            "/outputs/schedule",
            window_start=W1.isoformat(),
            window_end=W2_E.isoformat(),
        )
        assert res_d.status_code == 200
        assert [s["title"] for s in res_d.json()["goal_stages"][str(gd.id)]] == [
            "DraftStage1",
            "DraftStage2",
        ]
        res_wl = _get(
            client,
            e,
            "manager",
            "/outputs/workload",
            window_start=W1.isoformat(),
            window_end=W2_E.isoformat(),
        )
        assert res_wl.status_code == 200
        wl_json = res_wl.json()
        assert "redacted_department_summaries" in wl_json
        assert all(
            s["manager_approval_required"] is True
            for s in wl_json["redacted_department_summaries"]
        )
        if wl_json["person_weeks"]:
            assert wl_json["person_weeks"][0]["load_state"] in {
                "unconfirmed",
                "regular",
                "elastic",
                "over_limit",
            }
    finally:
        _set_mode(db, e.oid, enabled=True, vis="department_scoped")
        for tbl, rid in reversed(created):
            db.exec(tbl.__table__.delete().where(col(tbl.id) == rid))  # type: ignore[attr-defined]
        db.commit()
