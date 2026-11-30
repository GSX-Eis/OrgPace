"""Spec-First tests (C1-C5) for 3 read-only collab graph query & analysis primitives."""

from __future__ import annotations

import json
from collections.abc import Generator
from dataclasses import replace
from datetime import UTC, date, datetime
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from sqlmodel import Session, col, select

from app.authz.deps import get_org_principal
from app.authz.principal import Principal
from app.core.db import engine
from app.domains.bot import prompts, store, tools
from app.domains.capability import models as capm
from app.domains.capacity import models as cap
from app.domains.collab import models as cm
from app.domains.evidence import models as em
from app.domains.org import models as om
from app.domains.profile.models import ProfileVersion
from app.models import User
from tests.utils.org import cleanup_new_users, delete_test_organization

W1, W1_E = date(2026, 12, 7), date(2026, 12, 11)
W2, W2_E = date(2026, 12, 14), date(2026, 12, 18)
NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
u = uuid4


class _Env:
    def __init__(self) -> None:
        self.oid, self.foid, self.da, self.db_ = u(), u(), u(), u()
        self.gid, self.w1, self.w2, self.p_rej = u(), u(), u(), u()
        self.users: dict[str, tuple[UUID, UUID, str]] = {}


def _mk[T](db: Session, oid: UUID, cls: type[T], **kw: Any) -> T:
    row = cast(Any, cls)(org_id=oid, **kw)
    db.add(row)
    db.flush()
    return cast(T, row)


@pytest.fixture(scope="module")
def env(db: Session) -> Generator[_Env]:
    session = db
    e = _Env()
    with Session(engine) as sdb:
        ex_uids = set(sdb.exec(select(User.id)).all())
        sdb.add_all(
            [
                om.Organization(
                    id=e.oid, slug=f"cbi-{e.oid.hex[:6]}", name="CollabBotIM"
                ),
                om.Organization(
                    id=e.foid, slug=f"cbif-{e.foid.hex[:6]}", name="ForeignCBI"
                ),
            ]
        )
        sdb.flush()
        _mk(sdb, e.oid, om.Department, id=e.da, name="DeptA")
        _mk(sdb, e.oid, om.Department, id=e.db_, name="DeptB")
        df = _mk(sdb, e.foid, om.Department, name="ForeignDept")
        A, M = om.Role.ORG_ADMIN, om.Role.DEPT_MANAGER
        specs = [
            ("admin", e.oid, e.da, "合成管理员", (A, None)),
            ("owner", e.oid, e.da, "合成负责人", (M, e.da)),
            ("emp_a", e.oid, e.da, "合成甲员工", None),
            ("emp_b1", e.oid, e.db_, "合成乙一", None),
            ("emp_b2", e.oid, e.db_, "合成乙二", None),
            ("foreign", e.foid, df.id, "合成外租户", (A, None)),
        ]
        for k, oid, did, nm, rg in specs:
            uid, eid, ml = u(), u(), f"cbi-{u().hex[:8]}@t.local"
            sdb.add(User(id=uid, username=ml, email=ml, hashed_password="x"))
            sdb.flush()
            _mk(sdb, oid, om.Employee, id=eid, department_id=did, display_name=nm)
            mem = _mk(sdb, oid, om.OrgMembership, user_id=uid, employee_id=eid)
            if rg:
                _mk(
                    sdb,
                    oid,
                    om.RoleGrant,
                    membership_id=mem.id,
                    role=rg[0],
                    department_id=rg[1],
                )
            e.users[k] = (uid, eid, nm)
        u0, uf = e.users["admin"][0], e.users["foreign"][0]
        _mk(sdb, e.oid, cap.CapacitySetting, enabled=True, updated_by_user_id=u0)
        _mk(sdb, e.foid, cap.CapacitySetting, enabled=True, updated_by_user_id=uf)
        sv = _mk(
            sdb,
            e.oid,
            capm.CapabilitySchemaVersion,
            version=1,
            status=capm.SchemaStatus.ACTIVE,
        )
        lv = [{"key": k, "label": k, "description": k} for k in ("junior", "routine")]
        cd = _mk(
            sdb,
            e.oid,
            capm.CapabilityDefinition,
            schema_version_id=sv.id,
            key="backend",
            name="后端研发",
            level_rubric={"levels": lv},
        )
        _mk(
            sdb,
            e.oid,
            cm.CollabGoal,
            id=e.gid,
            title="协作联调",
            target_start=W1,
            target_end=W2_E,
            status=cm.GoalStatus.ACTIVE,
            owner_user_id=e.users["owner"][0],
        )
        rq = [{"key": "backend", "minimum_level": "routine", "required": True}]
        _mk(
            sdb,
            e.oid,
            cm.CollabWork,
            id=e.w1,
            goal_id=e.gid,
            title="接口设计",
            window_start=W1,
            window_end=W1_E,
            required_capabilities=rq,
            allocation_percent=30,
        )
        _mk(
            sdb,
            e.oid,
            cm.CollabWork,
            id=e.w2,
            goal_id=e.gid,
            title="联调验证",
            window_start=W2,
            window_end=W2_E,
            required_capabilities=rq,
            allocation_percent=40,
        )
        _mk(
            sdb,
            e.oid,
            cm.CollabRelation,
            goal_id=e.gid,
            relation_kind=cm.RelationKind.WORK_DEPENDENCY,
            source_work_id=e.w1,
            target_work_id=e.w2,
            dependency_kind=cm.DependencyKind.FINISH_TO_START,
        )
        for k, srcs in (("emp_b1", ("jira", "jira")), ("emp_b2", ("manual",))):
            eid, refs = e.users[k][1], []
            for src in srcs:
                rf = f"{eid.hex[:6]}-{src}-{u().hex[:4]}"
                ev = _mk(
                    sdb,
                    e.oid,
                    em.Evidence,
                    subject_employee_id=eid,
                    source=src,
                    source_ref=rf,
                    title=rf,
                    content={"k": "v"},
                    content_hash=rf,
                    kind=em.EvidenceKind.SELF_REPORT,
                    visibility=em.Visibility.RESTRICTED,
                    provenance={},
                    status=em.EvidenceStatus.ACTIVE,
                    occurred_at=NOW,
                )
                refs.append({"id": str(ev.id)})
            cl = {
                "id": str(u()),
                "capability_definition_id": str(cd.id),
                "level": "routine",
                "assessment_status": "confirmed",
                "evidence": refs,
            }
            _mk(
                sdb,
                e.oid,
                ProfileVersion,
                subject_employee_id=eid,
                revision=1,
                schema_version_id=sv.id,
                snapshot={"claims": [cl]},
                published_at=NOW,
                published_by={"actor_type": "user"},
            )
        for k in ("emp_a", "emp_b1", "emp_b2"):
            for ws in (W1, W2):
                _mk(
                    sdb,
                    e.oid,
                    cap.CapacityWeek,
                    employee_id=e.users[k][1],
                    week_start=ws,
                    other_percent=20,
                    confirmed_by_user_id=u0,
                )
        op = {
            "op": "upsert_commitment",
            "commitment": {
                "commitment_id": str(u()),
                "person_id": str(e.users["emp_b1"][1]),
                "work_id": str(e.w2),
                "allocation_percent": 20,
                "start_date": W2.isoformat(),
                "end_date": W2_E.isoformat(),
            },
        }
        _mk(
            sdb,
            e.oid,
            cm.CollabPatch,
            id=e.p_rej,
            goal_id=e.gid,
            kind=cm.PatchKind.PROPOSE,
            status=cm.PatchStatus.FAILED,
            fail_reason="rejected",
            ops=[op],
            proposed_by_user_id=e.users["owner"][0],
        )
        _mk(
            sdb,
            e.oid,
            cm.CollabPatchApproval,
            patch_id=e.p_rej,
            approver_user_id=e.users["emp_b1"][0],
            subject_employee_id=e.users["emp_b1"][1],
            approval_role=cm.ApprovalRole.SELF_CONSENT,
            decision=cm.ApprovalDecision.REJECTED,
            reason="个人家庭原因",
        )
        sdb.commit()
    try:
        yield e
    finally:
        session.rollback()
        with Session(engine) as cdb:
            delete_test_organization(cdb, e.oid, e.foid)
            cleanup_new_users(cdb, ex_uids)
            cdb.commit()


def _prin(db: Session, env: _Env, key: str) -> Principal:
    return get_org_principal(
        env.foid if key == "foreign" else env.oid,
        db.get_one(User, env.users[key][0]),
        db,
    )


def _set_mode(
    db: Session, oid: UUID, *, enabled: bool = True, vis: str = "department_scoped"
) -> None:
    row = db.exec(
        select(cap.CapacitySetting).where(cap.CapacitySetting.org_id == oid)
    ).one()
    row.enabled, row.visibility_mode = enabled, cap.VisibilityMode(vis)
    db.add(row)
    db.commit()


def _freeze(db: Session, oid: UUID) -> tuple[tuple[str, ...], ...]:
    db.expire_all()
    ms: tuple[Any, ...] = (
        cm.CollabWork,
        cm.CollabCommitment,
        cm.CollabPatch,
        cm.CollabPatchApproval,
    )
    return tuple(
        tuple(
            r.model_dump_json()
            for r in db.exec(
                select(m).where(col(m.org_id) == oid).order_by(col(m.id))
            ).all()
        )
        for m in ms
    )


def _call_coord(
    db: Session, p: Principal, sess: Any, fn: str, **a: Any
) -> dict[str, Any]:
    res = tools.call(db, p, sess, [], "coordination", {"function": fn, "arguments": a})
    assert isinstance(res, dict)
    return res


def _assert_no_hidden(env: _Env, payload: Any) -> None:
    raw = json.dumps(payload, ensure_ascii=False)
    assert all(
        str(env.users[k][1]) not in raw and env.users[k][2] not in raw
        for k in ("emp_b1", "emp_b2")
    )


@pytest.mark.parametrize("channel", ["web", "feishu", "slack"])
def test_c1_tool_definitions_adr0044_and_channels(
    db: Session, env: _Env, channel: str
) -> None:
    _set_mode(db, env.oid, enabled=True, vis="open")
    mx = replace(_prin(db, env, "owner"), is_org_admin=True)
    defs = tools.definitions(mx, db=db, channel=channel)
    assert len(defs) == len({t.name for t in defs}) == 29
    coord_params = cast(
        Any, next(t for t in defs if t.name == "coordination").parameters
    )
    fn_enum = set(coord_params["properties"]["function"]["enum"])
    assert {"inspect_people", "inspect_graph", "analyze_output"} <= fn_enum
    assert not (
        {"propose_graph_patch", "solve_schedule", "submit_patch_for_confirmation"}
        & fn_enum
    )
    prompt = prompts.system_prompt(db, mx, channel)
    assert all(
        w in prompt for w in ("协作邀请", "老带新结对建议", "延期影响提示", "负荷调整")
    )
    assert not any(
        t in prompt
        for t in (
            "propose_graph_patch",
            "solve_schedule",
            "submit_patch_for_confirmation",
        )
    )
    _set_mode(db, env.oid, enabled=False)
    try:
        assert "coordination" not in {
            t.name for t in tools.definitions(mx, db=db, channel=channel)
        }
        assert "inspect_people" not in prompts.system_prompt(db, mx, channel)
        sess = store.create_session(db, mx, cast(Any, channel))
        assert _call_coord(db, mx, sess, "inspect_graph") == {
            "error": "不允许调用此工具"
        }
    finally:
        _set_mode(db, env.oid, enabled=True)


def test_c2_inspect_people_evidence_threshold_and_privacy(
    db: Session, env: _Env
) -> None:
    _set_mode(db, env.oid, enabled=True, vis="department_scoped")
    emp_a = _prin(db, env, "emp_a")
    sa = store.create_session(db, emp_a, "web")
    reqs = [{"key": "backend", "minimum_level": "routine", "required": True}]

    ip0 = _call_coord(
        db,
        emp_a,
        sa,
        "inspect_people",
        window_start=W2.isoformat(),
        window_end=W2_E.isoformat(),
        required_capabilities=reqs,
        min_evidence_count=0,
    )
    assert ip0["withheld"] is False and ip0["matched_count"] is None
    _assert_no_hidden(env, ip0)

    ip1 = _call_coord(
        db,
        emp_a,
        sa,
        "inspect_people",
        window_start=W2.isoformat(),
        window_end=W2_E.isoformat(),
        required_capabilities=reqs,
        min_evidence_count=1,
    )
    assert (
        ip1["withheld"] is False
        and ip1["matched_count"] is None
        and ip1["visible_people"] == []
    )
    _assert_no_hidden(env, ip1)

    ip2 = _call_coord(
        db,
        emp_a,
        sa,
        "inspect_people",
        window_start=W2.isoformat(),
        window_end=W2_E.isoformat(),
        required_capabilities=reqs,
        min_evidence_count=2,
    )
    assert (
        ip2["withheld"] is True
        and ip2["conclusion"] is None
        and ip2["matched_count"] is None
    )
    _assert_no_hidden(env, ip2)

    bad = _call_coord(
        db,
        emp_a,
        sa,
        "inspect_people",
        window_start=W2_E.isoformat(),
        window_end=W2.isoformat(),
    )
    assert "error" in bad


def test_c3_inspect_graph_rejection_isolation_and_read_only(
    db: Session, env: _Env
) -> None:
    _set_mode(db, env.oid, enabled=True, vis="department_scoped")
    snap = _freeze(db, env.oid)
    sa = store.create_session(db, _prin(db, env, "emp_a"), "web")
    sb1 = store.create_session(db, _prin(db, env, "emp_b1"), "web")

    for vk, sv, raw_ok in (
        ("emp_a", sa, False),
        ("owner", sa, False),
        ("emp_b1", sb1, True),
    ):
        ig = _call_coord(
            db, _prin(db, env, vk), sv, "inspect_graph", patch_id=str(env.p_rej)
        )
        raw = json.dumps(ig, ensure_ascii=False)
        if raw_ok:
            assert "个人家庭原因" in raw and '"rejected"' in raw
        else:
            assert (
                "个人家庭原因" not in raw
                and '"rejected"' not in raw
                and "未达成" in raw
                and ig["patch"]["approvals"][0]["reason"] is None
            )
            if vk == "emp_a":
                _assert_no_hidden(env, ig)

    goal_res = _call_coord(
        db, _prin(db, env, "emp_a"), sa, "inspect_graph", goal_id=str(env.gid)
    )
    assert goal_res["goal"]["id"] == str(env.gid) and "patches" in goal_res
    _assert_no_hidden(env, goal_res)
    assert "error" in _call_coord(
        db,
        _prin(db, env, "emp_a"),
        sa,
        "inspect_graph",
        goal_id=str(u()),
        patch_id=str(env.p_rej),
    )
    assert _freeze(db, env.oid) == snap


def test_c4_analyze_output_views_and_sandbox_guard(db: Session, env: _Env) -> None:
    _set_mode(db, env.oid, enabled=True, vis="department_scoped")
    emp_a = _prin(db, env, "emp_a")
    sa = store.create_session(db, emp_a, "web")
    snap = _freeze(db, env.oid)

    dep = _call_coord(
        db,
        emp_a,
        sa,
        "analyze_output",
        view="dependency",
        goal_ids=[str(env.gid)],
        delay_work_id=str(env.w1),
        delay_days=7,
    )
    assert dep["diff_impact"] is not None
    _assert_no_hidden(env, dep)

    for view in ("schedule", "workload"):
        out = _call_coord(
            db, emp_a, sa, "analyze_output", view=view, goal_ids=[str(env.gid)]
        )
        assert isinstance(out, dict)
        _assert_no_hidden(env, out)
        bad = _call_coord(
            db,
            emp_a,
            sa,
            "analyze_output",
            view=view,
            goal_ids=[str(env.gid)],
            delay_work_id=str(env.w1),
            delay_days=7,
        )
        assert bad == {"error": "仅 dependency 视图支持影响推演"}
    assert _freeze(db, env.oid) == snap


def test_c5_cross_tenant_blocked_and_zero_db_writes(db: Session, env: _Env) -> None:
    _set_mode(db, env.oid, enabled=True, vis="department_scoped")
    snap = _freeze(db, env.oid)
    fg = _prin(db, env, "foreign")
    fs = store.create_session(db, fg, "web")
    res = _call_coord(db, fg, fs, "inspect_graph", goal_id=str(env.gid))
    assert "error" in res and str(env.gid) not in json.dumps(res)
    assert _freeze(db, env.oid) == snap
