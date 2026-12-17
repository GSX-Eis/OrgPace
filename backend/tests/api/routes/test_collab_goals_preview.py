"""Spec-First API & domain tests (C2, C3, C5, C6) for Goal queries & creation."""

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
from app.domains.org import models as om
from app.models import User
from tests.utils.org import cleanup_new_users, delete_test_organization

W1, W1_E = date(2026, 12, 7), date(2026, 12, 11)
W2, W2_E = date(2026, 12, 14), date(2026, 12, 18)
u = uuid4


@dataclass(frozen=True, slots=True)
class _Ref:
    uid: UUID
    eid: UUID
    name: str
    hdr: dict[str, str]


@dataclass(frozen=True, slots=True)
class _Exp:
    owners: set[str]
    vis: set[str]
    red_w: set[UUID]
    rel_cnt: tuple[int, int] = (4, 0)
    hid_tok: tuple[str, ...] = ()
    has_red: bool = False


class _Env:
    def __init__(self) -> None:
        self.oid, self.foid = u(), u()
        self.da, self.da_s, self.db_ = u(), u(), u()
        self.url = f"/api/v1/orgs/{self.oid}/collab"
        self.refs: dict[str, _Ref] = {}
        self.gid, self.gsub, self.gb = u(), u(), u()
        self.w1, self.w2 = u(), u()


def _emp(
    db: Session,
    oid: UUID,
    did: UUID,
    nm: str,
    role: om.Role | None = None,
    rdid: UUID | None = None,
) -> _Ref:
    uid, eid, ml = u(), u(), f"g-{u().hex[:8]}@t.local"
    db.add(User(id=uid, username=ml, email=ml, hashed_password="unused"))
    db.flush()
    db.add(om.Employee(org_id=oid, id=eid, department_id=did, display_name=nm))
    mem = om.OrgMembership(org_id=oid, user_id=uid, employee_id=eid)
    db.add(mem)
    db.flush()
    if role:
        db.add(
            om.RoleGrant(
                org_id=oid, membership_id=mem.id, role=role, department_id=rdid
            )
        )
    tok = create_access_token(uid, expires_delta=timedelta(minutes=30))
    return _Ref(uid, eid, nm, {"Authorization": f"Bearer {tok}"})


@pytest.fixture(scope="module")
def env() -> Generator[_Env]:
    e = _Env()
    with Session(engine) as db:
        ex_uids = set(db.exec(select(User.id)).all())
        for oid, sl, nm in ((e.oid, "cg", "CollabGoal"), (e.foid, "cf", "Foreign")):
            db.add(om.Organization(id=oid, slug=f"{sl}-{oid.hex[:6]}", name=nm))
        db.flush()
        D, CS = om.Department, cap.CapacitySetting
        df = D(org_id=e.foid, name="ForeignDept")
        for r in (
            D(org_id=e.oid, id=e.da, name="A"),
            D(org_id=e.oid, id=e.da_s, name="AS", parent_department_id=e.da),
            D(org_id=e.oid, id=e.db_, name="B"),
            df,
        ):
            db.add(r)
        db.flush()
        A, M = om.Role.ORG_ADMIN, om.Role.DEPT_MANAGER
        specs = (
            ("admin", e.oid, e.da, "管理员甲", A, None),
            ("owner", e.oid, e.da, "目标负责人乙", M, e.da),
            ("emp_a", e.oid, e.da, "同部员工丁", None, None),
            ("emp_asub", e.oid, e.da_s, "下级员工戊", None, None),
            ("emp_b1", e.oid, e.db_, "跨部员工己", None, None),
            ("emp_b2", e.oid, e.db_, "跨部员工庚", None, None),
            ("foreign", e.foid, df.id, "外租户辛", A, None),
        )
        for k, oid, did, nm, role, rdid in specs:
            e.refs[k] = _emp(db, oid, did, nm, role, rdid)
        u0, uf = e.refs["admin"].uid, e.refs["foreign"].uid
        db.add(CS(org_id=e.oid, enabled=True, updated_by_user_id=u0))
        db.add(CS(org_id=e.foid, enabled=True, updated_by_user_id=uf))

        def m(cls: type[Any], cols: str, *vals: Any) -> None:
            db.add(cls(org_id=e.oid, **dict(zip(cols.split(), vals, strict=True))))

        CG, CW, CR, CC = (
            cm.CollabGoal,
            cm.CollabWork,
            cm.CollabRelation,
            cm.CollabCommitment,
        )
        g_c = "id title target_start target_end status owner_user_id"
        for gid, ttl, rk in (
            (e.gid, "跨部门联调", "owner"),
            (e.gsub, "子部门目标", "emp_asub"),
            (e.gb, "跨部目标", "emp_b1"),
        ):
            m(CG, g_c, gid, ttl, W1, W2_E, cm.GoalStatus.ACTIVE, e.refs[rk].uid)
        db.flush()
        w_c = "id goal_id title window_start window_end allocation_percent"
        for wid, ttl, s, ed, pct in (
            (e.w1, "底座", W1, W1_E, 30),
            (e.w2, "联调", W2, W2_E, 40),
        ):
            m(CW, w_c, wid, e.gid, ttl, s, ed, pct)
        db.flush()
        m(
            CR,
            "goal_id relation_kind source_work_id target_work_id dependency_kind",
            e.gid,
            cm.RelationKind.WORK_DEPENDENCY,
            e.w1,
            e.w2,
            cm.DependencyKind.FINISH_TO_START,
        )
        r_c = "goal_id relation_kind work_id source_employee_id target_employee_id collaboration_kind"
        for wid, sk, tk, ck in (
            (e.w1, "emp_a", "emp_asub", cm.CollaborationKind.CO_CREATE),
            (e.w1, "emp_a", "emp_b1", cm.CollaborationKind.HANDOFF),
            (e.w1, "emp_a", "emp_b2", cm.CollaborationKind.HANDOFF),
            (e.w2, "emp_b1", "emp_b2", cm.CollaborationKind.CO_CREATE),
        ):
            m(
                CR,
                r_c,
                e.gid,
                cm.RelationKind.PERSON_COLLABORATION,
                wid,
                e.refs[sk].eid,
                e.refs[tk].eid,
                ck,
            )
        CS_ST, CT = cm.CommitmentStatus, cm.CommitmentTrackingState
        c_c = "goal_id work_id employee_id role_in_work allocation_percent start_date end_date status tracking_state"
        for wid, rk, pct, s, ed, rw, st, ts in (
            (e.w1, "emp_a", 30, W1, W1_E, "execution", CS_ST.ACTIVE, CT.NO_TASKS),
            (e.w1, "emp_asub", 25, W1, W1_E, "lead", CS_ST.ACTIVE, CT.ON_TRACK),
            (e.w2, "emp_b1", 40, W2, W2_E, "lead", CS_ST.DONE, CT.OVERDUE),
            (e.w2, "emp_b2", 35, W2, W2_E, "reviewer", CS_ST.CANCELLED, CT.TASKS_DONE),
        ):
            m(CC, c_c, e.gid, wid, e.refs[rk].eid, rw, pct, s, ed, st, ts)
        db.commit()
    try:
        yield e
    finally:
        with Session(engine) as db:
            delete_test_organization(db, e.oid, e.foid)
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
    return c.get(f"{env.url}{path}", headers=env.refs[role].hdr, params=params or None)


def _post(c: TestClient, env: _Env, role: str, path: str, json: Any) -> httpx.Response:
    return c.post(f"{env.url}{path}", headers=env.refs[role].hdr, json=json)


def _chk(
    env: _Env, rows: list[dict[str, Any]], det: dict[str, Any], raw: str, exp: _Exp
) -> None:
    by_gid = {UUID(x["id"]): x for x in rows}
    for gid, rk in ((env.gid, "owner"), (env.gsub, "emp_asub"), (env.gb, "emp_b1")):
        g = by_gid[gid]
        if rk in exp.owners:
            assert g["owner_user_id"] == str(env.refs[rk].uid)
            assert g["owner_name"] == env.refs[rk].name
        else:
            assert g["owner_user_id"] is None and g["owner_name"] is None
    assert (det["owner_user_id"] is None) == ("owner" not in exp.owners)
    assert det["has_redacted_cross_department"] is exp.has_red
    for k in {"emp_a", "emp_asub", "emp_b1", "emp_b2"} - exp.vis:
        assert str(env.refs[k].eid) not in raw and env.refs[k].name not in raw
    for tok in exp.hid_tok:
        assert tok not in raw
    vis_c = [c for c in det["commitments"] if not c["person_redacted"]]
    red_c = [c for c in det["commitments"] if c["person_redacted"]]
    assert len(vis_c) == len(exp.vis) and len(red_c) == len(exp.red_w)
    assert {c["employee_id"] for c in vis_c} == {str(env.refs[k].eid) for k in exp.vis}
    assert {c["work_id"] for c in red_c} == {str(w) for w in exp.red_w}
    pc = [r for r in det["relations"] if r["relation_kind"] == "person_collaboration"]
    pr = [r for r in pc if r["person_redacted"]]
    assert (len(pc) - len(pr), len(pr)) == exp.rel_cnt and all(
        r["id"] is None for r in pr
    )
    rk_none = (
        "id employee_id employee_name role_in_work status tracking_state allocation_percent start_date end_date"
    ).split()
    assert all(c[f] is None for c in red_c for f in rk_none)


def test_c2_create_goal_without_department(
    env: _Env, client: TestClient, db: Session
) -> None:
    body = {
        "title": "无部门目标",
        "target_start": W1.isoformat(),
        "target_end": W2_E.isoformat(),
        "context_department_id": None,
    }
    assert _post(client, env, "emp_a", "/goals", body).status_code == 403
    assert (
        _post(
            client,
            env,
            "owner",
            "/goals",
            {**body, "context_department_id": str(env.db_)},
        ).status_code
        == 403
    )
    created_ids: list[UUID] = []
    try:
        for did in (None, str(env.da)):
            res = _post(
                client, env, "owner", "/goals", {**body, "context_department_id": did}
            )
            assert res.status_code == 201
            c = res.json()
            gid = UUID(c["id"])
            created_ids.append(gid)
            assert c["context_department_id"] == did and c["is_owner"]
            assert c["revision"] == 1 and c["status"] == "draft"
            q = select(AuditEvent).where(
                AuditEvent.org_id == env.oid,
                AuditEvent.action == "collab.goal_created",
                AuditEvent.target_id == str(gid),
            )
            assert db.exec(q).one().target_type == "collab_goal"
        listed = _get(client, env, "owner", "/goals", status="draft")
        assert listed.status_code == 200 and {str(x) for x in created_ids} <= {
            x["id"] for x in listed.json()
        }
    finally:
        if created_ids:
            ae, cg = AuditEvent.__table__, cm.CollabGoal.__table__  # type: ignore[attr-defined]
            db.exec(
                ae.delete().where(
                    AuditEvent.org_id == env.oid,
                    col(AuditEvent.target_id).in_([str(x) for x in created_ids]),
                )
            )
            db.exec(cg.delete().where(col(cm.CollabGoal.id).in_(created_ids)))
            db.commit()
    for bad, code in (
        ({**body, "target_start": W2.isoformat(), "target_end": W1.isoformat()}, 422),
        ({**body, "title": "   "}, 422),
        ({**body, "context_department_id": str(u())}, 404),
    ):
        assert _post(client, env, "owner", "/goals", bad).status_code == code


def test_c3_department_scoped_matrix_and_open_mode(
    env: _Env, client: TestClient, db: Session
) -> None:
    all_ow, all_v = (
        {"owner", "emp_asub", "emp_b1"},
        {"emp_a", "emp_asub", "emp_b1", "emp_b2"},
    )
    open_exp = _Exp(all_ow, all_v, set())
    hid_all = ("overdue", "tasks_done", "reviewer", "cancelled")
    cases = (
        (
            "emp_a",
            _Exp(
                set(),
                {"emp_a"},
                {env.w1, env.w2},
                (0, 3),
                ("on_track", "lead", *hid_all),
                True,
            ),
        ),
        (
            "emp_asub",
            _Exp({"emp_asub"}, {"emp_asub"}, {env.w1, env.w2}, (0, 3), hid_all, True),
        ),
        (
            "owner",
            _Exp(
                {"owner", "emp_asub"},
                {"emp_a", "emp_asub"},
                {env.w2},
                (1, 2),
                hid_all,
                True,
            ),
        ),
        ("admin", open_exp),
    )
    dets: dict[str, dict[str, Any]] = {}
    for role, exp in cases:
        rl, rd = (
            _get(client, env, role, "/goals"),
            _get(client, env, role, f"/goals/{env.gid}"),
        )
        assert rl.status_code == 200 and rd.status_code == 200
        dets[role] = rd.json()
        _chk(env, rl.json(), dets[role], rd.text, exp)

    ow_det = dets["owner"]
    sub_c = next(
        c
        for c in ow_det["commitments"]
        if c["employee_id"] == str(env.refs["emp_asub"].eid)
    )
    assert (sub_c["role_in_work"], sub_c["tracking_state"]) == ("lead", "on_track")
    assert any(
        not r["person_redacted"]
        and r["target_employee_id"] == str(env.refs["emp_asub"].eid)
        for r in ow_det["relations"]
    )

    gp_p = Principal(
        ActorKind.USER,
        env.oid,
        env.refs["emp_b1"].uid,
        env.refs["emp_b1"].eid,
        False,
        frozenset(),
    )
    gp_l = [
        x.model_dump(mode="json")
        for x in queries.list_goals(gp_p, db, is_authorized_global_planner=True)
    ]
    gp_d = queries.get_goal_detail(gp_p, db, env.gid, is_authorized_global_planner=True)
    _chk(env, gp_l, gp_d.model_dump(mode="json"), gp_d.model_dump_json(), open_exp)

    _set_mode(db, env.oid, enabled=True, vis="open")
    try:
        for role in ("emp_b1", "emp_a"):
            rl, rd = (
                _get(client, env, role, "/goals"),
                _get(client, env, role, f"/goals/{env.gid}"),
            )
            assert rl.status_code == 200 and rd.status_code == 200
            _chk(env, rl.json(), rd.json(), rd.text, open_exp)
        b1_c = next(
            c
            for c in _get(client, env, "emp_a", f"/goals/{env.gid}").json()[
                "commitments"
            ]
            if c["employee_id"] == str(env.refs["emp_b1"].eid)
        )
        assert (b1_c["status"], b1_c["tracking_state"], b1_c["role_in_work"]) == (
            "done",
            "overdue",
            "lead",
        )
    finally:
        _set_mode(db, env.oid, enabled=True, vis="department_scoped")


def test_c5_c6_cross_tenant_and_disabled_gate(
    env: _Env, client: TestClient, db: Session
) -> None:
    hdr, g_in = (
        env.refs["foreign"].hdr,
        {"title": "X", "target_start": W1.isoformat(), "target_end": W1_E.isoformat()},
    )
    calls = (
        ("get", "/goals", None),
        ("post", "/goals", g_in),
        ("get", f"/goals/{env.gid}", None),
    )
    for bo in (env.oid, u()):
        for mth, pth, js in calls:
            kw: dict[str, Any] = {"headers": hdr, **({"json": js} if js else {})}
            assert (
                getattr(client, mth)(f"/api/v1/orgs/{bo}/collab{pth}", **kw).status_code
                == 404
            )

    f_ref = env.refs["foreign"]
    fp = Principal(ActorKind.USER, env.foid, f_ref.uid, f_ref.eid, True, frozenset())
    gi = queries.GoalCreateInput(title="X", target_start=W1, target_end=W1_E)
    for call in (
        lambda: queries.list_goals(fp, db, org_id=env.oid),
        lambda: queries.get_goal_detail(fp, db, env.gid, org_id=env.oid),
        lambda: queries.create_goal(fp, db, gi, org_id=env.oid),
    ):
        with pytest.raises(CollabForbidden) as exc:
            call()
        assert exc.value.status_code == 403
    sys_p = Principal(ActorKind.SYSTEM_WORKER, env.oid, None, None, False, frozenset())
    with pytest.raises(CollabForbidden) as exc:
        queries.create_goal(sys_p, db, gi)
    assert exc.value.status_code == 403

    assert _get(client, env, "admin", f"/goals/{u()}").status_code == 404
    with pytest.raises(commit_gate.CollabNotFound):
        queries.get_goal_detail(fp, db, u())

    _set_mode(db, env.oid, enabled=False)
    try:
        for mth, pth, js in calls:
            kw = {"headers": env.refs["admin"].hdr, **({"json": js} if js else {})}
            assert getattr(client, mth)(f"{env.url}{pth}", **kw).status_code == 404
    finally:
        _set_mode(db, env.oid, enabled=True)


def test_c3_c4_c5_goal_commitment_feedback_flags(
    env: _Env, client: TestClient, db: Session
) -> None:
    fgid, fwid = u(), u()
    c_act, c_done_sub, c_done_b1, c_done_res, c_done_ow = u(), u(), u(), u(), u()
    res_eid = u()
    fb_body = {
        "text": "按时高质量完成跨部门协作交付并补充完整边界测试验证。",
        "capability_keys": ["backend"],
    }
    try:
        sv = capm.CapabilitySchemaVersion(
            org_id=env.oid, version=1, status=capm.SchemaStatus.ACTIVE
        )
        db.add(sv)
        db.flush()
        rubric = {"levels": [{"key": "routine", "label": "R", "description": "R"}]}
        db.add(
            capm.CapabilityDefinition(
                org_id=env.oid,
                schema_version_id=sv.id,
                key="backend",
                position=0,
                name="后端开发",
                level_rubric=rubric,
            )
        )
        db.add(
            om.Employee(
                org_id=env.oid,
                id=res_eid,
                department_id=env.da_s,
                display_name="已离职员工",
                employment_status=om.EmploymentStatus.INACTIVE,
            )
        )
        db.add(
            cm.CollabGoal(
                id=fgid,
                org_id=env.oid,
                title="反馈资格目标",
                target_start=W1,
                target_end=W2_E,
                status=cm.GoalStatus.ACTIVE,
                owner_user_id=env.refs["owner"].uid,
            )
        )
        db.flush()
        db.add(
            cm.CollabWork(
                id=fwid,
                org_id=env.oid,
                goal_id=fgid,
                title="反馈工作包",
                window_start=W1,
                window_end=W2_E,
                allocation_percent=30,
            )
        )
        db.flush()
        CS_ST, CT = cm.CommitmentStatus, cm.CommitmentTrackingState
        for cid, eid, st in (
            (c_act, env.refs["emp_a"].eid, CS_ST.ACTIVE),
            (c_done_sub, env.refs["emp_asub"].eid, CS_ST.DONE),
            (c_done_b1, env.refs["emp_b1"].eid, CS_ST.DONE),
            (c_done_res, res_eid, CS_ST.DONE),
            (c_done_ow, env.refs["owner"].eid, CS_ST.DONE),
        ):
            db.add(
                cm.CollabCommitment(
                    id=cid,
                    org_id=env.oid,
                    goal_id=fgid,
                    work_id=fwid,
                    employee_id=eid,
                    role_in_work="execution",
                    allocation_percent=20,
                    start_date=W1,
                    end_date=W2_E,
                    status=st,
                    tracking_state=CT.TASKS_DONE if st == CS_ST.DONE else CT.ON_TRACK,
                )
            )
        db.commit()

        # Submit admin feedback on cross-dept emp_b1 to verify C3 open-mode non-leakage
        r_fb_b1 = _post(
            client, env, "admin", f"/commitments/{c_done_b1}/feedback", fb_body
        )
        assert r_fb_b1.status_code == 201

        def _by_cid(role: str) -> dict[str, dict[str, Any]]:
            res = _get(client, env, role, f"/goals/{fgid}")
            assert res.status_code == 200
            return {
                str(c["id"]): c
                for c in res.json()["commitments"]
                if not c["person_redacted"]
            }

        # C5: department_scoped redacts cross-dept commitments with False flags
        _set_mode(db, env.oid, enabled=True, vis="department_scoped")
        red_emp_a = [
            c
            for c in _get(client, env, "emp_a", f"/goals/{fgid}").json()["commitments"]
            if c["person_redacted"]
        ]
        assert len(red_emp_a) == 1
        assert red_emp_a[0]["can_submit_feedback"] is False
        assert red_emp_a[0]["has_feedback"] is False

        # C3: open mode must NOT grant feedback capability or leak has_feedback to non-managers / self
        _set_mode(db, env.oid, enabled=True, vis="open")
        ow_open = _by_cid("owner")
        assert ow_open[str(c_done_b1)]["can_submit_feedback"] is False
        assert ow_open[str(c_done_b1)]["has_feedback"] is False
        assert ow_open[str(c_done_ow)]["can_submit_feedback"] is False
        assert ow_open[str(c_done_ow)]["has_feedback"] is False

        for non_mgr in ("emp_a", "emp_b1"):
            m_open = _by_cid(non_mgr)
            for cid in (c_act, c_done_sub, c_done_b1, c_done_res, c_done_ow):
                assert m_open[str(cid)]["can_submit_feedback"] is False
                assert m_open[str(cid)]["has_feedback"] is False

        # C4: managing manager (owner for da/da_s) & org_admin state matrix + flip on submit
        assert ow_open[str(c_act)]["can_submit_feedback"] is False
        assert ow_open[str(c_act)]["has_feedback"] is False
        assert ow_open[str(c_done_res)]["can_submit_feedback"] is False
        assert ow_open[str(c_done_res)]["has_feedback"] is False
        assert ow_open[str(c_done_sub)]["can_submit_feedback"] is True
        assert ow_open[str(c_done_sub)]["has_feedback"] is False

        r_fb_sub = _post(
            client, env, "owner", f"/commitments/{c_done_sub}/feedback", fb_body
        )
        assert r_fb_sub.status_code == 201
        for mgr_role in ("owner", "admin"):
            after = _by_cid(mgr_role)
            assert after[str(c_done_sub)]["can_submit_feedback"] is False
            assert after[str(c_done_sub)]["has_feedback"] is True
        adm_after = _by_cid("admin")
        assert adm_after[str(c_act)]["can_submit_feedback"] is False
        assert adm_after[str(c_act)]["has_feedback"] is False
        assert adm_after[str(c_done_res)]["can_submit_feedback"] is False
        assert adm_after[str(c_done_res)]["has_feedback"] is False
        assert adm_after[str(c_done_b1)]["can_submit_feedback"] is False
        assert adm_after[str(c_done_b1)]["has_feedback"] is True
        assert adm_after[str(c_done_ow)]["can_submit_feedback"] is True
        assert adm_after[str(c_done_ow)]["has_feedback"] is False

        # Terminated employee with prior feedback keeps has_feedback=True, can_submit_feedback=False
        res_emp = db.exec(
            select(om.Employee).where(
                om.Employee.org_id == env.oid, om.Employee.id == res_eid
            )
        ).one()
        res_emp.employment_status = om.EmploymentStatus.ACTIVE
        db.add(res_emp)
        db.commit()
        assert (
            _post(
                client, env, "owner", f"/commitments/{c_done_res}/feedback", fb_body
            ).status_code
            == 201
        )
        res_emp.employment_status = om.EmploymentStatus.INACTIVE
        db.add(res_emp)
        db.commit()
        res_after = _by_cid("owner")[str(c_done_res)]
        assert res_after["can_submit_feedback"] is False
        assert res_after["has_feedback"] is True

        # SYSTEM_WORKER sees False on all commitments
        sys_det = queries.get_goal_detail(Principal.system_worker(env.oid), db, fgid)
        assert all(
            not c.can_submit_feedback and not c.has_feedback
            for c in sys_det.commitments
        )
    finally:
        db.rollback()
        cc_t = cm.CollabCommitment.__table__  # type: ignore[attr-defined]
        cw_t = cm.CollabWork.__table__  # type: ignore[attr-defined]
        cg_t = cm.CollabGoal.__table__  # type: ignore[attr-defined]
        db.exec(cc_t.delete().where(cm.CollabCommitment.goal_id == fgid))
        db.exec(cw_t.delete().where(cm.CollabWork.goal_id == fgid))
        db.exec(cg_t.delete().where(cm.CollabGoal.id == fgid))
        db.commit()
        _set_mode(db, env.oid, enabled=True, vis="department_scoped")


@pytest.mark.parametrize(
    ("vis", "role", "expected_roles"),
    [
        ("open", "emp_a", {"admin", "owner", "emp_a", "emp_asub", "emp_b1", "emp_b2"}),
        ("open", "owner", {"admin", "owner", "emp_a", "emp_asub", "emp_b1", "emp_b2"}),
        ("open", "admin", {"admin", "owner", "emp_a", "emp_asub", "emp_b1", "emp_b2"}),
        ("department_scoped", "emp_a", {"emp_a"}),
        ("department_scoped", "emp_asub", {"emp_asub"}),
        ("department_scoped", "emp_b1", {"emp_b1"}),
        ("department_scoped", "owner", {"admin", "owner", "emp_a", "emp_asub"}),
        (
            "department_scoped",
            "admin",
            {"admin", "owner", "emp_a", "emp_asub", "emp_b1", "emp_b2"},
        ),
    ],
)
def test_collaborator_candidates_visibility_matrix(
    client: TestClient,
    db: Session,
    env: _Env,
    vis: str,
    role: str,
    expected_roles: set[str],
) -> None:
    try:
        _set_mode(db, env.oid, enabled=True, vis=vis)
        res = _get(client, env, role, "/collaborator-candidates")
        assert res.status_code == 200
        rows = res.json()
        expected_ids = {str(env.refs[k].eid) for k in expected_roles}
        assert {r["id"] for r in rows} == expected_ids
        for r in rows:
            assert set(r.keys()) == {
                "id",
                "display_name",
                "department_id",
                "department_name",
                "user_id",
            }
    finally:
        _set_mode(db, env.oid, enabled=True, vis="department_scoped")


def test_collaborator_candidates_boundaries_and_e8_isolation(
    client: TestClient, db: Session, env: _Env
) -> None:
    inactive_eid, nodept_eid = u(), u()
    try:
        db.add(
            om.Employee(
                org_id=env.oid,
                id=inactive_eid,
                department_id=env.da,
                display_name="已离职员工",
                employment_status=om.EmploymentStatus.INACTIVE,
                work_email="inactive@t.local",
                employee_code="OFF-001",
            )
        )
        db.add(
            om.Employee(
                org_id=env.oid,
                id=nodept_eid,
                department_id=None,
                display_name="无部门活跃员工",
                employment_status=om.EmploymentStatus.ACTIVE,
                work_email="secret-nodept@t.local",
                employee_code="ACT-999",
                title="Staff Engineer",
                job_family="ENG",
                work_location="SH",
            )
        )
        db.commit()

        # Open mode returns active no-dept employee with minimal fields only, excludes inactive & foreign org
        _set_mode(db, env.oid, enabled=True, vis="open")
        open_res = _get(client, env, "emp_a", "/collaborator-candidates")
        assert open_res.status_code == 200
        open_rows = open_res.json()
        open_by_id = {r["id"]: r for r in open_rows}
        assert str(inactive_eid) not in open_by_id
        assert str(env.refs["foreign"].eid) not in open_by_id
        assert open_by_id[str(nodept_eid)] == {
            "id": str(nodept_eid),
            "display_name": "无部门活跃员工",
            "department_id": None,
            "department_name": None,
            "user_id": None,
        }
        assert open_by_id[str(env.refs["emp_asub"].eid)]["department_name"] == "AS"
        raw_text = open_res.text
        assert "secret-nodept@t.local" not in raw_text
        assert "ACT-999" not in raw_text
        assert "Staff Engineer" not in raw_text

        # Even in open mode, GET /orgs/{org_id}/employees strictly keeps E8 Principal scope
        e8_res = client.get(
            f"/api/v1/orgs/{env.oid}/employees", headers=env.refs["emp_a"].hdr
        )
        assert e8_res.status_code == 200
        assert {r["id"] for r in e8_res.json()["data"]} == {str(env.refs["emp_a"].eid)}

        # Department-scoped: no-dept active employee is hidden from manager & regular employee, visible to org admin / gp
        _set_mode(db, env.oid, enabled=True, vis="department_scoped")
        mgr_ids = {
            r["id"]
            for r in _get(client, env, "owner", "/collaborator-candidates").json()
        }
        assert str(nodept_eid) not in mgr_ids
        adm_ids = {
            r["id"]
            for r in _get(client, env, "admin", "/collaborator-candidates").json()
        }
        assert str(nodept_eid) in adm_ids and str(inactive_eid) not in adm_ids
        gp_ids = {
            str(r.id)
            for r in queries.list_collaborator_candidates(
                Principal(
                    ActorKind.USER,
                    env.oid,
                    env.refs["emp_a"].uid,
                    env.refs["emp_a"].eid,
                    False,
                    frozenset(),
                ),
                db,
                is_authorized_global_planner=True,
            )
        }
        assert str(nodept_eid) in gp_ids

        # Cross-tenant denied at both HTTP route (404) and domain layer (403)
        cross_res = _get(client, env, "foreign", "/collaborator-candidates")
        assert cross_res.status_code == 404
        with pytest.raises(CollabForbidden):
            queries.list_collaborator_candidates(
                Principal(
                    ActorKind.USER,
                    env.foid,
                    env.refs["foreign"].uid,
                    env.refs["foreign"].eid,
                    True,
                    frozenset(),
                ),
                db,
                org_id=env.oid,
            )

        # Disabled collab/capacity module returns 404
        _set_mode(db, env.oid, enabled=False, vis="open")
        dis_res = _get(client, env, "emp_a", "/collaborator-candidates")
        assert dis_res.status_code == 404
    finally:
        db.rollback()
        emp_t = om.Employee.__table__  # type: ignore[attr-defined]
        db.exec(
            emp_t.delete().where(col(om.Employee.id).in_([inactive_eid, nodept_eid]))
        )
        db.commit()
        _set_mode(db, env.oid, enabled=True, vis="department_scoped")


@pytest.mark.parametrize(
    ("role", "expected"),
    [
        ("admin", {"gid": True, "gsub": True, "gb": True}),
        ("owner", {"gid": True, "gsub": True, "gb": False}),
        ("emp_asub", {"gid": False, "gsub": True, "gb": False}),
        ("emp_a", {"gid": False, "gsub": False, "gb": False}),
    ],
)
def test_goal_can_manage_permission_matrix(
    env: _Env,
    client: TestClient,
    db: Session,
    role: str,
    expected: dict[str, bool],
) -> None:
    gids = {"gid": env.gid, "gsub": env.gsub, "gb": env.gb}
    for vis in ("department_scoped", "open"):
        _set_mode(db, env.oid, enabled=True, vis=vis)
        list_res = _get(client, env, role, "/goals")
        assert list_res.status_code == 200
        by_id = {UUID(item["id"]): item for item in list_res.json()}
        for key, gid in gids.items():
            assert by_id[gid]["can_manage"] is expected[key]
            det_res = _get(client, env, role, f"/goals/{gid}")
            assert det_res.status_code == 200
            assert det_res.json()["can_manage"] is expected[key]
    _set_mode(db, env.oid, enabled=True, vis="department_scoped")


@pytest.mark.unit
@pytest.mark.parametrize(
    (
        "is_worker",
        "same_org",
        "is_admin",
        "managed",
        "ctx_dept",
        "own_dept",
        "exp",
    ),
    [
        (False, True, True, (), None, "b", True),
        (False, True, False, ("a", "asub"), None, "asub", True),
        (False, True, False, ("a", "asub"), "asub", "b", True),
        (False, True, False, ("c",), "b", "asub", False),
        (False, True, False, (), None, "a", False),
        (True, True, False, (), "a", "a", False),
        (False, False, True, ("a",), "a", "a", False),
    ],
)
def test_can_manage_goal_actor_and_dispatch_parity(
    is_worker: bool,
    same_org: bool,
    is_admin: bool,
    managed: tuple[str, ...],
    ctx_dept: str | None,
    own_dept: str,
    exp: bool,
) -> None:
    from app.domains.collab import dispatch_engine

    oid, other_oid = u(), u()
    depts = {"a": u(), "asub": u(), "b": u(), "c": u()}
    owner_uid = u()
    proj = cm.CollabGoal(
        org_id=oid,
        title="P",
        target_start=W1,
        target_end=W2_E,
        owner_user_id=owner_uid,
        context_department_id=depts[ctx_dept] if ctx_dept else None,
    )
    emp = om.Employee(
        org_id=oid,
        id=u(),
        department_id=depts[own_dept],
        display_name="Owner",
    )
    u_map: dict[UUID, om.Employee | None] = {owner_uid: emp}
    target_oid = oid if same_org else other_oid
    principal = (
        Principal.system_worker(target_oid)
        if is_worker
        else Principal(
            actor_type=ActorKind.USER,
            org_id=target_oid,
            user_id=u(),
            employee_id=None,
            is_org_admin=is_admin,
            managed_department_ids=frozenset(depts[k] for k in managed),
        )
    )
    assert queries.can_manage_goal(principal, proj, u_map) is exp
    assert dispatch_engine._can_manage(principal, proj, u_map) is exp


def test_c1_to_c6_stage_patch_legacy_and_bot_drafts(
    env: _Env, client: TestClient, db: Session
) -> None:
    from app.domains.bot import models as bm
    from app.domains.bot import store as bot_store

    leg = _get(client, env, "owner", f"/goals/{env.gid}").json()
    assert len(leg["stages"]) == 1 and leg["stages"][0]["is_implicit"]
    assert set(leg["stages"][0]["work_ids"]) == {str(env.w1), str(env.w2)}
    mgr_b = _emp(db, env.oid, env.db_, "B", om.Role.DEPT_MANAGER, env.db_)
    db.commit()
    w1, w1e, w2e = W1.isoformat(), W1_E.isoformat(), W2_E.isoformat()
    gp = {
        "title": "S",
        "target_start": w1,
        "target_end": w2e,
        "context_department_id": str(env.da),
        "rejection_mode": "all_or_nothing",
    }
    gid = UUID(_post(client, env, "owner", "/goals", gp).json()["id"])
    sid, wid, ow, cid = u(), u(), env.refs["owner"], u()
    p_ow = Principal(
        ActorKind.USER, env.oid, ow.uid, ow.eid, False, frozenset({env.da, env.da_s})
    )
    bs = bot_store.create_session(db, p_ow)
    base = {"title": "T", "window_start": w1, "window_end": w1e}
    ng_base = {
        k: gp[k] for k in ("target_start", "target_end", "context_department_id")
    }
    w1b, w2b = str(u()), str(u())
    ea, eb1 = str(env.refs["emp_a"].eid), str(env.refs["emp_b1"].eid)

    def aw(i: str) -> dict[str, Any]:
        return {
            "op": "add_work",
            "work": base | {"work_id": i, "goal_id": "new", "deliverable": ""},
        }

    def ar(rt: str, s: str, t: str, k: str, w: str | None = None) -> dict[str, Any]:
        return {
            "op": "add_relation",
            "relation": {
                "relation_id": str(u()),
                "relation_type": rt,
                "source_id": s,
                "target_id": t,
                "kind": k,
                "work_id": w,
            },
        }

    dpl = {
        "new_goal": ng_base | {"title": "B"},
        "ops": [
            aw(w1b),
            aw(w2b),
            ar("work_dependency", w1b, w2b, "finish_to_start"),
            ar(
                "person_collaboration",
                ea,
                str(env.refs["emp_asub"].eid),
                "handoff",
                w1b,
            ),
        ],
        "allow_elastic": False,
    }
    cur_scp = bot_store.session_scope(db, p_ow)
    crd = {
        "type": "capacity_card",
        "kind": "collab_patch",
        "card_id": str(cid),
        "title": "C",
        "arguments": dpl,
    }
    bot_store.append_message(
        db,
        bs,
        "assistant",
        {
            "messages": [crd],
            "collab_draft_payloads": {str(cid): dpl},
            "scope": cur_scp | {"is_org_admin": True},
        },
    )
    dg = queries.bot_draft_goal_id(env.oid, cid)

    def pt(body: dict[str, Any], h: dict[str, str] = ow.hdr) -> httpx.Response:
        return client.patch(f"{env.url}/goals/{gid}", headers=h, json=body)

    def dc(ep: str) -> httpx.Response:
        return client.post(f"{env.url}/draft-cards/{cid}/{ep}", headers=ow.hdr)

    def wl() -> dict[str, Any]:
        return _get(
            client, env, "owner", "/outputs/workload", window_start=w1, window_end=w1e
        ).json()

    try:
        for hdr, code in (
            (env.refs["emp_a"].hdr, 403),
            (mgr_b.hdr, 403),
            (env.refs["foreign"].hdr, 404),
        ):
            if code == 403:
                assert (
                    client.get(f"{env.url}/goals/{gid}", headers=hdr).status_code == 403
                )
            assert pt({"title": "X"}, hdr).status_code == code
        assert str(gid) not in {
            x["id"] for x in client.get(f"{env.url}/goals", headers=mgr_b.hdr).json()
        }
        assert (
            str(gid)
            not in _get(client, env, "owner", "/outputs/schedule").json()["goal_titles"]
        )
        wl0, oe = wl(), (W2_E + timedelta(days=7)).isoformat()
        s1 = {
            "id": str(sid),
            "title": "S1",
            "stage_goal": "G",
            "window_start": w1,
            "window_end": oe,
            "sort_order": 0,
        }
        r422 = pt({"upsert_stages": [s1]})
        assert (
            r422.status_code == 422
            and r422.json()["detail"]["code"] == "stage_window_out_of_bounds"
        )
        asg = {
            "employee_id": eb1,
            "allocation_percent": 20,
            "start_date": w1,
            "end_date": w1e,
            "role_in_work": "execution",
        }
        rl = {
            "relation_type": "person_collaboration",
            "kind": "handoff",
            "source_id": ea,
            "target_id": eb1,
        }
        wk = base | {
            "id": str(wid),
            "parent_work_id": str(sid),
            "allocation_percent": 40,
            "required_capabilities": [{"key": "nere2532_cap", "minimum_level": ""}],
            "draft_spec": {
                "candidate_id": eb1,
                "assignments": [asg],
                "relations": [rl],
            },
        }
        ok = pt(
            {"upsert_stages": [s1], "extend_project_dates": True, "upsert_works": [wk]}
        )
        assert ok.status_code == 200 and (
            ok.json()["target_end"],
            ok.json()["rejection_mode"],
        ) == (oe, "all_or_nothing")
        assert ok.json()["stages"][0]["work_ids"] == [str(wid)]
        ds = next(x for x in ok.json()["works"] if x["id"] == str(wid))["draft_spec"]
        assert ok.json()["has_redacted_cross_department"] is True
        assert str(gid) not in {
            x["project_id"]
            for x in _get(client, env, "owner", "/dispatch-overview").json()[
                "project_loads"
            ]
        }
        assert ds == {
            "candidate_id": None,
            "person_redacted": True,
            "assignments": [{"person_redacted": True}],
            "relations": [
                {"relation_type": "person_collaboration", "person_redacted": True}
            ],
        }
        wl1 = wl()
        assert (
            wl1["person_weeks"] == wl0["person_weeks"]
            and wl1["capability_bottlenecks"] == wl0["capability_bottlenecks"]
        )
        c_id = u()
        assert (
            pt(
                {"upsert_works": [base | {"id": str(c_id), "parent_work_id": str(wid)}]}
            ).status_code
            == 200
        )
        assert (
            pt({"upsert_works": [wk | {"parent_work_id": str(c_id)}]}).status_code
            == 422
        )
        assert pt({"delete_work_ids": [str(sid)]}).status_code == 422
        clr_hid = pt({"upsert_works": [wk | {"draft_spec": None}]})
        assert (
            clr_hid.status_code == 200
            and (
                next(x for x in clr_hid.json()["works"] if x["id"] == str(wid))[
                    "draft_spec"
                ]
                or {}
            ).get("person_redacted")
            is True
        )
        s_vis, w_vis = str(u()), str(u())
        pt(
            {
                "upsert_stages": [s1 | {"id": s_vis, "title": "SV", "sort_order": 1}],
                "upsert_works": [
                    base
                    | {
                        "id": w_vis,
                        "parent_work_id": s_vis,
                        "draft_spec": {"candidate_id": ea},
                    },
                ],
            }
        )
        clr = pt(
            {
                "upsert_works": [
                    base | {"id": w_vis, "parent_work_id": s_vis, "draft_spec": None}
                ]
            }
        )
        assert (
            clr.status_code == 200
            and next(x for x in clr.json()["works"] if x["id"] == w_vis)["draft_spec"]
            is None
        )
        assert pt({"delete_stage_ids": [str(sid)]}).status_code == 409
        rem = pt({"delete_stage_ids": [s_vis]})
        assert rem.status_code == 200 and {s_vis, w_vis}.isdisjoint(
            {x["id"] for x in rem.json()["works"]}
        )
        bad = wk | {"draft_spec": {"candidate_id": 42}}
        assert pt({"upsert_works": [bad]}).status_code == 422
        assert _get(client, env, "owner", f"/goals/{gid}").status_code == 200
        for shrunk in (
            Principal(ActorKind.USER, env.oid, ow.uid, ow.eid, False, frozenset()),
            Principal(
                ActorKind.USER, env.oid, ow.uid, ow.eid, False, frozenset({env.da_s})
            ),
        ):
            assert all(x.id != gid for x in queries.list_goals(shrunk, db))
            with pytest.raises(CollabForbidden):
                queries.get_goal_detail(shrunk, db, gid)
        assert str(dg) not in {
            x["id"]
            for x in _get(
                client, env, "owner", "/goals", include_bot_drafts=True
            ).json()
        }
        assert dc("materialize").status_code == 404
        db.exec(
            bm.BotMessage.__table__.delete().where(bm.BotMessage.session_id == bs.id)
        )  # type: ignore[attr-defined]
        bot_store.append_message(
            db,
            bs,
            "assistant",
            {
                "messages": [crd],
                "collab_draft_payloads": {str(cid): dpl},
                "scope": cur_scp,
            },
        )
        db.commit()
        assert str(dg) not in {
            x["id"] for x in _get(client, env, "owner", "/goals").json()
        }
        assert any(
            x["id"] == str(dg) and x["is_bot_draft"]
            for x in _get(
                client, env, "owner", "/goals", include_bot_drafts=True
            ).json()
        )
        mat = dc("materialize")
        assert (
            mat.status_code == 200
            and mat.json()["id"] == str(dg)
            and dc("materialize").json()["id"] == str(dg)
        )
        det = _get(client, env, "owner", f"/goals/{dg}").json()
        w1_ds = next(x["draft_spec"] for x in det["works"] if x.get("draft_spec"))
        assert (
            len(det["relations"]) == 1
            and w1_ds["relations"][0]["relation_type"] == "person_collaboration"
        )
        for ep in ("preview", "submit"):
            r_dup = dc(ep)
            assert r_dup.status_code == 409 and r_dup.json()["detail"][
                "goal_id"
            ] == str(dg)
        p_url = f"{env.url}/goals/{dg}"
        invalid = client.patch(
            p_url,
            headers=ow.hdr,
            json={
                "upsert_works": [
                    base | {"id": w1b, "parent_work_id": w1b},
                    base | {"id": str(u())},
                ]
            },
        )
        assert invalid.status_code == 422
        deleted = client.patch(p_url, headers=ow.hdr, json={"delete_work_ids": [w1b]})
        assert deleted.status_code == 200
        assert [x["id"] for x in deleted.json()["works"]] == [w2b]
        assert deleted.json()["relations"] == []
        w2_row = db.get_one(cm.CollabWork, UUID(w2b))
        w2_row.draft_spec = {"candidate_id": 42, "mentor_employee_id": 99}
        db.commit()
        assert _get(client, env, "owner", f"/goals/{dg}").status_code == 200
        with pytest.raises(CollabForbidden):
            queries.materialize_bot_draft(
                p_ow,
                db,
                u(),
                {},
                {
                    "goal_id": str(env.gb),
                    "ops": [{"op": "remove_work", "work_id": str(u())}],
                },
            )
        db.expire_all()
        assert db.get_one(bm.BotSession, bs.id).goal_id == dg
        assert (
            db.exec(
                select(cm.CollabCommitment).where(
                    col(cm.CollabCommitment.goal_id).in_([gid, dg])
                )
            ).all()
            == []
        )
    finally:
        for t, c in (
            (bm.BotMessage, bm.BotMessage.session_id == bs.id),
            (bm.BotSession, bm.BotSession.id == bs.id),
            (cm.CollabRelation, col(cm.CollabRelation.goal_id).in_([gid, dg])),
            (cm.CollabWork, col(cm.CollabWork.goal_id).in_([gid, dg])),
            (cm.CollabGoal, col(cm.CollabGoal.id).in_([gid, dg])),
            (AuditEvent, col(AuditEvent.target_id).in_([str(gid), str(dg)])),
            (
                om.RoleGrant,
                (om.RoleGrant.org_id == env.oid)
                & (om.RoleGrant.department_id == env.db_),
            ),
        ):
            db.exec(t.__table__.delete().where(c))  # type: ignore[attr-defined]
        db.commit()


def test_grouped_draft_lists_new_plan_in_either_order() -> None:
    p = Principal(ActorKind.USER, u(), u(), u(), True, frozenset())
    old, ts = {"goal_id": str(u()), "ops": []}, datetime(2026, 12, 7, tzinfo=UTC)
    w = {
        "op": "add_work",
        "work": {
            "work_id": str(u()),
            "title": "W",
            "window_start": W1.isoformat(),
            "window_end": W1_E.isoformat(),
        },
    }
    new = {
        "new_goal": {
            "title": "New plan",
            "target_start": W1.isoformat(),
            "target_end": W1_E.isoformat(),
        },
        "ops": [w],
    }
    for members in ([old, new], [new, old]):
        row = queries._bot_draft_summary(p, {}, u(), u(), ts, {"members": members})
        assert row is not None and (
            row.title,
            row.stage_count,
            row.draft_is_group,
        ) == ("New plan", 1, True)


def test_materialize_does_not_consume_mixed_patch_group(env: _Env, db: Session) -> None:
    from fastapi import HTTPException

    ow = env.refs["owner"]
    p = Principal(ActorKind.USER, env.oid, ow.uid, ow.eid, False, frozenset({env.da}))
    old = {
        "goal_id": str(env.gid),
        "ops": [{"op": "remove_work", "work_id": str(env.w1)}],
    }
    start, end = W1.isoformat(), W1_E.isoformat()
    new = {
        "new_goal": {"title": "New plan", "target_start": start, "target_end": end},
        "ops": [
            {
                "op": "add_work",
                "work": {
                    "work_id": str(u()),
                    "goal_id": "new",
                    "title": "New work",
                    "deliverable": "",
                    "window_start": start,
                    "window_end": end,
                },
            }
        ],
    }
    from uuid import NAMESPACE_URL, uuid5

    try:
        with pytest.raises(HTTPException) as exc:
            queries.materialize_bot_draft(p, db, u(), {}, {"members": [old, new]})
        assert exc.value.status_code == 422
        card_id = u()
        group_id = uuid5(NAMESPACE_URL, f"orgpace-draft-card-group:{env.oid}:{card_id}")
        for gid in (env.gid, env.gsub):
            db.add(
                cm.CollabPatch(
                    org_id=env.oid,
                    goal_id=gid,
                    patch_group_id=group_id,
                    proposed_by_user_id=ow.uid,
                    kind=cm.PatchKind.PROPOSE,
                    status=cm.PatchStatus.COMMITTED,
                )
            )
        db.flush()
        with pytest.raises(HTTPException) as exc2:
            queries.materialize_bot_draft(p, db, card_id, {}, {"members": [old, new]})
        assert exc2.value.status_code == 422
    finally:
        db.rollback()


def test_legacy_published_plan_cannot_delete_a_commitment_as_draft(
    env: _Env, db: Session
) -> None:
    from fastapi import HTTPException

    goal = db.get_one(cm.CollabGoal, env.gid)
    cc = db.exec(
        select(cm.CollabCommitment).where(
            cm.CollabCommitment.org_id == env.oid,
            cm.CollabCommitment.work_id == env.w1,
            cm.CollabCommitment.status == cm.CommitmentStatus.ACTIVE,
        )
    ).first()
    assert cc is not None
    ow = env.refs["owner"]
    p = Principal(ActorKind.USER, env.oid, ow.uid, ow.eid, False, frozenset({env.da}))
    try:
        goal.status = cm.GoalStatus.DRAFT
        source = cm.CollabPatch(
            org_id=env.oid,
            goal_id=goal.id,
            proposed_by_user_id=ow.uid,
            kind=cm.PatchKind.PROPOSE,
            status=cm.PatchStatus.COMMITTED,
        )
        db.add(source)
        db.flush()
        cc.source_patch_id = source.id
        db.flush()
        with pytest.raises(HTTPException) as exc:
            queries.update_goal(
                p, db, env.gid, queries.GoalPatchInput(delete_work_ids=[env.w1])
            )
        assert exc.value.status_code == 409
        assert db.get(cm.CollabCommitment, cc.id) is not None
    finally:
        db.rollback()


def test_materialized_draft_inherits_source_scope_shrink(
    env: _Env, client: TestClient, db: Session
) -> None:
    from app.domains.bot import models as bm
    from app.domains.bot import store as bot_store

    ow, cid, wid = env.refs["owner"], u(), str(u())
    p_ow = Principal(
        ActorKind.USER, env.oid, ow.uid, ow.eid, False, frozenset({env.da})
    )
    _set_mode(db, env.oid, enabled=True, vis="open")
    bs = bot_store.create_session(db, p_ow)
    dt = {"window_start": W1.isoformat(), "window_end": W1_E.isoformat()}
    w_op = {
        "op": "add_work",
        "work": dt
        | {"work_id": wid, "goal_id": "new", "title": "W", "deliverable": "D"},
    }
    r_op = {
        "op": "add_relation",
        "relation": {
            "relation_id": str(u()),
            "relation_type": "person_collaboration",
            "source_id": str(env.refs["emp_a"].eid),
            "target_id": str(env.refs["emp_b1"].eid),
            "kind": "handoff",
            "work_id": wid,
        },
    }
    dpl = {
        "new_goal": {
            "title": "SB",
            "target_start": W1.isoformat(),
            "target_end": W1_E.isoformat(),
            "context_department_id": str(env.da),
        },
        "ops": [w_op, r_op],
    }
    crd = {
        "type": "capacity_card",
        "kind": "collab_patch",
        "card_id": str(cid),
        "arguments": dpl,
    }
    bot_store.append_message(
        db,
        bs,
        "assistant",
        {
            "messages": [crd],
            "collab_draft_payloads": {str(cid): dpl},
            "scope": bot_store.session_scope(db, p_ow),
        },
    )
    db.commit()
    dg = queries.bot_draft_goal_id(env.oid, cid)
    ea_row = db.get_one(om.Employee, env.refs["emp_a"].eid)
    try:
        assert (
            client.post(
                f"{env.url}/draft-cards/{cid}/materialize", headers=ow.hdr
            ).status_code
            == 200
        )
        assert _get(client, env, "owner", f"/goals/{dg}").status_code == 200
        _set_mode(db, env.oid, enabled=True, vis="department_scoped")
        assert str(dg) not in {
            x["id"] for x in _get(client, env, "owner", "/goals").json()
        }
        assert _get(client, env, "owner", f"/goals/{dg}").status_code == 403
        _set_mode(db, env.oid, enabled=True, vis="open")
        ea_row.employment_status = om.EmploymentStatus.INACTIVE
        db.add(ea_row)
        db.commit()
        assert str(dg) not in {
            x["id"] for x in _get(client, env, "owner", "/goals").json()
        }
        assert _get(client, env, "owner", f"/goals/{dg}").status_code == 403
        goal_obj = db.get_one(cm.CollabGoal, dg)
        emps_m, u_m = queries._people(db, env.oid)
        for scope_k in ("collab_read_employee_ids", "read_employee_ids"):
            g_one = goal_obj.model_copy(
                update={"draft_source_scope": {scope_k: [str(ea_row.id)]}}
            )
            assert (
                queries._can_access_draft_goal(
                    p_ow, g_one, queries.cp.VisibilityMode.OPEN, emps_m, u_m
                )
                is False
            )
    finally:
        ea_row.employment_status = om.EmploymentStatus.ACTIVE
        db.add(ea_row)
        _set_mode(db, env.oid, enabled=True, vis="department_scoped")
        for t, c in (
            (bm.BotMessage, bm.BotMessage.session_id == bs.id),
            (bm.BotSession, bm.BotSession.id == bs.id),
            (cm.CollabWork, cm.CollabWork.goal_id == dg),
            (cm.CollabGoal, cm.CollabGoal.id == dg),
            (AuditEvent, AuditEvent.target_id == str(dg)),
        ):
            db.exec(t.__table__.delete().where(c))  # type: ignore[attr-defined]
        db.commit()


def test_binding_does_not_report_session_still_linked_to_other_plan(
    env: _Env, db: Session
) -> None:
    from app.domains.bot import models as bm
    from app.domains.bot import store as bot_store

    ow = env.refs["owner"]
    p = Principal(ActorKind.USER, env.oid, ow.uid, ow.eid, False, frozenset({env.da}))
    bs = bot_store.create_session(db, p)
    c1, c2 = u(), u()
    g1, g2 = u(), u()
    for gid in (g1, g2):
        db.add(
            cm.CollabGoal(
                id=gid,
                org_id=env.oid,
                title=f"G-{gid.hex[:4]}",
                target_start=W1,
                target_end=W1_E,
                owner_user_id=ow.uid,
            )
        )
    db.flush()
    scp = bot_store.session_scope(db, p)
    bot_store.append_message(
        db,
        bs,
        "assistant",
        {
            "messages": [
                {"type": "capacity_card", "kind": "collab_patch", "card_id": str(c1)},
                {"type": "capacity_card", "kind": "collab_patch", "card_id": str(c2)},
            ],
            "collab_draft_payloads": {str(c1): {}, str(c2): {}},
            "scope": scp,
        },
    )
    db.commit()
    try:
        assert bot_store.bind_session_goal(db, p, c1, g1) == bs.id
        assert bot_store.bind_session_goal(db, p, c1, g1) == bs.id
        assert bot_store.bind_session_goal(db, p, c2, g2) is None
        db.commit()
        db.expire_all()
        assert db.get_one(bm.BotSession, bs.id).goal_id == g1
    finally:
        for t, c in (
            (bm.BotMessage, bm.BotMessage.session_id == bs.id),
            (bm.BotSession, bm.BotSession.id == bs.id),
            (cm.CollabGoal, col(cm.CollabGoal.id).in_([g1, g2])),
        ):
            db.exec(t.__table__.delete().where(c))  # type: ignore[attr-defined]
        db.commit()


def test_plan_scope_visibility_matrix(
    env: _Env, client: TestClient, db: Session
) -> None:
    CS = cap.CapacitySetting
    oid = env.oid
    row = db.exec(select(CS).where(CS.org_id == oid)).one()
    prev = (row.visibility_mode, row.approval_mode)
    gg = lambda r, p="/goals", **kw: _get(client, env, r, p, **kw)  # noqa: E731
    ps = lambda r: {UUID(x["id"]) for x in gg(r, plan_scope=True).json()}  # noqa: E731
    st = lambda r, g: gg(r, f"/goals/{g}", plan_scope=True).status_code  # noqa: E731
    try:
        for vis in ("department_scoped", "open"):
            _set_mode(db, oid, enabled=True, vis=vis)
            assert {UUID(x["id"]) for x in gg("emp_a").json()} >= {
                env.gid,
                env.gsub,
                env.gb,
            }
            assert ps("emp_a") == {env.gid} and (
                st("emp_a", env.gid),
                st("emp_a", env.gsub),
                st("emp_a", env.gb),
            ) == (200, 403, 403)
            assert ps("owner") == {env.gid, env.gsub} and st("owner", env.gb) == 403
            assert ps("emp_b1") == {env.gid, env.gb} and ps("admin") >= {
                env.gid,
                env.gsub,
                env.gb,
            }
    finally:
        row = db.exec(select(CS).where(CS.org_id == oid)).one()
        row.visibility_mode, row.approval_mode = prev
        db.add(row)
        db.commit()


def test_pending_approver_count_and_batch_graph_load(
    env: _Env, client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    G, W, P, PA = cm.CollabGoal, cm.CollabWork, cm.CollabPatch, cm.CollabPatchApproval
    CS, WK = cap.CapacitySetting, cap.CapacityWeek
    pg, pw, pids, oid = u(), u(), list[UUID](), env.oid
    ea, es = env.refs["emp_a"].eid, env.refs["emp_asub"].eid
    cs = lambda: db.exec(select(CS).where(CS.org_id == oid)).one()  # noqa: E731
    row = cs()
    prev = (row.visibility_mode, row.approval_mode)
    gg = lambda r, p="/goals", **kw: _get(client, env, r, p, **kw)  # noqa: E731
    st = lambda r, g: gg(r, f"/goals/{g}", plan_scope=True).status_code  # noqa: E731
    cnt = lambda x: (x["pending_approval_count"], x["pending_approver_count"])  # noqa: E731
    one = lambda r: next(x for x in gg(r, plan_scope=True).json() if x["id"] == str(pg))  # noqa: E731
    try:
        row = cs()
        row.visibility_mode = cap.VisibilityMode.OPEN
        row.approval_mode = cap.ApprovalMode.DIRECT_CONSENT
        db.add(row)
        au, ou = env.refs["admin"].uid, env.refs["owner"].uid
        for e in (ea, es):
            db.add(
                WK(
                    org_id=oid,
                    employee_id=e,
                    week_start=W1,
                    other_percent=10,
                    confirmed_by_user_id=au,
                )
            )
        db.add(
            G(
                id=pg,
                org_id=oid,
                title="p",
                target_start=W1,
                target_end=W1_E,
                status=cm.GoalStatus.DRAFT,
                owner_user_id=ou,
            )
        )
        db.flush()
        db.add(
            W(
                id=pw,
                org_id=oid,
                goal_id=pg,
                title="w",
                window_start=W1,
                window_end=W1_E,
            )
        )
        db.commit()

        def reject_graph_load(*_a: Any, **_kw: Any) -> Any:
            raise AssertionError("No unnecessary graph load")

        with monkeypatch.context() as mp:
            mp.setattr(commit_gate, "_load_graph_multi", reject_graph_load)
            assert cnt(gg("owner", f"/goals/{pg}", plan_scope=True).json()) == (0, 0)

        pr = _post(
            client,
            env,
            "owner",
            "/patches",
            {
                "goal_id": str(pg),
                "kind": "propose",
                "note": "two",
                "ops": [
                    {
                        "op": "upsert_commitment",
                        "commitment": {
                            "commitment_id": str(u()),
                            "person_id": str(e),
                            "work_id": str(pw),
                            "allocation_percent": 20,
                            "start_date": W1.isoformat(),
                            "end_date": W1_E.isoformat(),
                            "role_in_work": "execution",
                        },
                    }
                    for e in (ea, es)
                ],
            },
        )
        assert pr.status_code == 201, pr.text
        pid = UUID(pr.json()["id"])
        pids.append(pid)

        def _count_load(fn: Any) -> Any:
            calls = [0]

            def wrap(*a: Any, **kw: Any) -> Any:
                calls[0] += 1
                return fn(*a, **kw)

            return calls, wrap

        with monkeypatch.context() as mp:
            mp.setattr(commit_gate, "_load_graph_multi", reject_graph_load)
            res = gg("owner")
            assert res.status_code == 200
            g_un = next(x for x in res.json() if x["id"] == str(pg))
            assert (g_un["pending_approval_count"], g_un["pending_approver_count"]) == (
                1,
                0,
            )

        orig_load = commit_gate._load_graph_multi
        c1, wrap1 = _count_load(orig_load)
        with monkeypatch.context() as mp:
            mp.setattr(commit_gate, "_load_graph_multi", wrap1)
            for role in ("owner", "admin"):
                assert cnt(one(role)) == (1, 2)
            assert st("emp_b1", pg) == 403 and cnt(
                gg("owner", f"/goals/{pg}", plan_scope=True).json()
            ) == (1, 2)
            assert c1 == [3]

        pg_row = db.get_one(G, pg)
        pg_row.status = cm.GoalStatus.ACTIVE
        db.add(pg_row)
        db.commit()
        assert (
            st("emp_a", pg) == 200
            and st("emp_b1", pg) == 403
            and cnt(one("emp_a")) == (1, 2)
        )
        assert (
            _post(
                client, env, "emp_a", f"/patches/{pid}/decide", {"decision": "approved"}
            ).status_code
            == 200
        )
        assert cnt(one("owner")) == (1, 1) and cnt(
            gg("owner", f"/goals/{pg}", plan_scope=True).json()
        ) == (1, 1)

        for idx in range(4):
            w_op = {
                "op": "add_work",
                "work": {
                    "work_id": str(u()),
                    "goal_id": str(pg),
                    "title": f"extra-{idx}",
                    "deliverable": f"d-{idx}",
                    "window_start": W1.isoformat(),
                    "window_end": W1_E.isoformat(),
                    "work_kind": "execution",
                },
            }
            ep = _post(
                client,
                env,
                "emp_asub",
                "/patches",
                {
                    "goal_id": str(pg),
                    "kind": "propose",
                    "note": f"n{idx}",
                    "ops": [w_op],
                },
            )
            assert ep.status_code == 201, ep.text
            pids.append(UUID(ep.json()["id"]))
        c5, wrap5 = _count_load(orig_load)
        with monkeypatch.context() as mp:
            mp.setattr(commit_gate, "_load_graph_multi", wrap5)
            assert cnt(one("owner")) == (5, 2) and c5 == [1]
    finally:
        db.rollback()
        row = cs()
        row.visibility_mode, row.approval_mode = prev
        db.add(row)
        wk_c = (
            (WK.org_id == oid)
            & (WK.week_start == W1)
            & col(WK.employee_id).in_([ea, es])
        )
        qs = (
            [(PA, col(PA.patch_id).in_(pids)), (P, col(P.id).in_(pids))] if pids else []
        )
        for tbl, cond in [*qs, (W, W.goal_id == pg), (G, G.id == pg), (WK, wk_c)]:
            db.exec(tbl.__table__.delete().where(cond))  # type: ignore[attr-defined]
        db.commit()


def test_plan_candidates_available_pool_and_mentoring(
    client: TestClient, db: Session, env: _Env
) -> None:
    """Verify C1-C5: cross-dept redaction, no-profile rank, unknown load, sprint/over-100, and default mentoring."""
    from app.domains.evidence import models as em
    from app.domains.profile import models as pm

    def cs() -> cap.CapacitySetting:
        return db.exec(
            select(cap.CapacitySetting).where(cap.CapacitySetting.org_id == env.oid)
        ).one()

    prev = (cs().visibility_mode, cs().approval_mode)
    W3, W3_E = date(2026, 12, 21), date(2026, 12, 25)
    oid = env.oid
    ea, es, eb1, eb2 = (
        env.refs[k].eid for k in ("emp_a", "emp_asub", "emp_b1", "emp_b2")
    )
    PV, EV = pm.ProfileVersion, em.Evidence
    CS_M, CD_M = capm.CapabilitySchemaVersion, capm.CapabilityDefinition
    WK, CF = cap.CapacityWeek, cap.CapacityWeekForecast
    G, W, CC = cm.CollabGoal, cm.CollabWork, cm.CollabCommitment
    pg, st_id, wk_id, sec_gid, sec_wid, cd_id, ev_id, pv_b1, pv_a = (
        u() for _ in range(9)
    )
    act_st = capm.SchemaStatus.ACTIVE
    sv_row = db.exec(
        select(CS_M).where(CS_M.org_id == oid, CS_M.status == act_st)
    ).first()
    created_sv, sv_id = sv_row is None, (u() if sv_row is None else sv_row.id)
    created_cmts: list[UUID] = []
    try:
        now_t = datetime.now(UTC)
        if created_sv:
            db.add(
                CS_M(
                    id=sv_id, org_id=oid, version=99, status=act_st, activated_at=now_t
                )
            )
            db.flush()
        rub = {"levels": [{"key": k} for k in ("junior", "mid", "senior")]}
        cd_kw = {"schema_version_id": sv_id, "key": "be_plan", "level_rubric": rub}
        db.add(CD_M(id=cd_id, org_id=oid, name="后端开发", **cd_kw))
        ev_kw: dict[str, Any] = {
            "org_id": oid,
            "subject_employee_id": eb1,
            "kind": em.EvidenceKind.WORK_RECORD,
            "source": "jira",
            "occurred_at": now_t,
            "visibility": em.Visibility.RESTRICTED,
            "provenance": {},
            "status": em.EvidenceStatus.ACTIVE,
        }
        ev_t, ev_c = "秘密跨部门任务明细", {"note": "秘密经理私有备注"}
        db.add(
            EV(
                id=ev_id,
                source_ref=f"r-{ev_id.hex[:8]}",
                title=ev_t,
                content=ev_c,
                content_hash=ev_id.hex,
                **ev_kw,
            )
        )
        db.flush()
        for pv_id, eid, lvl, st_c, evs in (
            (pv_b1, eb1, "senior", "confirmed", [{"id": str(ev_id)}]),
            (pv_a, ea, "junior", "tentative", []),
        ):
            cl = {
                "id": str(u()),
                "capability_definition_id": str(cd_id),
                "level": lvl,
                "assessment_status": st_c,
                "evidence": evs,
            }
            db.add(
                PV(
                    id=pv_id,
                    org_id=oid,
                    subject_employee_id=eid,
                    revision=99,
                    schema_version_id=sv_id,
                    published_at=now_t,
                    published_by={},
                    snapshot={"claims": [cl]},
                )
            )
        for gid, ttl, ts, st_g, ok in (
            (sec_gid, "秘密跨部门项目", W1, cm.GoalStatus.ACTIVE, "emp_b1"),
            (pg, "画布候选验证计划", W2, cm.GoalStatus.DRAFT, "owner"),
        ):
            db.add(
                G(
                    id=gid,
                    org_id=oid,
                    title=ttl,
                    target_start=ts,
                    target_end=W3_E,
                    status=st_g,
                    owner_user_id=env.refs[ok].uid,
                )
            )
        db.flush()
        for wid, gid, ttl, wend, pct, kw in (
            (sec_wid, sec_gid, "秘密跨部门核心任务", W2_E, 20, {}),
            (st_id, pg, "阶段1", W2_E, None, {"is_stage": True, "stage_goal": "验证"}),
        ):
            db.add(
                W(
                    id=wid,
                    org_id=oid,
                    goal_id=gid,
                    title=ttl,
                    window_start=W2,
                    window_end=wend,
                    allocation_percent=pct,
                    **kw,
                )
            )
        db.flush()
        c_sec = u()
        created_cmts.append(c_sec)
        db.add(
            CC(
                id=c_sec,
                org_id=oid,
                goal_id=sec_gid,
                work_id=sec_wid,
                employee_id=eb1,
                allocation_percent=20,
                start_date=W2,
                end_date=W2_E,
            )
        )
        for emp_id, ws, pct in (
            (eb1, W2, 70),
            (ea, W2, 30),
            (es, W2, 0),
            (eb1, W3, 0),
            (ea, W3, 0),
        ):
            wk_r = {"org_id": oid, "employee_id": emp_id, "week_start": ws}
            db.add(
                WK(
                    other_percent=pct,
                    confirmed_by_user_id=env.refs["admin"].uid,
                    **wk_r,
                )
            )
        req_c = [{"key": "be_plan", "minimum_level": "mid", "required": True}]
        w_kw: dict[str, Any] = {
            "parent_work_id": st_id,
            "required_capabilities": req_c,
            "draft_spec": {"candidate_id": str(eb2)},
        }
        db.add(
            W(
                id=wk_id,
                org_id=oid,
                goal_id=pg,
                title="接口开发",
                window_start=W2,
                window_end=W2_E,
                allocation_percent=40,
                **w_kw,
            )
        )
        db.commit()

        _set_mode(db, oid, enabled=True, vis="department_scoped")
        c_url = f"/goals/{pg}/works/{wk_id}/candidates"
        sc_res = _get(client, env, "owner", c_url)
        assert sc_res.status_code == 200
        assert {c["employee_id"] for c in sc_res.json()["candidates"]}.isdisjoint(
            {str(eb1), str(eb2)}
        )
        assert _get(client, env, "emp_a", c_url).status_code == 403
        assert (
            _get(client, env, "foreign", f"/goals/{pg}/available-people").status_code
            == 404
        )

        # C1 + C2 + C3 + C4 under open mode
        _set_mode(db, oid, enabled=True, vis="open")

        def gc(w: str, **kw: Any) -> Any:
            return _get(client, env, w, c_url, **kw)

        def cand_of(w: str, e: UUID, **kw: Any) -> Any:
            return next(
                c
                for c in gc(w, **kw).json()["candidates"]
                if c["employee_id"] == str(e)
            )

        def pg_patch(js: Any) -> Any:
            return client.patch(
                f"{env.url}/goals/{pg}", headers=env.refs["owner"].hdr, json=js
            )

        cand_res = gc("owner")
        assert cand_res.status_code == 200
        for sec in (
            "秘密跨部门项目",
            "秘密跨部门任务明细",
            "秘密跨部门核心任务",
            "秘密经理私有备注",
        ):
            assert sec not in cand_res.text
        cands = cand_res.json()["candidates"]
        by_id = {c["employee_id"]: c for c in cands}
        assert len(cand_res.json()["recommended"]) <= 3
        b1o = by_id[str(eb1)]
        assert (
            b1o["cross_department"] is True
            and b1o["approver_manager_name"] == "管理员甲"
            and b1o["blocked_over_100"] is True
        )
        assert (
            b1o["baseline_load_percent"],
            b1o["projected_load_percent"],
            b1o["regular_cap_percent"],
            b1o["elastic_cap_percent"],
            b1o["capability_level"],
            b1o["evidence_count"],
            b1o["department_name"],
        ) == (None, None, None, None, None, 0, None)
        adm_b1 = cand_of("admin", eb1)
        assert (
            adm_b1["baseline_load_percent"],
            adm_b1["projected_load_percent"],
            adm_b1["regular_cap_percent"],
            adm_b1["elastic_cap_percent"],
            adm_b1["capability_status"],
            adm_b1["evidence_count"],
        ) == (90, 130, 70, 100, "confirmed", 1)
        assert (
            by_id[str(es)]["no_recent_record"] is True
            and "没有近期记录（不等于不会）" in by_id[str(es)]["reason_summary"]
        )
        assert (
            by_id[str(eb2)]["availability_unknown"] is True
            and "忙闲未知" in by_id[str(eb2)]["reason_summary"]
        )
        ids_order = [c["employee_id"] for c in cands]
        assert (
            ids_order[0] != str(es)
            and ids_order.index(str(ea)) < ids_order.index(str(es))
            and ids_order.index(str(eb1)) < ids_order.index(str(es))
        )

        b1_sp = cand_of("admin", eb1, allocation_percent=10)
        assert (
            b1_sp["projected_load_percent"],
            b1_sp["blocked_over_100"],
            b1_sp["needs_sprint_quota"],
        ) == (100, False, True)
        b1_w3 = cand_of(
            "admin", eb1, window_start=W3.isoformat(), window_end=W3_E.isoformat()
        )
        assert (
            b1_w3["baseline_load_percent"],
            b1_w3["projected_load_percent"],
            b1_w3["blocked_over_100"],
        ) == (0, 40, False)

        # Reviewer R2/R3 #7: >180d expired evidence stays ranked before unprofiled even when blocked (W2), never in recommended
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(queries, "utc_now", lambda: now_t + timedelta(days=181))
            data = gc(
                "admin", window_start=W3.isoformat(), window_end=W3_E.isoformat()
            ).json()
            w2 = gc(
                "admin", window_start=W2.isoformat(), window_end=W2_E.isoformat()
            ).json()
        old = next(c for c in data["candidates"] if c["employee_id"] == str(eb1))
        assert (
            old["no_recent_record"] is True and old["capability_status"] == "confirmed"
        )
        assert str(eb1) not in {c["employee_id"] for c in data["recommended"]}
        ids_w2 = [c["employee_id"] for c in w2["candidates"]]
        assert ids_w2.index(str(eb1)) < ids_w2.index(str(es))
        assert str(eb1) not in {c["employee_id"] for c in w2["recommended"]}

        pool_res = _get(
            client,
            env,
            "owner",
            f"/goals/{pg}/available-people",
            window_start=W2.isoformat(),
            window_end=W2_E.isoformat(),
        )
        assert pool_res.status_code == 200
        pool_ids = {p["employee_id"] for p in pool_res.json()["people"]}
        assert str(eb2) not in pool_ids and str(ea) in pool_ids and str(es) in pool_ids
        assert (
            pool_res.json()["work_assessments"][str(wk_id)]["availability_unknown"]
            is True
        )

        c_b2 = u()
        created_cmts.append(c_b2)
        db.add(
            CC(
                id=c_b2,
                org_id=oid,
                goal_id=sec_gid,
                work_id=sec_wid,
                employee_id=eb2,
                allocation_percent=80,
                start_date=W2,
                end_date=W2_E,
            )
        )
        db.commit()
        b2_ov = cand_of("owner", eb2)
        assert (
            b2_ov["availability_unknown"] is True
            and b2_ov["blocked_over_100"] is True
            and b2_ov["overload_reason"]
        )

        w_body = {
            "id": str(wk_id),
            "parent_work_id": str(st_id),
            "title": "接口开发",
            "window_start": W3.isoformat(),
            "window_end": W3_E.isoformat(),
            "allocation_percent": 40,
        }
        m_on = pg_patch(
            {
                "expected_revision": 1,
                "upsert_works": [w_body | {"draft_spec": {"candidate_id": str(ea)}}],
            }
        )
        assert m_on.status_code == 200
        ds_on = next(
            x["draft_spec"] for x in m_on.json()["works"] if x["id"] == str(wk_id)
        )
        assert (
            ds_on["mentor_employee_id"],
            ds_on["mentor_days_per_week"],
            ds_on["mentor_checked"],
        ) == (str(eb1), 0.5, True)
        assert (
            pg_patch({"expected_revision": 1, "title": "过期修订"}).status_code == 409
        )
        m_off = pg_patch(
            {
                "upsert_works": [
                    w_body
                    | {"draft_spec": {"candidate_id": str(ea), "mentor_checked": False}}
                ]
            }
        )
        assert m_off.status_code == 200
        ds_off = next(
            x["draft_spec"] for x in m_off.json()["works"] if x["id"] == str(wk_id)
        )
        assert "mentor_employee_id" not in ds_off and ds_off["mentor_checked"] is False
        row = cs()
        row.approval_mode = cap.ApprovalMode.DIRECT_CONSENT
        db.add(row)
        db.commit()
        dc_b1 = cand_of("owner", eb1)
        assert (
            dc_b1["requires_manager_approval"] is False
            and "同意" not in dc_b1["reason_summary"]
        )
        # Reviewer R2 #3: multi-role on same work sums load per (employee, week)
        review = {
            "employee_id": str(ea),
            "role_in_work": "reviewer",
            "allocation_percent": 40,
            "start_date": W2.isoformat(),
            "end_date": W2_E.isoformat(),
        }
        work_body = {
            "id": str(wk_id),
            "parent_work_id": str(st_id),
            "title": "接口开发",
            "window_start": W2.isoformat(),
            "window_end": W2_E.isoformat(),
            "allocation_percent": 40,
            "draft_spec": {"candidate_id": str(ea), "assignments": [review]},
        }
        assert pg_patch({"upsert_works": [work_body]}).status_code == 200
        r_multi = _get(client, env, "owner", f"/goals/{pg}/available-people")
        a_multi = r_multi.json()["work_assessments"][str(wk_id)]
        assert (
            a_multi["projected_load_percent"] == 110
            and a_multi["blocked_over_100"] is True
        )
        # Reviewer R3 #2 atomic undo: delete materialized stage while preserving root + nested child work
        mat_s, ch_id = u(), u()
        db.add(
            W(
                id=ch_id,
                org_id=oid,
                goal_id=pg,
                parent_work_id=wk_id,
                title="嵌套子工作",
                window_start=W2,
                window_end=W2_E,
                allocation_percent=20,
            )
        )
        db.commit()
        w_root = {
            "id": str(wk_id),
            "title": "接口开发",
            "window_start": W2.isoformat(),
            "window_end": W2_E.isoformat(),
            "allocation_percent": 40,
        }
        assert (
            pg_patch(
                {
                    "upsert_stages": [
                        {
                            "id": str(mat_s),
                            "title": "物化阶段",
                            "stage_goal": "",
                            "window_start": W2.isoformat(),
                            "window_end": W2_E.isoformat(),
                            "sort_order": 1,
                        }
                    ],
                    "upsert_works": [w_root | {"parent_work_id": str(mat_s)}],
                }
            ).status_code
            == 200
        )
        undo_res = pg_patch(
            {
                "delete_stage_ids": [str(mat_s)],
                "upsert_works": [w_root | {"parent_work_id": None}],
            }
        )
        assert undo_res.status_code == 200
        rj = undo_res.json()
        assert str(mat_s) not in {s["id"] for s in rj["stages"]}
        rw_map = {w["id"]: w["parent_work_id"] for w in rj["works"]}
        assert rw_map[str(wk_id)] is None and rw_map[str(ch_id)] == str(wk_id)
    finally:
        db.rollback()
        row = cs()
        row.visibility_mode, row.approval_mode = prev
        db.add(row)
        eids = [ea, es, eb1, eb2]
        wk_cond = (
            (WK.org_id == oid)
            & col(WK.employee_id).in_(eids)
            & col(WK.week_start).in_([W2, W3])
        )
        dels: tuple[tuple[Any, Any], ...] = (
            (CC, col(CC.id).in_(created_cmts) if created_cmts else False),
            (W, col(W.goal_id).in_([pg, sec_gid])),
            (G, col(G.id).in_([pg, sec_gid])),
            (PV, col(PV.id).in_([pv_b1, pv_a])),
            (CD_M, CD_M.id == cd_id),
            (CS_M, CS_M.id == sv_id if created_sv else False),
            (WK, wk_cond),
            (CF, (CF.org_id == oid) & col(CF.employee_id).in_(eids)),
        )
        for tbl, cond in dels:
            if cond is not False:
                db.exec(tbl.__table__.delete().where(cond))
        db.commit()


def test_candidate_and_mentoring_invariants() -> None:
    from types import SimpleNamespace

    from app.domains import scheduling_core as sc

    f, s = date(2026, 12, 14), date(2026, 12, 21)
    eid, mid, lid, aid, bid, wid = (UUID(int=i) for i in range(101, 107))

    def kw(d: date, ld: int, c: int = 100) -> sc.WeeklyAvailability:
        return sc.WeeklyAvailability(d, c, other_percent=ld, source="confirmed")

    def assess(*w: sc.WeeklyAvailability) -> tuple[Any, ...]:
        g = sc.WorldGraph(people=(sc.PersonNode(str(eid), (), w),))
        return queries._emp_window_load(g, eid, f, s, 40, None, {})

    r0 = assess(kw(f, 90))
    assert (
        r0[0]
        and r0[7]
        and assess(kw(f, 50))[6]
        and not assess(kw(f, 50), kw(s, 0, 60))[7]
    )

    cr, mr, vr, rq = (
        sc.CapabilityRecord("writing", "senior", "confirmed", 1),
        SimpleNamespace(id=mid, display_name="M", department_id=None),
        SimpleNamespace(employee_id=None, managed_department_ids=frozenset()),
        sc.CapabilityRequirement("writing", "mid"),
    )
    for load, other_w, exp in (
        (60, None, True),
        (70, None, False),
        (50, {mid: {f: 20}}, False),
    ):
        g = sc.WorldGraph(people=(sc.PersonNode(str(mid), (cr,), (kw(f, load),)),))
        assert (
            queries._pick_mentor(
                vr, g, [rq], lid, f, f, [mr], {}, None, other_work_loads=other_w
            )
            is not None
        ) is exp  # type: ignore[arg-type]

    def row(e: UUID, p: int, wk: date) -> dict[str, Any]:
        return {
            "employee_id": str(e),
            "allocation_percent": p,
            "start_date": str(wk),
            "end_date": str(wk),
            "role_in_work": "execution",
        }

    asgs = [row(aid, 10, f), row(bid, 30, s)]
    wo: Any = SimpleNamespace(
        id=wid,
        is_stage=False,
        window_start=f,
        window_end=s,
        allocation_percent=40,
        draft_spec={"assignments": asgs},
    )
    assert queries._draft_loads_for_works([wo]) == {
        (aid, wid, f): 10,
        (bid, wid, s): 30,
    }

    undated = sc.CapabilityRecord("writing", "senior", "confirmed", 1)
    ps_undated = sc.PersonNode("p", (undated,))
    res_undated = queries._cap_eval(
        sc.WorldGraph(people=(ps_undated,)), ps_undated, [rq]
    )
    assert res_undated[1] == "confirmed" and res_undated[4] is True
    cr_old = sc.CapabilityRecord("writing", "senior", "confirmed", 1, date(2020, 1, 1))
    cr_sup = sc.CapabilityRecord("writing", "needs_support", "confirmed", 1)
    ev = queries._cap_eval(
        sc.WorldGraph(people=(sc.PersonNode("p", (cr_old,)),)),
        sc.PersonNode("p", (cr_old,)),
        [rq],
    )
    ps = sc.PersonNode("ps", (cr_sup,))
    assert (
        ev[1] == "confirmed"
        and ev[4] is True
        and queries._cap_eval(sc.WorldGraph(people=(ps,)), ps, [])[5] is True
    )


def _seed_c1(
    db: Session,
    name: str,
    gid: Any,
    d0: Any,
    d1: Any,
    st_w: list[Any],
    c_rows: list[Any],
    extra_emps: int = 0,
) -> tuple[Any, Any, Any, list[Any]]:
    oid, da = u(), u()
    db.add(om.Organization(id=oid, name=name, slug=f"n-{u().hex[:8]}"))
    db.flush()
    db.add(om.Department(id=da, org_id=oid, name="研发部"))
    db.flush()
    own = _emp(db, oid, da, "陈墨", om.Role.ORG_ADMIN)
    db.add(cap.CapacitySetting(org_id=oid, enabled=True, updated_by_user_id=own.uid))
    emps = [_emp(db, oid, da, nm) for nm in ("程野", "Alex", "林雾")[: 1 + extra_emps]]
    g = cm.CollabGoal(
        id=gid,
        org_id=oid,
        title=name,
        target_start=d0,
        target_end=d1,
        status=cm.GoalStatus.ACTIVE,
        owner_user_id=own.uid,
        context_department_id=da,
    )
    db.add(g)
    db.flush()
    CW, CC = cm.CollabWork, cm.CollabCommitment
    ws = [
        CW(
            id=wid,
            org_id=oid,
            goal_id=gid,
            is_stage=stg,
            parent_work_id=par,
            sort_order=idx,
            title=ttl,
            window_start=a,
            window_end=b,
            status=st,
            allocation_percent=pc,
        )
        for wid, stg, par, idx, ttl, a, b, st, pc in st_w
    ]
    db.add_all(ws)
    db.flush()
    cs = [
        CC(
            org_id=oid,
            goal_id=gid,
            work_id=w,
            employee_id=emps[ei].eid,
            allocation_percent=pc,
            start_date=a,
            end_date=b,
            status=st,
        )
        for w, ei, pc, a, b, st in c_rows
    ]
    db.add_all(cs)
    return oid, da, own, emps


def test_nere2536_c1_active_canvas_no_cascade_and_six_work_states(
    client: TestClient,
) -> None:
    """C1: overdue stage 1 + started stage 2 NEVER auto-shifts dates; all 6 states compute read-only."""
    today = datetime.now(UTC).date()
    d = lambda k: today + timedelta(days=k)  # noqa: E731
    s1_s, s1_e, s2_s, s2_e, s3_s, s3_e = d(-9), d(-2), d(-1), d(5), d(7), d(14)
    gid, s1, s2, s3 = u(), u(), u(), u()
    w_done, w_late, w_blk, w_ok, w_acc, w_pend, w_miss = (u() for _ in range(7))
    CS, WS = cm.CommitmentStatus, cm.WorkStatus
    oid = None
    try:
        with Session(engine) as db:
            rows = [
                (s1, True, None, 0, "阶段1", s1_s, s1_e, WS.OPEN, None),
                (s2, True, None, 1, "阶段2", s2_s, s2_e, WS.OPEN, None),
                (s3, True, None, 2, "阶段3", s3_s, s3_e, WS.OPEN, None),
                (w_done, False, s1, 0, "完成项", s1_s, s1_e, WS.IN_PROGRESS, None),
                (w_late, False, s1, 0, "后端接口", s1_s, s1_e, WS.IN_PROGRESS, 40),
                (w_ok, False, s1, 0, "前端", s1_s, d(2), WS.IN_PROGRESS, 40),
                (w_blk, False, s2, 0, "联调", s2_s, s2_e, WS.OPEN, 20),
                (w_acc, False, s3, 0, "上线", s3_s, s3_e, WS.OPEN, 20),
                (w_pend, False, s3, 0, "测试", s3_s, s3_e, WS.OPEN, 20),
                (w_miss, False, s3, 0, "验收", s3_s, s3_e, WS.OPEN, 20),
            ]
            c_r = [
                (w_done, 0, 20, s1_s, s1_e, CS.DONE),
                (w_late, 0, 40, s1_s, s1_e, CS.ACTIVE),
                (w_ok, 1, 40, s1_s, d(2), CS.ACTIVE),
                (w_blk, 1, 20, s2_s, s2_e, CS.ACTIVE),
                (w_acc, 0, 20, s3_s, s3_e, CS.ACTIVE),
            ]
            oid, _, own, emps = _seed_c1(
                db, "N2536C1", gid, s1_s, s3_e, rows, c_r, extra_emps=2
            )
            cd = {
                "commitment_id": str(u()),
                "person_id": str(emps[2].eid),
                "person_name": "林雾",
                "work_id": str(w_pend),
                "allocation_percent": 20,
                "start_date": str(s3_s),
                "end_date": str(s3_e),
                "role_in_work": "execution",
            }
            db.add(
                cm.CollabPatch(
                    org_id=oid,
                    goal_id=gid,
                    proposed_by_user_id=own.uid,
                    kind=cm.PatchKind.PROPOSE,
                    ops=[{"op": "upsert_commitment", "commitment": cd}],
                    status=cm.PatchStatus.PENDING,
                )
            )
            db.commit()
            ohdr = own.hdr

        resp = client.get(
            f"/api/v1/orgs/{oid}/collab/goals/{gid}?plan_scope=true", headers=ohdr
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["delay_days"] >= 2 and body["expected_end_date"] > str(s3_e)
        gl = client.get(
            f"/api/v1/orgs/{oid}/collab/goals?plan_scope=true", headers=ohdr
        ).json()
        li = next(g for g in gl if g["id"] == str(gid))
        assert li["progress_percent"] == body["progress_percent"] > 0
        assert li["blocked_count"] == 2 and body["blocked_count"] == 2
        st_map = {s["id"]: s for s in body["stages"]}
        assert (st_map[str(s2)]["window_start"], st_map[str(s2)]["window_end"]) == (
            str(s2_s),
            str(s2_e),
        )
        assert (st_map[str(s1)]["status"], st_map[str(s3)]["status"]) == (
            "in_progress",
            "not_started",
        )
        w_map = {w["id"]: w for w in body["works"]}
        assert {
            k: w_map[str(k)]["display_status"]
            for k in (w_done, w_late, w_blk, w_ok, w_acc, w_miss, w_pend)
        } == {
            w_done: "completed",
            w_late: "stuck",
            w_blk: "stuck",
            w_ok: "in_progress",
            w_acc: "accepted",
            w_miss: "missing_person",
            w_pend: "waiting_confirm",
        }
        assert w_map[str(w_pend)]["pending_assignees"] == ["林雾"]
        assert any(
            a["work_id"] == str(w_late) and a["next_stage_id"] == str(s2)
            for a in body["stuck_alerts"]
        )
        with Session(engine) as db:
            db_s2 = db.get_one(cm.CollabWork, s2)
            assert (db_s2.window_start, db_s2.window_end) == (s2_s, s2_e)
    finally:
        if oid is not None:
            with Session(engine) as db:
                if db.get(om.Organization, oid) is not None:
                    delete_test_organization(db, oid)
                    db.commit()


def test_empty_or_cancelled_stage_does_not_block_next(client: TestClient) -> None:
    """Blocker #5 & #8: empty/cancelled stage does not block next; EN alerts translated."""
    today = datetime.now(UTC).date()
    d = lambda k: today + timedelta(days=k)  # noqa: E731
    gid, s1, s2, s3, w_c, w_f, w_l = (u() for _ in range(7))
    CS, WS, oid = cm.CommitmentStatus, cm.WorkStatus, None
    try:
        with Session(engine) as db:
            rows = [
                (s1, True, None, 0, "S1", d(-5), d(-1), WS.OPEN, None),
                (s2, True, None, 1, "S2", d(2), d(8), WS.OPEN, None),
                (s3, True, None, 2, "S3", d(9), d(15), WS.OPEN, None),
                (w_c, False, s1, 0, "C", d(-5), d(-1), WS.CANCELLED, None),
                (w_f, False, s2, 0, "F", d(2), d(8), WS.OPEN, 20),
                (w_l, False, s3, 0, "L", d(-5), d(-1), WS.IN_PROGRESS, 20),
            ]
            c_r = [
                (w_f, 0, 20, d(2), d(8), CS.ACTIVE),
                (w_l, 0, 20, d(-5), d(-1), CS.ACTIVE),
            ]
            oid, _, own, _ = _seed_c1(db, "N2536Empty", gid, d(-5), d(15), rows, c_r)
            db.commit()
            ohdr = own.hdr

        r = client.get(
            f"/api/v1/orgs/{oid}/collab/goals/{gid}?plan_scope=true",
            headers={**ohdr, "Accept-Language": "en"},
        )
        assert r.status_code == 200
        b = r.json()
        sts, wks = {s["id"]: s for s in b["stages"]}, {w["id"]: w for w in b["works"]}
        assert (sts[str(s1)]["status"], sts[str(s1)]["progress_percent"]) == (
            "not_started",
            0,
        )
        assert (
            sts[str(s2)]["status"] == "not_started"
            and wks[str(w_f)]["display_status"] == "accepted"
        )
        assert (
            wks[str(w_c)]["display_status"] is None
            and "overdue" in wks[str(w_l)]["stuck_reason"]
        )
        assert b["stuck_alerts"] and "late" in b["stuck_alerts"][0]["message"]
    finally:
        if oid is not None:
            with Session(engine) as db:
                if db.get(om.Organization, oid) is not None:
                    delete_test_organization(db, oid)
                    db.commit()


def test_cb7_list_and_detail_stuck_parity_on_non_overdue_overlap(
    env: _Env, client: TestClient, db: Session
) -> None:
    """CB7 (NERE-2631): overlapping non-overdue prior stage marks Stage 2 stuck in both list and detail."""
    today = datetime.now(UTC).date()
    d = lambda k: today + timedelta(days=k)  # noqa: E731
    G, W = cm.CollabGoal, cm.CollabWork
    g_id, s1, s2, w1, w2 = (u() for _ in range(5))
    try:
        db.add(
            G(
                id=g_id,
                org_id=env.oid,
                title="重叠未逾期卡住验证",
                target_start=d(-2),
                target_end=d(10),
                status=cm.GoalStatus.ACTIVE,
                owner_user_id=env.refs["emp_asub"].uid,
                context_department_id=env.da_s,
            )
        )
        db.flush()
        db.add_all(
            [
                W(
                    id=s1,
                    org_id=env.oid,
                    goal_id=g_id,
                    is_stage=True,
                    stage_goal="阶段1目标",
                    sort_order=0,
                    title="阶段1",
                    window_start=d(-2),
                    window_end=d(4),
                ),
                W(
                    id=s2,
                    org_id=env.oid,
                    goal_id=g_id,
                    is_stage=True,
                    stage_goal="阶段2目标",
                    sort_order=1,
                    title="阶段2",
                    window_start=d(-1),
                    window_end=d(10),
                ),
                W(
                    id=w1,
                    org_id=env.oid,
                    goal_id=g_id,
                    parent_work_id=s1,
                    title="未完非逾期前置工作",
                    window_start=d(-2),
                    window_end=d(4),
                    allocation_percent=20,
                    status=cm.WorkStatus.IN_PROGRESS,
                ),
                W(
                    id=w2,
                    org_id=env.oid,
                    goal_id=g_id,
                    parent_work_id=s2,
                    title="阶段2等待工作",
                    window_start=d(-1),
                    window_end=d(10),
                    allocation_percent=20,
                    status=cm.WorkStatus.OPEN,
                ),
            ]
        )
        db.commit()
        ow_list = {x["id"]: x for x in _get(client, env, "owner", "/goals").json()}[
            str(g_id)
        ]
        ow_det = _get(client, env, "owner", f"/goals/{g_id}").json()
        assert ow_list["blocked_count"] == 1 and ow_det["blocked_count"] == 1
        assert len(ow_det["stages"]) == 2 and len(ow_det["stuck_alerts"]) == 1
    finally:
        db.exec(W.__table__.delete().where(W.goal_id == g_id))  # type: ignore[attr-defined]
        db.exec(G.__table__.delete().where(G.id == g_id))  # type: ignore[attr-defined]
        db.commit()


def test_cb8_mentor_overload_peak_visible_and_redacted(
    env: _Env, client: TestClient, db: Session
) -> None:
    """CB8 (NERE-2631): visible mentor overload reports 110% peak; cross-dept mentor peak redacts to None."""
    G, W, WK = cm.CollabGoal, cm.CollabWork, cap.CapacityWeek
    g_draft, w_ov, w_ov2 = (u() for _ in range(3))
    ea, es, ow, eb1 = (
        env.refs["emp_a"].eid,
        env.refs["emp_asub"].eid,
        env.refs["owner"].eid,
        env.refs["emp_b1"].eid,
    )
    w3_s, w3_e = W2 + timedelta(days=7), W2_E + timedelta(days=7)
    try:
        db.add(
            G(
                id=g_draft,
                org_id=env.oid,
                title="带教超载草稿",
                target_start=w3_s,
                target_end=w3_e,
                status=cm.GoalStatus.DRAFT,
                owner_user_id=env.refs["owner"].uid,
            )
        )
        db.flush()
        for eid, pct in ((ea, 0), (ow, 0), (es, 100), (eb1, 100)):
            db.add(
                WK(
                    org_id=env.oid,
                    employee_id=eid,
                    week_start=w3_s,
                    other_percent=pct,
                    confirmed_by_user_id=env.refs["admin"].uid,
                )
            )
        db.add_all(
            [
                W(
                    id=w_ov,
                    org_id=env.oid,
                    goal_id=g_draft,
                    title="带教超载可见",
                    window_start=w3_s,
                    window_end=w3_e,
                    allocation_percent=40,
                    draft_spec={
                        "candidate_id": str(ea),
                        "mentor_employee_id": str(es),
                        "mentor_checked": True,
                    },
                ),
                W(
                    id=w_ov2,
                    org_id=env.oid,
                    goal_id=g_draft,
                    title="带教超载脱敏",
                    window_start=w3_s,
                    window_end=w3_e,
                    allocation_percent=40,
                    draft_spec={
                        "candidate_id": str(ow),
                        "mentor_employee_id": str(eb1),
                        "mentor_checked": True,
                    },
                ),
            ]
        )
        db.commit()
        _set_mode(db, env.oid, enabled=True, vis="open")
        av = _get(
            client,
            env,
            "owner",
            f"/goals/{g_draft}/available-people",
            window_start=w3_s.isoformat(),
            window_end=w3_e.isoformat(),
        ).json()["work_assessments"]
        wa_vis, wa_red = av[str(w_ov)], av[str(w_ov2)]
        assert (
            wa_vis["blocked_over_100"] is True
            and wa_vis["projected_load_percent"] == 40
            and wa_vis["participant_peak_load_percent"] == 110
        )
        assert (
            wa_red["blocked_over_100"] is True
            and wa_red["projected_load_percent"] == 40
            and wa_red["participant_peak_load_percent"] is None
        )
        # Mixed case: main executor also overloaded (110%) alongside redacted overloaded mentor -> peak stays None
        main = db.exec(
            select(WK).where(
                WK.org_id == env.oid, WK.employee_id == ow, WK.week_start == w3_s
            )
        ).one()
        main.other_percent = 70
        db.add(main)
        db.commit()
        mixed = _get(
            client,
            env,
            "owner",
            f"/goals/{g_draft}/available-people",
            window_start=w3_s.isoformat(),
            window_end=w3_e.isoformat(),
        ).json()["work_assessments"][str(w_ov2)]
        assert (
            mixed["blocked_over_100"] is True
            and mixed["projected_load_percent"] == 110
            and mixed["participant_peak_load_percent"] is None
        )
    finally:
        _set_mode(db, env.oid, enabled=True, vis="department_scoped")
        db.exec(
            WK.__table__.delete().where(
                WK.org_id == env.oid,
                WK.week_start == w3_s,
                col(WK.employee_id).in_([ea, ow, es, eb1]),
            )
        )  # type: ignore[attr-defined]
        db.exec(W.__table__.delete().where(W.goal_id == g_draft))  # type: ignore[attr-defined]
        db.exec(G.__table__.delete().where(G.id == g_draft))  # type: ignore[attr-defined]
        db.commit()


def test_cb10_default_goal_queries_enforce_principal_scope_and_e8(
    env: _Env, client: TestClient, db: Session
) -> None:
    """CB10 (NERE-2631): default /goals and /goals/{id} redact out-of-scope plan details while keeping E8 hierarchy."""
    today = datetime.now(UTC).date()
    d = lambda k: today + timedelta(days=k)  # noqa: E731
    G, W = cm.CollabGoal, cm.CollabWork
    g_sub, g_par, s1, w1, sp, wp = (u() for _ in range(6))
    try:
        db.add_all(
            [
                G(
                    id=g_sub,
                    org_id=env.oid,
                    title="子部门秘密计划",
                    target_start=d(-2),
                    target_end=d(10),
                    status=cm.GoalStatus.ACTIVE,
                    owner_user_id=env.refs["emp_asub"].uid,
                    context_department_id=env.da_s,
                ),
                G(
                    id=g_par,
                    org_id=env.oid,
                    title="上级部门未参与计划",
                    target_start=d(-2),
                    target_end=d(10),
                    status=cm.GoalStatus.ACTIVE,
                    owner_user_id=env.refs["owner"].uid,
                    context_department_id=env.da,
                ),
            ]
        )
        db.flush()
        db.add_all(
            [
                W(
                    id=s1,
                    org_id=env.oid,
                    goal_id=g_sub,
                    is_stage=True,
                    stage_goal="绝密阶段目标1",
                    sort_order=0,
                    title="阶段1",
                    window_start=d(-2),
                    window_end=d(4),
                ),
                W(
                    id=w1,
                    org_id=env.oid,
                    goal_id=g_sub,
                    parent_work_id=s1,
                    title="子部门秘密工作",
                    window_start=d(-2),
                    window_end=d(4),
                    allocation_percent=20,
                    status=cm.WorkStatus.IN_PROGRESS,
                ),
                W(
                    id=sp,
                    org_id=env.oid,
                    goal_id=g_par,
                    is_stage=True,
                    stage_goal="上级部门目标",
                    sort_order=0,
                    title="上级阶段",
                    window_start=d(-2),
                    window_end=d(4),
                ),
                W(
                    id=wp,
                    org_id=env.oid,
                    goal_id=g_par,
                    parent_work_id=sp,
                    title="上级部门工作",
                    window_start=d(-2),
                    window_end=d(4),
                    allocation_percent=20,
                    status=cm.WorkStatus.IN_PROGRESS,
                ),
            ]
        )
        db.commit()
        # E8: parent-dept manager (owner) sees sub-dept details without ?plan_scope=true
        ow_det = _get(client, env, "owner", f"/goals/{g_sub}").json()
        assert len(ow_det["stages"]) == 1 and len(ow_det["works"]) == 2
        # Cross-dept non-participant (emp_b1) and parent-dept non-manager non-participant (emp_a) get redacted
        for outsider in ("emp_b1", "emp_a"):
            o_list = {x["id"]: x for x in _get(client, env, outsider, "/goals").json()}[
                str(g_sub)
            ]
            o_det_r = _get(client, env, outsider, f"/goals/{g_sub}")
            assert o_det_r.status_code == 200
            o_det = o_det_r.json()
            assert (
                o_list["stage_count"] == 0
                and o_list["blocked_count"] == 0
                and o_det["stages"] == []
                and o_det["works"] == []
                and o_det["stuck_alerts"] == []
                and o_det["commitments"] == []
                and o_det["relations"] == []
            )
            assert (
                "绝密阶段目标" not in o_det_r.text
                and "子部门秘密工作" not in o_det_r.text
            )
        # E8: sub-dept user (emp_asub) does not see sibling-dept (env.gb) or non-participated parent-dept (g_par) details
        for other_gid in (env.gb, g_par):
            sub_det = _get(client, env, "emp_asub", f"/goals/{other_gid}").json()
            assert (
                sub_det["stages"] == []
                and sub_det["works"] == []
                and sub_det["stuck_alerts"] == []
            )
        # SYSTEM_WORKER: default read retains stages/works; explicit plan_scope=True stays forbidden
        sys_p = Principal.system_worker(env.oid)
        sys_det = queries.get_goal_detail(sys_p, db, g_sub)
        assert len(sys_det.stages) == 1 and len(sys_det.works) == 2
        with pytest.raises(CollabForbidden):
            queries.get_goal_detail(sys_p, db, g_sub, plan_scope=True)
    finally:
        db.exec(W.__table__.delete().where(col(W.goal_id).in_([g_sub, g_par])))  # type: ignore[attr-defined]
        db.exec(G.__table__.delete().where(col(G.id).in_([g_sub, g_par])))  # type: ignore[attr-defined]
        db.commit()


def test_cb7_goal_list_survives_max_target_end(
    env: _Env, client: TestClient, db: Session
) -> None:
    """CB7 (NERE-2631): target_end=date.max with overdue work must not raise OverflowError in list_goals."""
    today = datetime.now(UTC).date()
    gid = u()
    try:
        db.add(
            cm.CollabGoal(
                id=gid,
                org_id=env.oid,
                title="Long plan",
                status=cm.GoalStatus.ACTIVE,
                owner_user_id=env.refs["owner"].uid,
                target_start=today - timedelta(days=2),
                target_end=date.max,
            )
        )
        db.flush()
        db.add(
            cm.CollabWork(
                org_id=env.oid,
                goal_id=gid,
                title="Late work",
                window_start=today - timedelta(days=2),
                window_end=today - timedelta(days=1),
            )
        )
        db.commit()
        result = _get(client, env, "owner", "/goals")
        assert result.status_code == 200
        assert (
            next(row for row in result.json() if row["id"] == str(gid))["blocked_count"]
            == 1
        )
    finally:
        db.rollback()
        db.exec(cm.CollabWork.__table__.delete().where(cm.CollabWork.goal_id == gid))  # type: ignore[attr-defined]
        db.exec(cm.CollabGoal.__table__.delete().where(cm.CollabGoal.id == gid))  # type: ignore[attr-defined]
        db.commit()
