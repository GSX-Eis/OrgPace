"""API & VisibilityPolicy tests (C1, C3, C5, GoalSummary) for planning & dispatch."""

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

from app.core.db import engine
from app.core.security import create_access_token
from app.domains.audit.models import ActorKind, AuditEvent
from app.domains.capacity import models as cap
from app.domains.collab import models as cm
from app.domains.collab import patch_apply, planning, policy
from app.domains.org import models as om
from app.domains.scheduling_core import patch as sp
from app.models import User
from tests.utils.org import cleanup_new_users, delete_test_organization

_WK1 = date.today() + timedelta(days=7 - date.today().weekday())
D1, D2 = _WK1, _WK1 + timedelta(days=11)


@dataclass(frozen=True, slots=True)
class _Ref:
    uid: UUID
    eid: UUID
    name: str
    hdr: dict[str, str]


class _Env:
    def __init__(self) -> None:
        self.oid, self.foid = uuid4(), uuid4()
        self.da, self.db_ = uuid4(), uuid4()
        self.url = f"/api/v1/orgs/{self.oid}/collab"
        self.refs: dict[str, _Ref] = {}
        self.pa, self.pb, self.fpg, self.fproj = uuid4(), uuid4(), uuid4(), uuid4()


def _u(
    db: Session,
    oid: UUID,
    did: UUID,
    nm: str,
    r: om.Role | None = None,
    rd: UUID | None = None,
) -> _Ref:
    uid, eid, ml = uuid4(), uuid4(), f"p-{uuid4().hex[:8]}@t.local"
    db.add(User(id=uid, username=ml, email=ml, hashed_password="x"))
    db.flush()
    db.add(om.Employee(org_id=oid, id=eid, department_id=did, display_name=nm))
    mem = om.OrgMembership(org_id=oid, user_id=uid, employee_id=eid)
    db.add(mem)
    db.flush()
    if r:
        db.add(om.RoleGrant(org_id=oid, membership_id=mem.id, role=r, department_id=rd))
    tok = create_access_token(uid, expires_delta=timedelta(minutes=30))
    return _Ref(uid, eid, nm, {"Authorization": f"Bearer {tok}"})


@pytest.fixture(scope="module")
def env() -> Generator[_Env]:
    e = _Env()
    with Session(engine) as db:
        ex_u = set(db.exec(select(User.id)).all())
        for oid, sl, nm in ((e.oid, "pl", "PlanOrg"), (e.foid, "pf", "Foreign")):
            db.add(om.Organization(id=oid, slug=f"{sl}-{oid.hex[:6]}", name=nm))
        db.flush()
        D, CS = om.Department, cap.CapacitySetting
        df = D(org_id=e.foid, name="FD")
        db.add_all(
            [
                D(org_id=e.oid, id=e.da, name="A"),
                D(org_id=e.oid, id=e.db_, name="B"),
                df,
            ]
        )
        db.flush()
        A, M = om.Role.ORG_ADMIN, om.Role.DEPT_MANAGER
        for k, oid, did, nm, r, rd in (
            ("admin", e.oid, e.da, "管理员甲", A, None),
            ("mgr", e.oid, e.da, "经理乙", M, e.da),
            ("ea", e.oid, e.da, "同部员工丙", None, None),
            ("eb", e.oid, e.db_, "跨部员工丁", None, None),
            ("for", e.foid, df.id, "外租户戊", A, None),
        ):
            e.refs[k] = _u(db, oid, did, nm, r, rd)
        for oid, rk in ((e.oid, "admin"), (e.foid, "for")):
            db.add(CS(org_id=oid, enabled=True, updated_by_user_id=e.refs[rk].uid))
        for rk in ("mgr", "ea", "eb"):
            for i in range(9):
                db.add(
                    cap.CapacityWeek(
                        org_id=e.oid,
                        employee_id=e.refs[rk].eid,
                        week_start=_WK1 + timedelta(days=7 * i),
                        other_percent=0,
                        confirmed_by_user_id=e.refs["admin"].uid,
                    )
                )
        db.flush()
        CG, PG = cm.CollabGoal, cm.CollabPlanGoal
        db.add(
            PG(
                id=e.fpg,
                org_id=e.foid,
                kind=cm.PlanGoalKind.OBJECTIVE,
                quarter="2026 Q4",
                title="外目标",
                owner_user_id=e.refs["for"].uid,
            )
        )
        g_cols = "id org_id title target_start target_end status owner_user_id".split()
        gs = cm.GoalStatus.ACTIVE
        for vals in (
            (e.fproj, e.foid, "外项目", D1, D2, gs, e.refs["for"].uid),
            (e.pa, e.oid, "调度引擎", D1, D2, gs, e.refs["mgr"].uid),
            (e.pb, e.oid, "跨部项目", D1, D2, gs, e.refs["eb"].uid),
        ):
            db.add(CG(**dict(zip(g_cols, vals, strict=True))))
        db.flush()
        ts, ea, eb = datetime.now(UTC).isoformat(), e.refs["ea"], e.refs["eb"]
        p1 = {"employee_id": str(ea.eid), "display_name": ea.name, "role": "负责人"}
        p2 = {"employee_id": str(eb.eid), "display_name": eb.name, "role": "被调动"}
        b1 = {"employee_id": str(eb.eid), "employee_name": eb.name}
        dk = (
            "action trigger actor affected_projects affected_people before after mode"
        ).split()
        r1 = (
            "借调",
            "失衡",
            eb.name,
            [str(e.pa)],
            [p1, p2],
            b1,
            f"{eb.name} ({eb.eid})",
            "suggest",
        )
        r2 = (
            "唤醒",
            "解除",
            "agent-auto",
            [str(e.pb)],
            [p1],
            "open",
            "in_progress",
            "auto",
        )
        rows = (
            (ActorKind.USER, str(eb.uid), "collab.dispatch_adopted", e.pa, r1),
            (ActorKind.AGENT, "agent-auto", "collab.dispatch_auto_executed", e.pb, r2),
        )
        for at, aid, act, pid, row in rows:
            det = dict(zip(dk, row, strict=True)) | {"timestamp": ts}
            ak: dict[str, Any] = {"org_id": e.oid, "actor_type": at, "actor_id": aid}
            ak |= {"action": act, "target_type": "collab_dispatch_suggestion"}
            db.add(AuditEvent(**ak, target_id=str(pid), details=det))
        db.commit()
    try:
        yield e
    finally:
        with Session(engine) as db:
            delete_test_organization(db, e.oid, e.foid)
            cleanup_new_users(db, ex_u)
            db.commit()


def _vis(db: Session, oid: UUID, vis: str) -> None:
    row = db.exec(
        select(cap.CapacitySetting).where(cap.CapacitySetting.org_id == oid)
    ).one()
    row.visibility_mode = cap.VisibilityMode(vis)
    db.add(row)
    db.commit()


def _req(c: TestClient, env: _Env, r: str, m: str, p: str, **kw: Any) -> httpx.Response:
    return c.request(m, f"{env.url}{p}", headers=env.refs[r].hdr, **kw)


def test_c1_c5_plan_tree_derive_docs_and_goal_summary(
    env: _Env, client: TestClient, db: Session
) -> None:
    _vis(db, env.oid, "department_scoped")
    d1, d2 = D1.isoformat(), D2.isoformat()

    def pg(pl: dict[str, Any], r: str = "mgr") -> dict[str, Any]:
        return _req(client, env, r, "POST", "/plan-goals", json=pl).json()

    def gt(p: str = "/plan-goals", **prm: Any) -> Any:
        return _req(client, env, "mgr", "GET", p, params=prm or None).json()

    def drv(gid: str, ttl: str, r: str = "mgr", **kw: Any) -> httpx.Response:
        pl = {"title": ttl, "target_start": d1, "target_end": d2, **kw}
        return _req(
            client, env, r, "POST", f"/plan-goals/{gid}/derive-project", json=pl
        )

    ns = pg({"kind": "north_star", "title": "指挥台"})
    ok, q4 = "objective", "2026 Q4"
    obj = pg({"kind": ok, "parent_id": ns["id"], "quarter": q4, "title": "IA重构"})
    q3 = pg({"kind": ok, "quarter": "2026 Q3", "title": "旧目标"})

    t0 = gt()
    assert set(t0["available_quarters"]) >= {q4, "2026 Q3"}
    assert t0["items"][0]["children"][0]["progress_percent"] == 0

    kr1 = pg({"kind": "key_result", "parent_id": obj["id"], "title": "深链可分享"})
    kr2 = pg({"kind": "key_result", "parent_id": obj["id"], "title": "三栏可用"})
    assert gt(quarter=q4, q="深链")["items"][0]["children"][0]["progress_percent"] == 0

    pr = _req(
        client, env, "mgr", "PATCH", f"/plan-goals/{kr1['id']}", json={"achieved": True}
    )
    assert pr.json()["progress_percent"] == 100
    assert gt(quarter=q4)["items"][0]["children"][0]["progress_percent"] == 50

    oid = obj["id"]
    pg_u, drv_u, doc_u = (
        "/plan-goals",
        f"/plan-goals/{oid}/derive-project",
        f"/plan-goals/{oid}/docs",
    )
    for path, pl, code in (
        (pg_u, {"kind": "key_result", "parent_id": str(env.fpg), "title": "X"}, 404),
        (pg_u, {"kind": "north_star", "parent_id": ns["id"], "title": "B"}, 422),
        (drv_u, {"title": "Bad", "target_start": d2, "target_end": d1}, 422),
        (
            f"/plan-goals/{env.fpg}/derive-project",
            {"title": "X", "target_start": d1, "target_end": d2},
            404,
        ),
        (
            doc_u,
            {
                "title": "XD",
                "doc_kind": "decision",
                "source_project_id": str(env.fproj),
            },
            404,
        ),
    ):
        assert _req(client, env, "mgr", "POST", path, json=pl).status_code == code

    dr = drv(
        oid, "前端重构", r="eb", initial_work_title="骨架", auto_execute_enabled=True
    )
    assert dr.status_code == 201
    dj = dr.json()
    p = dj["project"]
    pid = p["id"]
    assert (p["plan_goal_id"], p["plan_goal_title"], p["auto_execute_enabled"]) == (
        oid,
        "IA重构",
        True,
    )
    assert dj["initial_work"]["title"] == "骨架"

    matched = next(g for g in gt("/goals") if g["id"] == pid)
    assert matched["plan_goal_id"] == oid and matched["owner_name"] is None

    dc = {
        "title": "决策",
        "doc_kind": "decision",
        "content": "日",
        "source_project_id": pid,
    }
    doc = _req(client, env, "eb", "POST", doc_u, json=dc)
    assert doc.status_code == 201 and doc.json()["source_project_title"] == "前端重构"

    wd = db.exec(select(cm.CollabWork).where(cm.CollabWork.goal_id == UUID(pid))).one()
    cc_k = "org_id goal_id work_id employee_id allocation_percent start_date end_date".split()
    for rk, pct in (("ea", 40), ("eb", 90)):
        vals = (env.oid, UUID(pid), wd.id, env.refs[rk].eid, pct, D1, D2)
        db.add(cm.CollabCommitment(**dict(zip(cc_k, vals, strict=True))))
    db.commit()

    det = gt(f"/plan-goals/{oid}")
    assert (len(det["key_results"]), det["linked_project_count"], det["doc_count"]) == (
        2,
        1,
        1,
    )
    assert det["has_redacted_cross_department"] is True
    assert (
        det["projects"][0]["owner_name"] is None
        and det["docs"][0]["author_name"] is None
    )
    ws = det["projects"][0]["workload_summary"]
    assert (
        ws["has_redacted_cross_department"],
        ws["visible_member_count"],
        ws["status"],
    ) == (True, 1, "free")
    assert kr2["id"] in {k["id"] for k in det["key_results"]}

    _vis(db, env.oid, "open")
    ws_o = gt(f"/plan-goals/{oid}")["projects"][0]["workload_summary"]
    assert ws_o["visible_member_count"] == 2 and ws_o["status"] == "full"
    _vis(db, env.oid, "department_scoped")

    q3d = drv(q3["id"], "Q3", initial_work_title="W1").json()
    w3 = db.exec(
        select(cm.CollabWork).where(cm.CollabWork.goal_id == UUID(q3d["project"]["id"]))
    ).one()
    w3.status = cm.WorkStatus.DONE
    db.add(w3)
    db.commit()
    assert gt(f"/plan-goals/{q3['id']}")["progress_percent"] == 100

    acts = ["collab.plan_project_derived", "collab.plan_doc_archived"]
    auds = db.exec(
        select(AuditEvent).where(
            AuditEvent.org_id == env.oid, col(AuditEvent.action).in_(acts)
        )
    ).all()
    assert {(a.action, a.target_type) for a in auds} == {
        ("collab.plan_project_derived", "collab_plan_goal"),
        ("collab.plan_doc_archived", "collab_plan_doc"),
    }


def test_c3_dispatch_audits_visibility_redaction(
    env: _Env, client: TestClient, db: Session
) -> None:
    _vis(db, env.oid, "department_scoped")
    res = _req(client, env, "mgr", "GET", "/dispatch-audits")
    assert res.status_code == 200
    body, eb = res.json(), env.refs["eb"]
    assert (
        body["count"] == 2 and str(eb.eid) not in res.text and eb.name not in res.text
    )

    sug = next(x for x in body["items"] if x["mode"] == "suggest")
    ks = set(
        "id action trigger actor affected_projects affected_people before after timestamp mode".split()
    )
    assert set(sug) >= ks and sug["has_redacted_cross_department"] is True
    assert [p["employee_id"] for p in sug["affected_people"]] == [
        str(env.refs["ea"].eid)
    ]
    assert sug["before"]["employee_id"] == "redacted"

    aq = _req(
        client,
        env,
        "mgr",
        "GET",
        "/dispatch-audits",
        params={"project_id": str(env.pb), "limit": 1},
    ).json()
    assert (
        aq["count"] == 1
        and aq["items"][0]["mode"] == "auto"
        and aq["items"][0]["actor"] == "agent-auto"
    )

    _vis(db, env.oid, "open")
    osug = next(
        x
        for x in _req(client, env, "mgr", "GET", "/dispatch-audits").json()["items"]
        if x["mode"] == "suggest"
    )
    assert osug["has_redacted_cross_department"] is False
    assert {p["employee_id"] for p in osug["affected_people"]} == {
        str(env.refs["ea"].eid),
        str(eb.eid),
    }


def test_b1_audit_redaction_allowlist_and_unknown_identity(env: _Env) -> None:
    from app.authz.principal import Principal

    ea, eb = env.refs["ea"], env.refs["eb"]
    p = Principal(ActorKind.USER, env.oid, ea.uid, ea.eid, False, frozenset({env.da}))
    emps = {
        ea.eid: om.Employee(
            id=ea.eid, org_id=env.oid, department_id=env.da, display_name=ea.name
        ),
        eb.eid: om.Employee(
            id=eb.eid, org_id=env.oid, department_id=env.db_, display_name=eb.name
        ),
    }
    u_map: dict[UUID, om.Employee | None] = {ea.uid: emps[ea.eid], eb.uid: emps[eb.eid]}
    ghost_id = "a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d"
    ghost_nm, uname = "离职未入库历史人员", "alice.smith"
    wid_ok, pg_ok = uuid4(), uuid4()
    base_det: dict[str, Any] = {
        "actor": "未知操作者",
        "suggestion_kind": "wake_downstream",
        "action": f"调度 {ghost_nm} ({ghost_id})",
        "trigger": f"触发 {ghost_nm}",
        "affected_projects": [
            {"title": f"隐秘项目 {ghost_nm}"},
            {"project_id": str(env.pa)},
        ],
        "affected_people": [
            {"employee_id": str(ea.eid), "role": f"临时负责 {ghost_nm}"},
            {"employee_id": str(ea.eid), "role": "project_owner"},
        ],
        "before": {
            "employee_id": str(ea.eid),
            "display_name": "非规范别名",
            "status": "pending",
            "suggestion_kind": "wake_downstream",
            "window_start": "2027-01-04",
            "project_id": str(env.pa),
            "work_id": str(wid_ok),
            "plan_goal_id": str(pg_ok),
            "allocation_percent": 40,
            "auto_execute_enabled": False,
            "count": 0,
            "note": f"备注 {ghost_nm} {ghost_id}",
            "unlisted_secret": "leak",
        },
        "after": f"转派完成 {ghost_nm} ({ghost_id})",
        "mode": "suggest",
    }
    ev = AuditEvent(
        org_id=env.oid,
        actor_type=ActorKind.USER,
        actor_id=str(uuid4()),
        action="collab.dispatch_adopted",
        target_type="collab_dispatch_suggestion",
        details=base_det,
    )
    out = planning._audit_item(
        ev,
        p,
        policy.VisibilityMode.DEPARTMENT_SCOPED,
        emps,
        u_map,
        False,
        {env.pa: "调度引擎"},
        {},
        "Hidden",
        valid_work_ids=frozenset({wid_ok}),
        valid_plan_goal_ids=frozenset({pg_ok}),
    )
    assert out.has_redacted_cross_department is True and out.actor == "Hidden"
    assert out.action == "collab.dispatch_adopted" and out.trigger == "wake_downstream"
    assert [(x.display_name, x.role) for x in out.affected_people] == [
        (ea.name, None),
        (ea.name, "project_owner"),
    ]
    assert out.affected_projects == (
        planning.DispatchAuditProjectOut(project_id=env.pa, title="调度引擎"),
    )
    assert out.before == {
        "employee_id": str(ea.eid),
        "display_name": ea.name,
        "status": "pending",
        "suggestion_kind": "wake_downstream",
        "window_start": "2027-01-04",
        "project_id": str(env.pa),
        "work_id": str(wid_ok),
        "plan_goal_id": str(pg_ok),
        "allocation_percent": 40,
        "auto_execute_enabled": False,
        "count": 0,
    }
    assert out.before["auto_execute_enabled"] is False and out.before["count"] == 0
    assert out.after == "Hidden"
    for bad in (ghost_id, uname):
        ev_m = AuditEvent(
            org_id=env.oid,
            actor_type=ActorKind.AGENT,
            actor_id="agent-auto",
            action="collab.dispatch_auto_executed",
            target_type="collab_dispatch_suggestion",
            details={
                "before": {
                    "status": bad,
                    "work_id": bad,
                    "project_id": bad,
                    "plan_goal_id": bad,
                    "allocation_percent": bad,
                },
                "after": bad,
                "mode": "auto",
            },
        )
        m_out = planning._audit_item(
            ev_m,
            p,
            policy.VisibilityMode.DEPARTMENT_SCOPED,
            emps,
            u_map,
            False,
            {env.pa: "调度引擎"},
            {},
            "Hidden",
            valid_work_ids=frozenset({wid_ok}),
            valid_plan_goal_ids=frozenset({pg_ok}),
        )
        assert (
            m_out.has_redacted_cross_department is True
            and m_out.before == {}
            and m_out.after == "Hidden"
            and bad not in m_out.model_dump_json()
        )
    serialized = out.model_dump_json()
    for secret in (
        str(eb.eid),
        eb.name,
        ghost_id,
        ghost_nm,
        "未知操作者",
        "隐秘项目",
        "备注",
        "临时负责",
        "非规范别名",
        "leak",
    ):
        assert secret not in serialized


def test_b2_plan_kr_parent_and_quarter_invariants(
    env: _Env, client: TestClient
) -> None:
    def create(**body: Any) -> httpx.Response:
        return _req(client, env, "mgr", "POST", "/plan-goals", json=body)

    assert (
        create(kind="north_star", title="BadNS", quarter="2027 Q1").status_code == 422
    )
    ns_res = create(kind="north_star", title="Hierarchy")
    assert ns_res.status_code == 201 and ns_res.json()["quarter"] is None
    ns = ns_res.json()
    assert (
        _req(
            client,
            env,
            "mgr",
            "PATCH",
            f"/plan-goals/{ns['id']}",
            json={"quarter": "2027 Q2"},
        ).status_code
        == 422
    )
    assert create(kind="key_result", title="RootKR").status_code == 422
    assert (
        create(kind="key_result", title="DirectKR", parent_id=ns["id"]).status_code
        == 422
    )

    o1 = create(
        kind="objective", parent_id=ns["id"], title="Q1", quarter="2027 Q1"
    ).json()
    o2 = create(
        kind="objective", parent_id=ns["id"], title="Q2", quarter="2027 Q2"
    ).json()
    assert (
        create(
            kind="key_result", title="BadQ", parent_id=o1["id"], quarter="2027 Q2"
        ).status_code
        == 422
    )

    kr1 = create(
        kind="key_result", title="GoodQ1", parent_id=o1["id"], achieved=True
    ).json()
    kr2 = create(
        kind="key_result", title="GoodQ2", parent_id=o2["id"], achieved=False
    ).json()
    assert kr1["quarter"] == "2027 Q1" and kr2["quarter"] == "2027 Q2"
    assert (
        _req(
            client,
            env,
            "mgr",
            "PATCH",
            f"/plan-goals/{kr1['id']}",
            json={"quarter": "2027 Q2"},
        ).status_code
        == 422
    )

    def _q_items(qstr: str) -> list[dict[str, Any]]:
        return _req(
            client, env, "mgr", "GET", "/plan-goals", params={"quarter": qstr}
        ).json()["items"]

    ns_q1 = next(x for x in _q_items("2027 Q1") if x["id"] == ns["id"])
    assert [c["id"] for c in ns_q1["children"]] == [o1["id"]]
    assert ns_q1["progress_percent"] == 100
    ns_q2 = next(x for x in _q_items("2027 Q2") if x["id"] == ns["id"])
    assert [c["id"] for c in ns_q2["children"]] == [o2["id"]]
    assert ns_q2["progress_percent"] == 0

    assert (
        _req(
            client,
            env,
            "mgr",
            "PATCH",
            f"/plan-goals/{o1['id']}",
            json={"quarter": "2027 Q3"},
        ).status_code
        == 200
    )
    det = _req(client, env, "mgr", "GET", f"/plan-goals/{o1['id']}").json()
    assert det["quarter"] == "2027 Q3" and det["key_results"][0]["quarter"] == "2027 Q3"
    assert not any(x["id"] == ns["id"] for x in _q_items("2027 Q1"))
    ns_q3 = next(x for x in _q_items("2027 Q3") if x["id"] == ns["id"])
    assert ns_q3["children"][0]["id"] == o1["id"]
    assert ns_q3["children"][0]["children"][0]["id"] == kr1["id"]


@pytest.mark.parametrize(
    ("offset_b", "exp_fc", "exp_frc", "exp_st"), [(7, 0, 1, "free"), (0, 1, 0, "full")]
)
def test_b3_workload_disjoint_vs_overlapping_weeks(
    offset_b: int, exp_fc: int, exp_frc: int, exp_st: str
) -> None:
    from app.authz.principal import Principal

    oid, uid, eid, gid = (uuid4() for _ in range(4))
    p = Principal(ActorKind.USER, oid, uid, eid, True, frozenset())
    emp = om.Employee(id=eid, org_id=oid, display_name="Member")
    works, cmts = [], []
    for off in (0, offset_b):
        s = _WK1 + timedelta(days=off)
        e = s + timedelta(days=4)
        w = cm.CollabWork(
            org_id=oid, goal_id=gid, title="Work", window_start=s, window_end=e
        )
        works.append(w)
        cmts.append(
            cm.CollabCommitment(
                org_id=oid,
                goal_id=gid,
                work_id=w.id,
                employee_id=eid,
                start_date=s,
                end_date=e,
                allocation_percent=40,
            )
        )
    out = planning._proj_workload(
        p, policy.VisibilityMode.OPEN, {eid: emp}, False, works, cmts, as_of=_WK1
    )
    assert (out.full_count, out.free_count, out.status) == (exp_fc, exp_frc, exp_st)


@pytest.mark.parametrize("value", [False, 0, [], {}, ""])
def test_b4_audit_snapshots_keep_falsey_json(value: Any) -> None:
    from app.authz.principal import Principal

    oid, uid = uuid4(), uuid4()
    p = Principal(ActorKind.USER, oid, uid, None, True, frozenset())
    ev = AuditEvent(
        org_id=oid,
        actor_type=ActorKind.AGENT,
        actor_id="agent-auto",
        action="collab.dispatch_auto_executed",
        target_type="collab_dispatch_suggestion",
        details={"before": value, "after": value, "mode": "auto"},
    )
    out = planning._audit_item(
        ev, p, policy.VisibilityMode.OPEN, {}, {}, False, {}, {}, "Hidden"
    )
    assert type(out.before) is type(value) and out.before == value
    assert type(out.after) is type(value) and out.after == value


def test_b5_dispatch_suggestion_survives_remove_work_patch(
    env: _Env, db: Session
) -> None:
    uid = env.refs["mgr"].uid
    goal = cm.CollabGoal(
        org_id=env.oid,
        title="PatchDel",
        target_start=D1,
        target_end=D2,
        status=cm.GoalStatus.ACTIVE,
        owner_user_id=uid,
    )
    db.add(goal)
    db.flush()
    w1 = cm.CollabWork(
        org_id=env.oid, goal_id=goal.id, title="Keep", window_start=D1, window_end=D2
    )
    w2 = cm.CollabWork(
        org_id=env.oid, goal_id=goal.id, title="Drop", window_start=D1, window_end=D2
    )
    db.add_all([w1, w2])
    db.flush()
    sug = cm.CollabDispatchSuggestion(
        org_id=env.oid,
        project_id=goal.id,
        work_id=w2.id,
        suggestion_kind=cm.DispatchSuggestionKind.WAKE_DOWNSTREAM,
        fingerprint=f"fp-{uuid4().hex[:8]}",
        action_summary="Keep audit",
        before_snapshot={"status": "open"},
        after_snapshot={"status": "done"},
    )
    patch_row = cm.CollabPatch(
        org_id=env.oid,
        goal_id=goal.id,
        kind=cm.PatchKind.ADJUST,
        status=cm.PatchStatus.COMMITTED,
        proposed_by_user_id=uid,
    )
    db.add_all([sug, patch_row])
    db.commit()

    gp = sp.GraphPatch(ops=(sp.RemoveWork(work_id=str(w2.id)),))
    patch_apply.apply_patch_to_db(db, env.oid, goal, patch_row, gp, datetime.now(UTC))
    db.commit()
    db.expire_all()
    kept = db.get_one(cm.CollabDispatchSuggestion, sug.id)
    assert (
        kept.work_id is None
        and kept.project_id == goal.id
        and kept.before_snapshot == {"status": "open"}
    )


def test_r3_r4_owner_quarter_and_workload_consistency(
    env: _Env, client: TestClient, db: Session
) -> None:
    _vis(db, env.oid, "department_scoped")
    PG, CG, CW, CC = (
        cm.CollabPlanGoal,
        cm.CollabGoal,
        cm.CollabWork,
        cm.CollabCommitment,
    )
    pg = PG(
        org_id=env.oid,
        kind=cm.PlanGoalKind.OBJECTIVE,
        quarter="2027 Q1",
        title="CB34",
        owner_user_id=env.refs["mgr"].uid,
    )
    no_u = om.Employee(org_id=env.oid, department_id=env.da, display_name="无账号")
    db.add_all([pg, no_u])
    db.commit()

    cands = {
        c["id"]: c
        for c in _req(client, env, "mgr", "GET", "/collaborator-candidates").json()
    }
    assert cands[str(env.refs["ea"].eid)]["user_id"] == str(env.refs["ea"].uid)
    assert (
        cands[str(no_u.id)]["user_id"] is None and str(env.refs["eb"].eid) not in cands
    )

    def drv(r: str, u: UUID, t: str) -> httpx.Response:
        pl = {
            "title": t,
            "target_start": D1.isoformat(),
            "target_end": D2.isoformat(),
            "owner_user_id": str(u),
        }
        return _req(
            client, env, r, "POST", f"/plan-goals/{pg.id}/derive-project", json=pl
        )

    assert drv("admin", env.refs["for"].uid, "X").status_code == 404
    assert drv("ea", env.refs["mgr"].uid, "U").status_code == 403
    assert drv("mgr", env.refs["eb"].uid, "O").status_code == 403
    for r, tk, ttl in (("mgr", "ea", "MgrDel"), ("admin", "eb", "AdmDel")):
        res = drv(r, env.refs[tk].uid, ttl)
        pr = res.json()["project"]
        assert (
            res.status_code == 201
            and pr["owner_user_id"] == str(env.refs[tk].uid)
            and pr["plan_goal_quarter"] == "2027 Q1"
        )
        ev = db.exec(
            select(AuditEvent)
            .where(
                AuditEvent.org_id == env.oid,
                AuditEvent.action == "collab.plan_project_derived",
                AuditEvent.target_id == str(pg.id),
            )
            .order_by(col(AuditEvent.created_at).desc())
        ).first()
        assert (
            ev
            and ev.details["owner_user_id"] == str(env.refs[tk].uid)
            and ev.details["actor_id"] == str(env.refs[r].uid)
        )

    ttls = {g["title"]: g for g in _req(client, env, "admin", "GET", "/goals").json()}
    assert (
        ttls["MgrDel"]["plan_goal_quarter"] == "2027 Q1"
        and ttls["调度引擎"]["plan_goal_quarter"] is None
    )

    _vis(db, env.oid, "open")
    wk1, wk2 = _WK1 + timedelta(days=42), _WK1 + timedelta(days=49)
    pg2 = PG(
        org_id=env.oid,
        kind=cm.PlanGoalKind.OBJECTIVE,
        quarter="2027 Q2",
        title="R4",
        owner_user_id=env.refs["admin"].uid,
    )
    db.add(pg2)
    db.flush()
    pids: list[UUID] = []
    for ttl, wk, rk, pct in (
        ("R4-70", wk1, "ea", 70),
        ("R4-50A", wk2, "eb", 50),
        ("R4-50B", wk2, "eb", 50),
    ):
        we = wk + timedelta(days=4)
        g = CG(
            org_id=env.oid,
            plan_goal_id=pg2.id,
            title=ttl,
            target_start=wk,
            target_end=we,
            status=cm.GoalStatus.ACTIVE,
            owner_user_id=env.refs["admin"].uid,
        )
        db.add(g)
        db.flush()
        w = CW(
            org_id=env.oid,
            goal_id=g.id,
            title=f"W-{ttl}",
            window_start=wk,
            window_end=we,
        )
        db.add(w)
        db.flush()
        db.add(
            CC(
                org_id=env.oid,
                goal_id=g.id,
                work_id=w.id,
                employee_id=env.refs[rk].eid,
                allocation_percent=pct,
                start_date=wk,
                end_date=we,
            )
        )
        pids.append(g.id)
    db.commit()

    det = _req(client, env, "admin", "GET", f"/plan-goals/{pg2.id}").json()
    ov = _req(
        client, env, "admin", "GET", f"/dispatch-overview?plan_goal_id={pg2.id}"
    ).json()
    p_by = {p["id"]: p["workload_summary"] for p in det["projects"]}
    o_by = {p["project_id"]: p for p in ov["project_loads"]}
    for pid in map(str, pids):
        assert p_by[pid]["status"] == "full" and p_by[pid]["full_count"] == 1
        assert (
            o_by[pid]["full_percent"] == 100
            and o_by[pid]["member_dots"][0]["status"] == "full"
        )


def test_dispatch_audits_exact_audit_id_lookup_and_isolation(
    env: _Env, client: TestClient, db: Session
) -> None:
    created_ids: list[UUID] = []
    ea, eb = env.refs["ea"], env.refs["eb"]
    base_ts = datetime.now(UTC) - timedelta(hours=2)
    try:
        for i in range(56):
            ts_ev = base_ts + timedelta(seconds=i)
            ev_id = uuid4()
            created_ids.append(ev_id)
            det: dict[str, Any] = {
                "action": "借调",
                "trigger": "失衡",
                "actor": eb.name,
                "affected_projects": [str(env.pa)],
                "affected_people": [
                    {
                        "employee_id": str(ea.eid),
                        "display_name": ea.name,
                        "role": "负责人",
                    },
                    {
                        "employee_id": str(eb.eid),
                        "display_name": eb.name,
                        "role": "被调动",
                    },
                ],
                "before": {"employee_id": str(eb.eid), "employee_name": eb.name},
                "after": f"{eb.name} ({eb.eid})",
                "mode": "suggest",
                "timestamp": ts_ev.isoformat(),
            }
            db.add(
                AuditEvent(
                    id=ev_id,
                    org_id=env.oid,
                    actor_type=ActorKind.USER,
                    actor_id=str(eb.uid),
                    action="collab.dispatch_adopted",
                    target_type="collab_dispatch_suggestion",
                    target_id=str(env.pa),
                    details=det,
                    created_at=ts_ev,
                )
            )
        foreign_ev_id = uuid4()
        non_dispatch_id = uuid4()
        created_ids.extend([foreign_ev_id, non_dispatch_id])
        db.add(
            AuditEvent(
                id=foreign_ev_id,
                org_id=env.foid,
                actor_type=ActorKind.USER,
                actor_id=str(env.refs["for"].uid),
                action="collab.dispatch_adopted",
                target_type="collab_dispatch_suggestion",
                target_id=str(env.fproj),
                details={"action": "外租户调度", "mode": "suggest"},
            )
        )
        db.add(
            AuditEvent(
                id=non_dispatch_id,
                org_id=env.oid,
                actor_type=ActorKind.USER,
                actor_id=str(env.refs["mgr"].uid),
                action="collab.goal_created",
                target_type="collab_goal",
                target_id=str(env.pa),
                details={"title": "非调度事件"},
            )
        )
        db.commit()

        oldest_id = created_ids[0]
        _vis(db, env.oid, "department_scoped")

        # S5: default list (limit=50) truncates the oldest record; ?audit_id= retrieves it with identical redaction.
        list_res = _req(client, env, "mgr", "GET", "/dispatch-audits")
        assert list_res.status_code == 200
        list_body = list_res.json()
        assert list_body["count"] == 50
        assert str(oldest_id) not in {x["id"] for x in list_body["items"]}

        exact_scoped = _req(
            client,
            env,
            "mgr",
            "GET",
            "/dispatch-audits",
            params={"audit_id": str(oldest_id)},
        )
        assert exact_scoped.status_code == 200
        scoped_body = exact_scoped.json()
        assert scoped_body["count"] == 1
        assert scoped_body["items"][0]["id"] == str(oldest_id)
        assert scoped_body["items"][0]["has_redacted_cross_department"] is True
        assert str(eb.eid) not in exact_scoped.text and eb.name not in exact_scoped.text

        _vis(db, env.oid, "open")
        exact_open = _req(
            client,
            env,
            "mgr",
            "GET",
            "/dispatch-audits",
            params={"audit_id": str(oldest_id), "project_id": str(env.pa)},
        )
        assert exact_open.status_code == 200
        open_body = exact_open.json()
        assert open_body["count"] == 1
        assert open_body["items"][0]["id"] == str(oldest_id)
        assert open_body["items"][0]["has_redacted_cross_department"] is False
        assert {p["employee_id"] for p in open_body["items"][0]["affected_people"]} == {
            str(ea.eid),
            str(eb.eid),
        }

        # S6: cross-tenant, non-dispatch, unknown UUID, and mismatched project_id all return empty 200.
        for bad_params in (
            {"audit_id": str(foreign_ev_id)},
            {"audit_id": str(non_dispatch_id)},
            {"audit_id": str(uuid4())},
            {"audit_id": str(oldest_id), "project_id": str(env.pb)},
        ):
            r = _req(client, env, "mgr", "GET", "/dispatch-audits", params=bad_params)
            assert r.status_code == 200
            assert r.json() == {"items": [], "count": 0}
    finally:
        db.rollback()
        ae_t = AuditEvent.__table__  # type: ignore[attr-defined]
        db.exec(ae_t.delete().where(col(AuditEvent.id).in_(created_ids)))
        db.commit()
        _vis(db, env.oid, "department_scoped")
