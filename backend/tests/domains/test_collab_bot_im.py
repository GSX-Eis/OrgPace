"""Spec-First tests (C1-C5 & Policy Shell) for 6 collab primitives and Web/IM guards."""

from __future__ import annotations

import asyncio
import inspect
import json
import re
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import HTTPException
from pydantic import JsonValue
from sqlalchemy import delete
from sqlmodel import Session, col, select

from app.authz.deps import get_org_principal
from app.authz.principal import Principal
from app.core.config import settings
from app.core.db import engine
from app.domains import scheduling_core as sc
from app.domains.audit.models import ActorKind
from app.domains.base import utc_now
from app.domains.bot import (
    collab_tools,
    core,
    delivery,
    plan_tools,
    prompts,
    schemas,
    store,
    tools,
)
from app.domains.capability import models as capm
from app.domains.capacity import assistant as capacity_assistant
from app.domains.capacity import models as cap
from app.domains.collab import commit_gate, patch_codec, queries
from app.domains.collab import models as cm
from app.domains.evidence import models as em
from app.domains.im import actions, rendering
from app.domains.im.adapters.base import Event
from app.domains.im.adapters.feishu import Feishu
from app.domains.im.adapters.slack import Slack
from app.domains.im.models import ImAction
from app.domains.org import models as om
from app.domains.profile.models import ProfileVersion
from app.models import User
from tests.utils.org import cleanup_new_users, delete_test_organization

W1, W1_E = date(2026, 12, 7), date(2026, 12, 11)
W2, W2_E = date(2026, 12, 14), date(2026, 12, 18)
NOW, u = datetime(2026, 12, 7, 9, 0, tzinfo=UTC), uuid4


class _Env:
    def __init__(self) -> None:
        self.oid, self.foid, self.da, self.db_ = u(), u(), u(), u()
        self.gid, self.w1, self.w2, self.p_rej = u(), u(), u(), u()
        self.users: dict[str, tuple[UUID, UUID, str]] = {}


def _ins(db: Session, oid: UUID, cls: Any, cols: str, *rows: Any) -> Any:
    cs = cols.split()
    objs = [cls(org_id=oid, **dict(zip(cs, r, strict=True))) for r in rows]
    db.add_all(objs)
    db.flush()
    return objs[0] if len(objs) == 1 else objs


@pytest.fixture(scope="module")
def env(db: Session) -> Generator[_Env]:
    session, e = db, _Env()
    g, w1, w2, pr, org = e.gid, e.w1, e.w2, e.p_rej, e.oid
    with Session(engine) as sdb:
        ex_uids = set(sdb.exec(select(User.id)).all())

        def put(c: Any, cols: str, *rows: Any, oid: UUID = org) -> Any:
            return _ins(sdb, oid, c, cols, *rows)

        o1 = om.Organization(id=org, slug=f"cbi-{org.hex[:8]}", name="C")
        o2 = om.Organization(id=e.foid, slug=f"cbi-{e.foid.hex[:8]}", name="F")
        sdb.add_all([o1, o2])
        sdb.flush()
        df = u()
        put(om.Department, "id name", (e.da, "A"), (e.db_, "B"))
        put(om.Department, "id name", (df, "F"), oid=e.foid)
        A, M = om.Role.ORG_ADMIN, om.Role.DEPT_MANAGER
        specs: tuple[tuple[str, UUID, UUID, str, Any], ...] = (
            ("admin", org, e.da, "合成管理员", (A, None)),
            ("owner", org, e.da, "合成负责人", (M, e.da)),
            ("emp_a", org, e.da, "合成甲员工", None),
            ("emp_b1", org, e.db_, "合成乙一", None),
            ("emp_b2", org, e.db_, "合成乙二", None),
            ("foreign", e.foid, df, "合成外租户", (A, None)),
        )
        for k, oid, did, nm, rg in specs:
            uid, eid, ml = u(), u(), f"cbi-{u().hex[:8]}@t.local"
            sdb.add(User(id=uid, username=ml, email=ml, hashed_password="x"))
            sdb.flush()
            put(om.Employee, "id department_id display_name", (eid, did, nm), oid=oid)
            mem = put(om.OrgMembership, "user_id employee_id", (uid, eid), oid=oid)
            if rg:
                rgc = "membership_id role department_id"
                put(om.RoleGrant, rgc, (mem.id, *rg), oid=oid)
            e.users[k] = (uid, eid, nm)
        um = {k: v[0] for k, v in e.users.items()}
        em_ = {k: v[1] for k, v in e.users.items()}
        put(cap.CapacitySetting, "enabled updated_by_user_id", (True, um["admin"]))
        fcs = (True, um["foreign"])
        put(cap.CapacitySetting, "enabled updated_by_user_id", fcs, oid=e.foid)
        SV, CD = capm.CapabilitySchemaVersion, capm.CapabilityDefinition
        sv = put(SV, "version status", (1, capm.SchemaStatus.ACTIVE))
        lv = [{"key": k, "label": k, "description": k} for k in ("junior", "routine")]
        dc = "schema_version_id key name level_rubric"
        cd = put(CD, dc, (sv.id, "backend", "后端", {"levels": lv}))
        cd_fe = put(CD, dc, (sv.id, "frontend", "前端", {"levels": lv}))
        rq = [{"key": "backend", "minimum_level": "routine", "required": True}]
        RK, DK, CK = cm.RelationKind, cm.DependencyKind, cm.CollaborationKind
        G, W, R = cm.CollabGoal, cm.CollabWork, cm.CollabRelation
        C, P, PA = cm.CollabCommitment, cm.CollabPatch, cm.CollabPatchApproval
        b1, ea_, b2 = em_["emp_b1"], em_["emp_a"], em_["emp_b2"]
        adm, own, w2i, w2e = um["admin"], um["owner"], W2.isoformat(), W2_E.isoformat()
        oc: dict[str, Any] = {"commitment_id": str(u()), "person_id": str(b1)}
        oc |= {"work_id": str(w2), "allocation_percent": 20}
        oc |= {"start_date": w2i, "end_date": w2e}
        gc = "id title target_start target_end status owner_user_id"
        put(G, gc, (g, "协作", W1, W2_E, cm.GoalStatus.ACTIVE, own))
        wc = "id goal_id title window_start window_end required_capabilities allocation_percent"
        put(W, wc, (w1, g, "接口", W1, W1_E, rq, 30), (w2, g, "联调", W2, W2_E, rq, 40))
        rc = "goal_id relation_kind source_work_id target_work_id dependency_kind"
        put(R, rc, (g, RK.WORK_DEPENDENCY, w1, w2, DK.FINISH_TO_START))
        pcc = "goal_id relation_kind work_id source_employee_id target_employee_id collaboration_kind"
        put(R, pcc, (g, RK.PERSON_COLLABORATION, w1, b1, ea_, CK.HANDOFF))
        cc = "goal_id work_id employee_id allocation_percent start_date end_date"
        put(C, cc, (g, w1, b1, 40, W1, W1_E), (g, w2, ea_, 30, W2, W2_E))
        cwc = "employee_id week_start other_percent confirmed_by_user_id"
        cws = [(i, w, 20, adm) for i in (ea_, b1, b2) for w in (W1, W2)]
        put(cap.CapacityWeek, cwc, *cws)
        pk, ps = cm.PatchKind.PROPOSE, cm.PatchStatus.FAILED
        ops = [{"op": "upsert_commitment", "commitment": oc}]
        pc = "id goal_id kind status fail_reason ops proposed_by_user_id"
        put(P, pc, (pr, g, pk, ps, "rejected", ops, own))
        pac = "patch_id approver_user_id subject_employee_id approval_role decision reason"
        ar, ad = cm.ApprovalRole.SELF_CONSENT, cm.ApprovalDecision.REJECTED
        put(PA, pac, (pr, um["emp_b1"], b1, ar, ad, "个人家庭原因"))
        et = (em.EvidenceKind.SELF_REPORT, em.Visibility.RESTRICTED)
        evs: tuple[Any, ...] = ({"k": "v"}, *et, {}, em.EvidenceStatus.ACTIVE, NOW)
        ec = "subject_employee_id source source_ref title content_hash content kind visibility provenance status occurred_at"
        pvc = "subject_employee_id revision schema_version_id snapshot published_at published_by"
        for k, srcs in (("emp_b1", ("jira", "jira")), ("emp_b2", ("manual",))):
            eid, refs = em_[k], []
            for src in srcs:
                rf = f"{eid.hex[:6]}-{src}-{u().hex[:4]}"
                ev = put(em.Evidence, ec, (eid, src, rf, rf, rf, *evs))
                refs.append({"id": str(ev.id)})
            fe_rf = f"{eid.hex[:6]}-fe-{u().hex[:4]}"
            fe_ev = put(em.Evidence, ec, (eid, "jira", fe_rf, fe_rf, fe_rf, *evs))
            cls = [
                {
                    "id": str(u()),
                    "capability_definition_id": str(c.id),
                    "level": "routine",
                    "assessment_status": "confirmed",
                    "evidence": r,
                }
                for c, r in ((cd, refs), (cd_fe, [{"id": str(fe_ev.id)}]))
            ]
            put(
                ProfileVersion,
                pvc,
                (eid, 1, sv.id, {"claims": cls}, NOW, {"actor_type": "user"}),
            )
        sdb.commit()
    try:
        yield e
    finally:
        session.rollback()
        with Session(engine) as cdb:
            delete_test_organization(cdb, org, e.foid)
            cleanup_new_users(cdb, ex_uids)
            cdb.commit()


@pytest.fixture(autouse=True)
def _displacement_skips_db_less_stubs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub-only plan card tests pass db=None; keep their DB-backed preview inert."""
    real = queries.preview_active_plan_displacement
    monkeypatch.setattr(
        queries,
        "preview_active_plan_displacement",
        lambda p, db, *a, **kw: (
            ((), (), set()) if db is None else real(p, db, *a, **kw)
        ),
    )


@pytest.fixture(autouse=True)
def _freeze_collab_current_week(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep solve_schedule anchored to fixture week W1 instead of wall-clock today."""
    monkeypatch.setattr(collab_tools.calendar, "this_week", lambda _db, _org_id: W1)


def _p(db: Session, env: _Env, key: str) -> Principal:
    oid = env.foid if key == "foreign" else env.oid
    p = get_org_principal(oid, db.get_one(User, env.users[key][0]), db)
    da = frozenset({env.da})
    return replace(p, managed_department_ids=da) if key == "admin" else p


def _s(db: Session, p: Principal, ch: Any = "web") -> Any:
    return store.create_session(db, p, ch)


def _mode(db: Session, oid: UUID, en: bool, vis: str = "department_scoped") -> None:
    cs = cap.CapacitySetting
    r = db.exec(select(cs).where(cs.org_id == oid)).one()
    r.enabled, r.visibility_mode = en, cap.VisibilityMode(vis)
    db.add(r)
    db.commit()


def _freeze(db: Session, oid: UUID) -> tuple[str, ...]:
    db.expire_all()
    rows: list[str] = []
    for m in cast(
        tuple[Any, ...],
        (
            cm.CollabGoal,
            cm.CollabWork,
            cm.CollabRelation,
            cm.CollabCommitment,
            cm.CollabPatch,
            cm.CollabPatchApproval,
        ),
    ):
        q = select(m).where(col(m.org_id) == oid).order_by(col(m.id))
        rows.extend(x.model_dump_json() for x in db.exec(q).all())
    return tuple(rows)


def _cc(db: Session, p: Principal, s: Any, fn: str, a: Any) -> dict[str, Any]:
    res = tools.call(db, p, s, [], "coordination", {"function": fn, "arguments": a})
    assert isinstance(res, dict)
    return res


def _hide(env: _Env, payload: Any) -> None:
    raw = json.dumps(payload, ensure_ascii=False)
    for k in ("emp_b1", "emp_b2"):
        assert str(env.users[k][1]) not in raw and env.users[k][2] not in raw


def _msg0(db: Session, p: Principal, sid: UUID) -> str:
    msg = store.list_messages(db, p, sid)[0].payload
    return cast(str, cast(dict[str, Any], msg)["messages"][0]["text"])


def _prot(db: Session, p: Principal, sc: dict[str, JsonValue], txt: str) -> str:
    r = schemas.TurnResponse(messages=[schemas.TextMessage(text=txt)])
    r._principal, r._scope = p, sc
    return cast(schemas.TextMessage, delivery.protect(db, r).messages[0]).text


@pytest.mark.parametrize("role", ["admin", "owner", "emp_a"])
@pytest.mark.parametrize("ch", ["web", "feishu", "slack"])
def test_c1_role_channel(db: Session, env: _Env, role: str, ch: str) -> None:
    _mode(db, env.oid, True, "open")
    p = _p(db, env, role)
    defs = tools.definitions(p, db=db, channel=ch)
    names = {t.name for t in defs}
    assert len(defs) == len(names)
    cd = next(t for t in defs if t.name == "coordination")
    fns = set(cast(Any, cd.parameters)["properties"]["function"]["enum"])
    c6 = {
        "inspect_people",
        "inspect_graph",
        "analyze_output",
        "propose_graph_patch",
        "solve_schedule",
        "submit_patch_for_confirmation",
    }
    if ch == "slack":
        assert len(defs) <= 29 and fns == c6
        assert not ({"prepare_plan_proposal", "prepare_leave", "get_demand"} & names)
    else:
        assert len(defs) <= 29
        assert {
            "get_my_workload",
            "prepare_workload_request",
            "list_capacity_departments",
        } <= names
        assert not (
            {
                "prepare_plan_proposal",
                "prepare_demand",
                "prepare_demand_reply",
                "prepare_demand_response",
                "prepare_extension_request",
                "capacity_reference",
                "list_demands",
                "get_demand",
                "get_demand_basis",
                "list_my_assignments",
                "list_projects",
                "get_project",
            }
            & names
        )
        retained_fns = {"get_named_workload", "prepare_leave", "prepare_team_workload"}
        forecast_fns = {
            "get_forecast_config",
            "prepare_forecast_policy",
            "prepare_forecast_event",
        }
        expected_fns = c6 | retained_fns | (forecast_fns if role != "emp_a" else set())
        assert fns == expected_fns
        assert "simulate_plan" not in cd.description
        assert "prepare_project_draft" not in cd.description
    sess, ws, we, gid = _s(db, p, ch), W2.isoformat(), W2_E.isoformat(), str(env.gid)
    calls = (
        ("inspect_people", {"window_start": ws, "window_end": we}),
        ("inspect_graph", {"goal_id": gid}),
        ("analyze_output", {"view": "schedule", "goal_ids": [gid]}),
        (
            "propose_graph_patch",
            {
                "goal_id": gid,
                "ops": [
                    {"op": "shift_work_window", "work_id": str(env.w2), "delta_days": 0}
                ],
            },
        ),
    )
    for fn, kw in calls:
        assert "error" not in _cc(db, p, sess, fn, kw)
    blk = {"error": "不允许调用此工具"}
    if ch == "slack":
        assert _cc(db, p, sess, "get_named_workload", {"name": "x", "weeks": 1}) == blk
        assert tools.call(db, p, sess, [], "prepare_leave", {"dates": [ws]}) == blk
    pr = prompts.system_prompt(db, p, ch)
    assert all(
        w in pr
        for w in (
            "协作邀请",
            "老带新结对建议",
            "延期影响提示",
            "propose_graph_patch",
            "solve_schedule",
            "submit_patch_for_confirmation",
        )
    )
    _mode(db, env.oid, False)
    try:
        off_names = {t.name for t in tools.definitions(p, db=db, channel=ch)}
        assert "coordination" not in off_names
        off_pr = prompts.system_prompt(db, p, ch)
        assert all(
            w not in off_pr
            for w in (
                "inspect_people",
                "propose_graph_patch",
                "submit_patch_for_confirmation",
            )
        )
        assert _cc(db, p, sess, "inspect_graph", {}) == blk
        assert _cc(db, p, sess, "solve_schedule", {"goal_id": gid}) == blk
    finally:
        _mode(db, env.oid, True)


def test_c2_inspect_people_threshold_and_privacy(db: Session, env: _Env) -> None:
    _mode(db, env.oid, True, "department_scoped")
    ea, ws, we = _p(db, env, "emp_a"), W2.isoformat(), W2_E.isoformat()
    sa = _s(db, ea)
    req = [{"key": "backend", "minimum_level": "routine", "required": True}]
    base: dict[str, Any] = {"window_start": ws, "window_end": we}
    base["required_capabilities"] = req
    for mev, wh, evp in ((0, False, False), (1, False, True), (2, True, False)):
        ip = _cc(db, ea, sa, "inspect_people", {**base, "min_evidence_count": mev})
        assert ip["withheld"] is wh and ip["matched_count"] is None
        assert (not wh) or (ip["conclusion"] is None)
        assert (not evp) or (ip["visible_people"] == [])
        _hide(env, ip)
    bad = {"window_start": we, "window_end": ws}
    assert "error" in _cc(db, ea, sa, "inspect_people", bad)


def test_c3_inspect_graph_rejection_and_readonly(db: Session, env: _Env) -> None:
    _mode(db, env.oid, True, "department_scoped")
    snap, gid, pid = _freeze(db, env.oid), str(env.gid), str(env.p_rej)
    sa, sb1 = _s(db, _p(db, env, "emp_a")), _s(db, _p(db, env, "emp_b1"))
    cases = (("emp_a", sa, False), ("owner", sa, False), ("emp_b1", sb1, True))
    for vk, sv, ok in cases:
        ig = _cc(db, _p(db, env, vk), sv, "inspect_graph", {"patch_id": pid})
        raw = json.dumps(ig, ensure_ascii=False)
        if ok:
            assert "个人家庭原因" in raw and '"rejected"' in raw
        else:
            assert "个人家庭原因" not in raw and '"rejected"' not in raw
            assert "未达成" in raw and ig["patch"]["approvals"][0]["reason"] is None
            _hide(env, ig) if vk == "emp_a" else None
    gr = _cc(db, _p(db, env, "emp_a"), sa, "inspect_graph", {"goal_id": gid})
    assert gr["goal"]["id"] == gid and len(gr["goal"]["commitments"]) == 2
    _hide(env, gr)
    bad = {"goal_id": str(u()), "patch_id": pid}
    assert "error" in _cc(db, _p(db, env, "emp_a"), sa, "inspect_graph", bad)
    assert _freeze(db, env.oid) == snap


@pytest.mark.parametrize("vis", ["department_scoped", "open"])
def test_c4_analyze_output(db: Session, env: _Env, vis: str) -> None:
    _mode(db, env.oid, True, vis)
    ea, snap = _p(db, env, "emp_a"), _freeze(db, env.oid)
    gid, w1, sa = str(env.gid), str(env.w1), _s(db, ea)
    b1_id, b1_name = str(env.users["emp_b1"][1]), env.users["emp_b1"][2]
    da = {"view": "dependency", "goal_ids": [gid], "delay_work_id": w1, "delay_days": 7}
    dep = _cc(db, ea, sa, "analyze_output", da)
    imp = dep["diff_impact"]
    assert imp is not None and imp["max_cascade_delay_days"] >= 7
    w2_imp = next(w for w in imp["work_impacts"] if w["work_id"] == str(env.w2))
    assert w2_imp["cascade_delay_days"] == 5 and len(dep["work_dependencies"]) == 1
    assert len(dep["person_collaborations"]) == 1
    sched = _cc(db, ea, sa, "analyze_output", {"view": "schedule", "goal_ids": [gid]})
    wl = _cc(db, ea, sa, "analyze_output", {"view": "workload", "goal_ids": [gid]})
    assert len(sched["goals"]) == 1 and len(sched["goals"][0]["works"]) == 2
    assert len(wl["person_summaries"]) >= 1
    for out in (dep, sched, wl):
        assert out["has_redacted_cross_department"] is (vis == "department_scoped")
        _hide(env, out) if vis == "department_scoped" else cast(Any, None)
        assert vis != "open" or out["person_names"].get(b1_id) == b1_name
    if vis == "open":
        assert sched["total_allocated_percent_weeks"] > 0
        assert wl["total_committed_work_percent_weeks"] > 0
    for v in ("schedule", "workload"):
        va = {"view": v, "goal_ids": [gid], "delay_work_id": w1, "delay_days": 7}
        err = {"error": "仅 dependency 视图支持影响推演"}
        assert _cc(db, ea, sa, "analyze_output", va) == err
    assert _freeze(db, env.oid) == snap


def test_c5_cross_tenant_blocked_and_zero_db_writes(db: Session, env: _Env) -> None:
    _mode(db, env.oid, True, "department_scoped")
    snap, fg, gid = _freeze(db, env.oid), _p(db, env, "foreign"), str(env.gid)
    res = _cc(db, fg, _s(db, fg), "inspect_graph", {"goal_id": gid})
    assert "error" in res and gid not in json.dumps(res)
    assert _freeze(db, env.oid) == snap


def test_collab_policy_shell_multiturn_and_shrink(db: Session, env: _Env) -> None:
    drop = {"visible_employee_ids", "collab_visible_employee_ids"}

    def mk_sc(p: Principal, rids: set[str], **ex: JsonValue) -> dict[str, JsonValue]:
        base: dict[str, Any] = store.session_scope(db, p)
        cr: list[JsonValue] = [*sorted(rids)]
        kept_sc = {k: cast(JsonValue, v) for k, v in base.items() if k not in drop}
        return {**kept_sc, "collab_read_employee_ids": cr, **ex}

    _mode(db, env.oid, True, "open")
    ea, gid = _p(db, env, "emp_a"), str(env.gid)
    sh, tc = store.state_for_turn, tools.call
    sess, reads = _s(db, ea), set[str]()
    ia: dict[str, JsonValue] = {"goal_id": gid, "include_patches": True}
    arg: dict[str, JsonValue] = {"function": "inspect_graph", "arguments": ia}
    res = tc(db, ea, sess, [], "coordination", arg, on_collab_read=reads.update)
    assert "error" not in cast(dict[str, Any], res)
    assert {str(env.users[k][1]) for k in ("owner", "emp_a", "emp_b1")} <= reads
    saved = mk_sc(ea, reads, read_scope_format=store.READ_SCOPE_FORMAT)
    saved["read_employee_ids"] = []
    store.save_scoped_state(db, ea, sess, {"turn": 1}, scope=saved)
    m_row: dict[str, JsonValue] = {"steps": [], "scope": saved}
    m_row["messages"] = [{"type": "text", "text": "协作"}]
    store.append_message(db, sess, "assistant", m_row)
    kept: set[str] = set()
    assert sh(db, ea, sess, on_collab_read=kept.update) == {"turn": 1} and kept == reads
    assert _msg0(db, ea, sess.id) == "协作" and _prot(db, ea, saved, "开放") == "开放"
    leg = _s(db, ea)
    leg_sc = {k: v for k, v in saved.items() if k != "collab_read_employee_ids"}
    store.save_scoped_state(db, ea, leg, {"legacy": 1}, scope=leg_sc)
    _mode(db, env.oid, True, "department_scoped")
    assert sh(db, ea, leg) == {"legacy": 1} and sh(db, ea, sess) is None
    assert _msg0(db, ea, sess.id) == store.HIDDEN_REPLY
    assert _prot(db, ea, saved, "乙一详情") == delivery.SCOPE_CHANGED
    depts = frozenset({env.da, env.db_})
    mgr_b = replace(_p(db, env, "owner"), managed_department_ids=depts)
    s_mgr, mr = _s(db, mgr_b), set[str]()
    ia2: dict[str, JsonValue] = {"goal_id": gid}
    ma: dict[str, JsonValue] = {"function": "inspect_graph", "arguments": ia2}
    tc(db, mgr_b, s_mgr, [], "coordination", ma, on_collab_read=mr.update)
    store.save_scoped_state(db, mgr_b, s_mgr, {"mgr": 1}, scope=mk_sc(mgr_b, mr))
    mgr_a = replace(mgr_b, managed_department_ids=frozenset({env.da}))
    assert sh(db, mgr_a, s_mgr) is None


_INTERNAL_TERM_RE = re.compile(r"WorldGraph|GraphPatch|RelationEdge|CommitmentEdge")


def test_c2_c3_propose_graph_patch_plain_summary_and_readonly(
    db: Session, env: _Env
) -> None:
    _mode(db, env.oid, True, "department_scoped")
    snap, ea = _freeze(db, env.oid), _p(db, env, "emp_a")
    sa, gid, w1, w2 = _s(db, ea), str(env.gid), str(env.w1), str(env.w2)
    b1_id, b2_id, ea_id = (str(env.users[k][1]) for k in ("emp_b1", "emp_b2", "emp_a"))
    nw1, nw2, aw = str(u()), str(u()), str(u())
    WN, RE, CE, SP = sc.WorkNode, sc.RelationEdge, sc.CommitmentEdge, sc.patch

    def wn(wid: str, t: str, k: Any = "execution", p: int | None = None) -> sc.WorkNode:
        return WN(wid, gid, t, t, W1, W1_E, work_kind=k, allocation_percent=p)

    re_m = RE(str(u()), "person_collaboration", b1_id, ea_id, "mentor_review", nw1)
    aw_n = replace(wn(aw, "验收", "verification"), window_start=W2, window_end=W2_E)
    split_op = SP.SplitWork(
        w1,
        (wn(nw1, "带教", "review_mentoring", 20), wn(nw2, "实现", "execution", 30)),
        (re_m,),
        (CE(str(u()), b1_id, nw1, 20, W1, W1_E, "mentor"),),
    )
    patch = SP.GraphPatch(
        ops=(
            split_op,
            SP.AddWork(aw_n),
            SP.AddRelation(RE(str(u()), "work_dependency", nw2, aw, "finish_to_start")),
            SP.UpsertCommitment(CE(str(u()), b2_id, aw, 20, W2, W2_E)),
            SP.ShiftWorkWindow(w2, 7, False),
            SP.InjectRTFeedback("work_delay", work_id=w2, delay_days=3),
        )
    )
    ops = cast(list[JsonValue], patch_codec.encode_patch(patch))
    res = _cc(db, ea, sa, "propose_graph_patch", {"goal_id": gid, "ops": ops})
    joined = "\n".join(str(x) for x in cast(list[Any], res["plain_summary"]))
    kw1 = (
        "拆分为 2 项",
        "老带新结对建议",
        "其他部门成员（细节已隐藏）",
        "协作邀请",
        "延期影响提示",
        "先后顺序",
    )
    assert all(w in joined for w in kw1)
    assert all(
        s not in joined
        for s in (
            W1.isoformat(),
            W1_E.isoformat(),
            W2.isoformat(),
            W2_E.isoformat(),
            "20%",
        )
    )
    _hide(env, res)
    assert _INTERNAL_TERM_RE.search(json.dumps(res, ensure_ascii=False)) is None
    wh_op = [
        {
            "op": "upsert_commitment",
            "commitment": {
                "commitment_id": str(u()),
                "person_id": b1_id,
                "work_id": w2,
                "allocation_percent": 35,
                "start_date": W2.isoformat(),
                "end_date": W2_E.isoformat(),
            },
        }
    ]
    wh_res = _cc(db, ea, sa, "propose_graph_patch", {"goal_id": gid, "ops": wh_op})
    assert wh_res["verdict"] == "withheld" and wh_res["feasibility"]["withheld"] is True
    assert wh_res["plain_summary"] == [
        "部分跨部门明细按隐私策略已扣留，暂不展示个人级调整摘要。"
    ]
    _hide(env, wh_res)
    assert "35%" not in json.dumps(wh_res, ensure_ascii=False)
    assert W2.isoformat() not in json.dumps(wh_res["plain_summary"], ensure_ascii=False)
    rem = SP.GraphPatch(
        ops=(
            SP.RemoveWork(w1),
            SP.MergeWorks((w1, w2), wn(str(u()), "合并")),
            SP.RemoveRelation(str(u())),
            SP.RemoveCommitment(str(u())),
            SP.InjectRTFeedback("load_change"),
        )
    )
    enc = cast(list[JsonValue], patch_codec.encode_patch(rem))
    vis_ds = collab_tools.cp.VisibilityMode.DEPARTMENT_SCOPED
    a10 = "\n".join(
        collab_tools._plain_op_summary(
            [*enc, {"op": "custom_x", "redacted": True}, *wh_op],
            ea,
            vis_ds,
            {},
            {w1: "接口", w2: "联调"},
        )
    )
    kw2 = (
        "移除工作项：接口",
        "合并为协作工作：合并",
        "解除协作",
        "取消一项",
        "负荷调整",
        "其他部门协作调整（细节已隐藏）",
        "其他部门成员（细节已隐藏） 参与「联调」（其他部门的细节已隐藏）",
    )
    assert all(w in a10 for w in kw2)
    assert "35%" not in a10 and W2.isoformat() not in a10
    assert _INTERNAL_TERM_RE.search(a10) is None
    for bad in ([{"op": "bad"}], [{"op": "remove_work", "work_id": str(u())}]):
        pargs: dict[str, JsonValue] = {"goal_id": gid, "ops": bad}
        err = _cc(db, ea, sa, "propose_graph_patch", pargs)
        assert "error" in err and _INTERNAL_TERM_RE.search(json.dumps(err)) is None
        with pytest.raises(HTTPException) as exc:
            collab_tools.call_collab_function(db, ea, "propose_graph_patch", pargs)
        assert exc.value.status_code == 422
    empty = _cc(db, ea, sa, "propose_graph_patch", {"goal_id": gid, "ops": []})
    assert "error" in empty and _freeze(db, env.oid) == snap


def test_c4_solve_schedule_visibility_redaction_and_open_handoff(
    db: Session, env: _Env
) -> None:
    from sqlalchemy import delete

    CG, CW, CC = cm.CollabGoal, cm.CollabWork, cm.CollabCommitment
    sgid, fgid, sw1, sw2, ow1, ow2 = u(), u(), u(), u(), u(), u()
    rq = [{"key": "backend", "minimum_level": "routine", "required": True}]
    fe_rq = [{"key": "frontend", "minimum_level": "routine", "required": True}]
    gc = "id title target_start target_end status owner_user_id"
    wc = "id goal_id title window_start window_end required_capabilities headcount allocation_percent"
    own_uid = env.users["owner"][0]
    _ins(
        db,
        env.oid,
        CG,
        gc,
        (sgid, "联合求解", W2, W2_E, cm.GoalStatus.ACTIVE, own_uid),
        (fgid, "无关来源", W2, W2_E, cm.GoalStatus.ACTIVE, own_uid),
    )
    _ins(
        db,
        env.oid,
        CW,
        wc,
        (sw1, sgid, "核心A", W2, W2_E, rq, 1, 30),
        (ow1, fgid, "前端A", W2, W2_E, fe_rq, 1, 20),
        (ow2, fgid, "前端B", W2, W2_E, fe_rq, 1, 20),
    )
    db.commit()
    try:
        snap, gid = _freeze(db, env.oid), str(sgid)
        _mode(db, env.oid, True, "department_scoped")
        ea = _p(db, env, "emp_a")
        sa = _s(db, ea)

        def chk_wh(r: dict[str, Any]) -> None:
            assert (
                r["status"] == "withheld"
                and r["withheld"] is True
                and r["has_redacted_cross_department"] is True
            )
            assert r["total_delay_weeks"] is None and "扣留" in r["message"]
            for k in "filled_work_ids unfilled_work_ids schedule_phases work_shifts assignments suggested_ops".split():
                assert r[k] == []
            _hide(env, r)

        sc_wh = _cc(db, ea, sa, "solve_schedule", {"goal_id": gid})
        chk_wh(sc_wh)
        assert not _INTERNAL_TERM_RE.search(json.dumps(sc_wh, ensure_ascii=False))
        assert _freeze(db, env.oid) == snap
        chk_wh(_cc(db, ea, sa, "solve_schedule", {"goal_id": str(fgid)}))
        _ins(
            db,
            env.oid,
            CC,
            "goal_id work_id employee_id allocation_percent start_date end_date",
            (sgid, sw1, env.users["emp_b1"][1], 30, W2, W2_E),
        )
        db.commit()
        chk_wh(_cc(db, ea, sa, "solve_schedule", {"goal_id": gid}))
        db.exec(delete(CC).where(col(CC.goal_id) == sgid))
        db.exec(delete(CW).where(col(CW.id) == sw1))
        _ins(db, env.oid, CW, wc, (sw2, sgid, "核心双人", W2, W2_E, rq, 2, 30))
        db.commit()
        snap2 = _freeze(db, env.oid)
        dual = _cc(db, ea, sa, "solve_schedule", {"goal_id": gid})
        assert dual["status"] == "solved" and not dual["withheld"]
        assert dual["has_redacted_cross_department"] and not dual["suggested_ops"]
        a0 = dual["assignments"][0]
        assert len(dual["assignments"]) == 1 and a0["person_redacted"] is True
        assert a0["person_id"] == "redacted"
        for k in ("person_name", "allocation_percent", "start_date", "end_date"):
            assert a0[k] is None
        _hide(env, dual)
        assert _freeze(db, env.oid) == snap2
        for w_rq, wh in (
            ([{**rq[0], "key": "ops", "required": False}], True),
            ([{**rq[0], "required": False}], False),
            ([], False),
        ):
            db.exec(delete(CW).where(col(CW.goal_id) == sgid))
            _ins(db, env.oid, CW, wc, (u(), sgid, "可选", W2, W2_E, w_rq, 2, 30))
            db.commit()
            ro = _cc(db, ea, sa, "solve_schedule", {"goal_id": gid})
            if wh:
                chk_wh(ro)
            else:
                assert ro["status"] == "solved" and not ro["withheld"]
                assert ro["has_redacted_cross_department"]
        snap2 = _freeze(db, env.oid)
        _mode(db, env.oid, True, "open")
        own, reads = _p(db, env, "owner"), set[str]()
        so = _s(db, own)
        s_arg: dict[str, Any] = {
            "function": "solve_schedule",
            "arguments": {"goal_id": gid},
        }
        opened = tools.call(
            db, own, so, [], "coordination", s_arg, on_collab_read=reads.update
        )
        assert isinstance(opened, dict) and opened["status"] == "solved"
        assert not opened["withheld"] and len(opened["suggested_ops"]) >= 2 and reads
        p_arg = {"goal_id": gid, "ops": opened["suggested_ops"]}
        pv = _cc(db, own, so, "propose_graph_patch", p_arg)
        assert "error" not in pv and pv["plain_summary"]
        assert _freeze(db, env.oid) == snap2
    finally:
        _mode(db, env.oid, True, "department_scoped")
        for m, c in ((CC, CC.goal_id), (CW, CW.goal_id), (CG, CG.id)):
            db.exec(delete(m).where(col(c).in_((sgid, fgid))))
        db.commit()


def test_c5_solve_schedule_incomplete_error_deterministic(
    db: Session, env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mode(db, env.oid, True, "department_scoped")
    snap, own = _freeze(db, env.oid), _p(db, env, "owner")
    so, gid = _s(db, own), str(env.gid)

    def _boom(*_a: Any, **_kw: Any) -> Any:
        raise sc.SolverIncompleteError("deterministic timeout")

    monkeypatch.setattr(sc.CpSatGraphSolver, "solve", _boom)
    res = _cc(db, own, so, "solve_schedule", {"goal_id": gid})
    assert "error" not in res and res["status"] == "incomplete"
    assert res["suggested_ops"] == [] and res["filled_work_ids"] == []
    assert set(res["unfilled_work_ids"]) == {str(env.w1), str(env.w2)}
    assert "未做任何写入" in res["message"]
    assert _INTERNAL_TERM_RE.search(json.dumps(res, ensure_ascii=False)) is None
    assert _freeze(db, env.oid) == snap


def test_submit_metadata_only_is_not_a_plan(db: Session, env: _Env) -> None:
    _mode(db, env.oid, True, "open")
    snap, p = _freeze(db, env.oid), _p(db, env, "owner")
    try:
        ops: list[JsonValue] = [{"op": "patch_meta", "note": "Review next week"}]
        arg: dict[str, JsonValue] = {"goal_id": str(env.gid), "ops": ops}
        assert "error" in _cc(db, p, _s(db, p), "submit_patch_for_confirmation", arg)
        assert _freeze(db, env.oid) == snap
    finally:
        _mode(db, env.oid, True, "department_scoped")


def _cmt_op(pid: str, wid: str, pct: int) -> dict[str, JsonValue]:
    return {
        "op": "upsert_commitment",
        "commitment": {
            "commitment_id": str(u()),
            "person_id": pid,
            "work_id": wid,
            "allocation_percent": pct,
            "start_date": W2.isoformat(),
            "end_date": W2_E.isoformat(),
        },
    }


def _sp(
    db: Session,
    p: Principal,
    se: Any,
    cards: list[schemas.Message],
    gid: str,
    **a: Any,
) -> dict[str, Any]:
    arg = {
        "function": "submit_patch_for_confirmation",
        "arguments": {"goal_id": gid, **a},
    }
    res = tools.call(db, p, se, cards, "coordination", arg)
    assert isinstance(res, dict)
    return res


def _rel_op(src: str, dst: str, wid: str) -> dict[str, JsonValue]:
    return {
        "op": "add_relation",
        "relation": {
            "relation_id": str(u()),
            "relation_type": "person_collaboration",
            "kind": "mentor_review",
            "source_id": src,
            "target_id": dst,
            "work_id": wid,
        },
    }


def test_c2_submit_patch_draft_link_note_and_im_delivery(
    db: Session, env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "FRONTEND_HOST", "https://orgpace.invalid")
    _mode(db, env.oid, True, "open")
    own, snap, cards = (
        _p(db, env, "owner"),
        _freeze(db, env.oid),
        list[schemas.Message](),
    )
    so, gid, w2 = _s(db, own), str(env.gid), str(env.w2)
    b1, ea_id = str(env.users["emp_b1"][1]), str(env.users["emp_a"][1])

    blk = _sp(db, own, so, cards, gid, ops=[_cmt_op(b1, w2, 75)], allow_elastic=False)
    assert (
        "error" in blk
        and blk.get("hard_findings")
        and not cards
        and _freeze(db, env.oid) == snap
    )

    ok_ops: list[JsonValue] = [_cmt_op(b1, w2, 60), _rel_op(b1, ea_id, w2)]
    g_only = _sp(
        db,
        own,
        so,
        cards,
        gid,
        ops=ok_ops,
        note="请参考 WorldGraph / GraphPatch 优先联调",
        allow_elastic=True,
    )
    draft_card = cards[-1]
    assert isinstance(draft_card, schemas.CapacityCard)
    assert (
        g_only["status"] == "pending"
        and g_only["detail_link"]["href"]
        == f"/collab?goal={gid}&draft={g_only['card_id']}"
        and str(draft_card.card_id) == g_only["card_id"]
        and draft_card.actions == []
        and draft_card.arguments["goal_id"] == gid
        and draft_card.arguments["allow_elastic"] is True
        and draft_card.arguments["note"] == "请参考 协作排期 / 协作方案 优先联调"
        and _INTERNAL_TERM_RE.search(draft_card.model_dump_json()) is None
        and _freeze(db, env.oid) == snap
    )

    for bad_pid in (str(u()), str(env.p_rej)):
        n0 = len(cards)
        assert (
            "error"
            in _sp(
                db,
                own,
                so,
                cards,
                gid,
                ops=ok_ops,
                allow_elastic=True,
                patch_id=bad_pid,
            )
            and len(cards) == n0
        )
    assert _freeze(db, env.oid) == snap

    real_pid = u()
    _ins(
        db,
        env.oid,
        cm.CollabPatch,
        "id goal_id kind status ops proposed_by_user_id hold_expires_at",
        (
            real_pid,
            env.gid,
            cm.PatchKind.PROPOSE,
            cm.PatchStatus.PENDING,
            patch_codec.encode_patch(patch_codec.decode_patch(ok_ops)),
            env.users["owner"][0],
            utc_now() + commit_gate.HOLD_DURATION,
        ),
    )
    db.commit()
    try:
        sp_snap = _freeze(db, env.oid)
        sub = _sp(
            db,
            own,
            so,
            cards,
            gid,
            ops=ok_ops,
            note="请优先联调",
            allow_elastic=True,
            patch_id=str(real_pid),
        )
        assert (
            sub["status"] == "pending"
            and sub["detail_link"]["href"] == f"/collab?goal={gid}&patch={real_pid}"
            and _freeze(db, env.oid) == sp_snap
        )
        assert (
            "error"
            in _sp(
                db,
                own,
                so,
                cards,
                gid,
                ops=[{"op": "shift_work_window", "work_id": w2, "delta_days": 0}],
                patch_id=str(real_pid),
            )
            and _freeze(db, env.oid) == sp_snap
        )
        pt_row = db.get(cm.CollabPatch, real_pid)
        assert pt_row is not None
        for exp in (utc_now() - timedelta(minutes=1), None):
            pt_row.hold_expires_at = exp
            db.add(pt_row)
            db.commit()
            n_exp, exp_snap = len(cards), _freeze(db, env.oid)
            assert (
                "error"
                in _sp(
                    db,
                    own,
                    so,
                    cards,
                    gid,
                    ops=ok_ops,
                    allow_elastic=True,
                    patch_id=str(real_pid),
                )
                and len(cards) == n_exp
                and _freeze(db, env.oid) == exp_snap
            )
    finally:
        db.exec(delete(cm.CollabPatch).where(col(cm.CollabPatch.id) == real_pid))
        db.commit()

    card = cards[-1]
    assert (
        isinstance(card, schemas.CapacityCard)
        and card.kind == "collab_patch"
        and card.actions == []
    )
    txt, offered = rendering.render(card)
    links, expected_url = (
        rendering.plan_links(card),
        f"https://orgpace.invalid/collab?goal={gid}&patch={real_pid}",
    )
    assert (
        offered == []
        and links == [("前往网页协作工作台确认", expected_url)]
        and "老带新结对建议" in txt
        and "负荷调整" in txt
    )
    assert (
        _INTERNAL_TERM_RE.search(txt) is None
        and _INTERNAL_TERM_RE.search(card.model_dump_json()) is None
    )

    async def send_both() -> tuple[dict[str, Any], dict[str, Any]]:
        caps: dict[str, list[dict[str, Any]]] = {"feishu": [], "slack": []}

        def tr(pf: str) -> httpx.MockTransport:
            def _h(req: httpx.Request) -> httpx.Response:
                if pf == "feishu" and "/auth/" in req.url.path:
                    return httpx.Response(
                        200,
                        json={"code": 0, "tenant_access_token": "t", "expire": 7200},
                    )
                caps[pf].append(json.loads(req.content))
                ok = (
                    {"code": 0, "data": {"message_id": "fm"}}
                    if pf == "feishu"
                    else {"ok": True, "ts": "1.1"}
                )
                return httpx.Response(200, json=ok)

            return httpx.MockTransport(_h)

        fa = Feishu(env.oid, {"app_id": "a", "app_secret": "s"})
        sa_ = Slack(env.oid, {"app_token": "xapp-1", "bot_token": "xoxb-1"})
        await fa.client.aclose()
        await sa_.client.aclose()
        fa.client = httpx.AsyncClient(
            base_url="https://open.feishu.cn/open-apis/", transport=tr("feishu")
        )
        sa_.client = httpx.AsyncClient(
            base_url="https://slack.com/api/", transport=tr("slack")
        )
        try:
            for pf, cid, ad in (
                (cast(Any, "feishu"), "fc", fa),
                (cast(Any, "slack"), "sc", sa_),
            ):
                rp = actions.Reply(
                    store.create_session(db, own, pf).id,
                    schemas.TurnResponse(messages=[card]),
                )
                await actions.deliver(
                    db,
                    own,
                    Event(env.oid, pf, f"e-{pf}", external_chat_id=cid),
                    f"{pf}-id",
                    rp,
                    ad,
                )
        finally:
            await fa.close()
            await sa_.close()
        return caps["feishu"][0], caps["slack"][0]

    fb, sb = asyncio.run(send_both())
    fb_elems = json.loads(fb["content"])["elements"]
    assert len(fb_elems) == 2 and fb_elems[1]["actions"][0]["url"] == expected_url
    assert (
        sb["blocks"][1]["elements"][0]["action_id"] == "im_link_0"
        and sb["blocks"][1]["elements"][0]["url"] == expected_url
    )
    assert (
        _INTERNAL_TERM_RE.search(fb["content"]) is None
        and _INTERNAL_TERM_RE.search(json.dumps(sb, ensure_ascii=False)) is None
    )
    assert not db.exec(select(ImAction).where(ImAction.org_id == env.oid)).all()


def test_submit_draft_preserves_sanitized_meta_note(db: Session, env: _Env) -> None:
    _mode(db, env.oid, True, "open")
    p = _p(db, env, "owner")
    gid, wid = str(env.gid), str(env.w2)
    b1, ea = (str(env.users[k][1]) for k in ("emp_b1", "emp_a"))
    ops: list[JsonValue] = [
        {"op": "patch_meta", "note": "请优先安排 GraphPatch 复核"},
        _cmt_op(b1, wid, 60),
        _rel_op(b1, ea, wid),
    ]
    cards: list[schemas.Message] = []
    res = _sp(db, p, _s(db, p), cards, gid, ops=ops, allow_elastic=True)
    assert res["status"] == "pending"
    card = cards[-1]
    assert isinstance(card, schemas.CapacityCard)
    assert card.arguments["note"] == "请优先安排 协作方案 复核"
    assert all(
        op.get("op") != "patch_meta"
        for op in cast(list[dict[str, Any]], card.arguments["ops"])
    )
    assert any(
        f.label == "补充说明" and f.value == card.arguments["note"] for f in card.fields
    )
    assert _INTERNAL_TERM_RE.search(card.model_dump_json()) is None


def test_c3_submit_patch_department_scoped_and_redacted_card(
    db: Session, env: _Env
) -> None:
    _mode(db, env.oid, True, "department_scoped")
    ea, snap, cards = (
        _p(db, env, "emp_a"),
        _freeze(db, env.oid),
        list[schemas.Message](),
    )
    sa, gid, w2 = _s(db, ea), str(env.gid), str(env.w2)
    b1, b2, ea_id = (str(env.users[k][1]) for k in ("emp_b1", "emp_b2", "emp_a"))

    wh_outs: list[dict[str, Any]] = []
    for pct in (20, 95):
        n0 = len(cards)
        wh = _sp(db, ea, sa, cards, gid, ops=[_cmt_op(b1, w2, pct)])
        assert (
            "error" in wh
            and wh.get("withheld") is True
            and wh.get("hard_findings") == []
            and len(cards) == n0
        )
        _hide(env, wh)
        wh_outs.append(wh)
    assert wh_outs[0] == wh_outs[1]

    ds_sub = _sp(
        db,
        ea,
        sa,
        cards,
        gid,
        ops=[_cmt_op(b1, w2, 60), _rel_op(b1, ea_id, w2), _cmt_op(b2, w2, 20)],
        note="RelationEdge / CommitmentEdge 提示",
        allow_elastic=True,
    )
    ds_card = cards[-1]
    assert isinstance(ds_card, schemas.CapacityCard)
    assert (
        ds_sub["status"] == "pending"
        and ds_sub["detail_link"]["href"]
        == f"/collab?goal={gid}&draft={ds_sub['card_id']}"
        and ds_card.arguments["allow_elastic"] is True
        and ds_card.arguments["note"] == "协作关联 / 协作安排 提示"
    )
    ds_txt, ds_off = rendering.render(ds_card)
    assert (
        ds_off == []
        and "其他部门成员（细节已隐藏）" in ds_txt
        and _INTERNAL_TERM_RE.search(ds_txt) is None
    )
    for secret in (W2.isoformat(), W2_E.isoformat(), "60%", "20%"):
        assert secret not in ds_txt
        assert secret not in json.dumps(ds_sub["summary"], ensure_ascii=False)
    assert any(
        isinstance(op.get("commitment"), dict)
        and op["commitment"].get("person_id") == "redacted"
        and op["commitment"].get("person_redacted") is True
        and "start_date" not in op["commitment"]
        and "allocation_percent" not in op["commitment"]
        for op in cast(list[dict[str, Any]], ds_card.arguments["ops"])
    )
    assert (
        _INTERNAL_TERM_RE.search(ds_card.model_dump_json()) is None
        and _freeze(db, env.oid) == snap
    )
    _hide(env, ds_card.model_dump(mode="json"))
    _hide(env, ds_txt)


@pytest.mark.parametrize(
    ("kind", "extra"),
    [
        ("leave", {"week_start": W2.isoformat(), "capacity_deduction_percent": 20}),
        ("load_change", {"week_start": W2.isoformat(), "other_percent": 30}),
        ("person_offboard", {}),
    ],
)
def test_c2_submit_patch_rejects_non_committable_sandbox_feedback(
    db: Session, env: _Env, kind: str, extra: dict[str, JsonValue]
) -> None:
    _mode(db, env.oid, True, "open")
    p, snap, cards = _p(db, env, "owner"), _freeze(db, env.oid), list[schemas.Message]()
    ops: list[JsonValue] = [
        {
            "op": "inject_rt_feedback",
            "kind": kind,
            "person_id": str(env.users["emp_b1"][1]),
            **extra,
        }
    ]
    res = _sp(db, p, _s(db, p), cards, str(env.gid), ops=ops)
    assert "error" in res
    assert f"rt_feedback_{kind}" in (res.get("non_committable_codes") or [])
    assert cards == [] and _freeze(db, env.oid) == snap


@pytest.mark.parametrize("platform", ["feishu", "slack"])
def test_c4_forged_im_callbacks_and_scope_shrink_blocked(
    db: Session, env: _Env, platform: str
) -> None:
    _mode(db, env.oid, True, "open")
    owner, pf = _p(db, env, "owner"), cast(Any, platform)
    assert owner.employee_id is not None
    sess, CC, CA = (
        store.create_session(db, owner, pf, "chat-1", "bot-1"),
        schemas.CapacityCard,
        schemas.CapacityAction,
    )
    card = CC(
        kind="collab_patch",
        title="协作方案确认",
        content="请网页确认",
        arguments={"goal_id": str(env.gid)},
        actions=[],
        detail_link=schemas.CardLink(
            label="前往网页协作工作台确认", href=f"/collab?goal={env.gid}"
        ),
    )
    leave_cid, ia_cid, ic_cid, in_cid = u(), u(), u(), u()
    leave_card, ia_card, ic_card, in_card = [
        CC(
            card_id=cid,
            kind="leave",
            title="请假",
            content="确认",
            arguments={"dates": [wk.isoformat()]},
            actions=[CA(action="confirm_capacity", card_id=cid)],
        )
        for cid, wk in ((leave_cid, W2), (ia_cid, W1), (ic_cid, W1), (in_cid, W1))
    ]
    sc = store.session_scope(db, owner)
    sc["collab_read_employee_ids"] = [str(env.users["emp_b1"][1])]
    core._save(db, sess, [card, leave_card], principal=owner, scope=sc)
    core._save(
        db,
        sess,
        [ia_card],
        principal=owner,
        scope={k: v for k, v in sc.items() if k != "is_org_admin"},
    )
    core._save(
        db,
        sess,
        [ic_card],
        principal=owner,
        scope={k: v for k, v in sc.items() if k != "capacity_enabled"},
    )
    store.append_message(
        db,
        sess,
        "assistant",
        {
            **schemas.TurnResponse(messages=[in_card], steps=[]).model_dump(
                mode="json"
            ),
            "scope": None,
        },
    )
    db.commit()
    rows = [
        ImAction(
            token=f"{px}-{u().hex[:12]}",
            org_id=env.oid,
            platform=pf,
            bot_identity="bot-1",
            employee_id=owner.employee_id or env.users["owner"][1],
            session_id=sess.id,
            external_chat_id="chat-1",
            message_id=mid,
            action={"action": a, "card_id": str(cid)},
            expires_at=datetime(2099, 1, 1, tzinfo=UTC),
        )
        for px, mid, a, cid in (
            ("f", "m1", "confirm_collab_patch", card.card_id),
            ("c", "m1", "confirm_capacity", card.card_id),
            ("l", "m2", "confirm_capacity", leave_cid),
            ("ia", "m3", "confirm_capacity", ia_cid),
            ("ic", "m4", "confirm_capacity", ic_cid),
            ("in", "m5", "confirm_capacity", in_cid),
        )
    ]
    db.add_all(rows)
    db.commit()
    forged, forged_cap, leave_row, ia_row, ic_row, in_row = rows
    snap = _freeze(db, env.oid)

    def cb(p: Any, r: ImAction, mid: str, kw: str) -> None:
        ev = Event(
            env.oid,
            pf,
            f"ev-{u().hex[:6]}",
            "u1",
            "chat-1",
            True,
            callback_id="cb",
            token=r.token,
            message_id=mid,
        )
        res = actions.callback(db, p, ev, "bot-1")
        db.refresh(r)
        assert (
            isinstance(res, str)
            and kw in res
            and r.consumed_at is None
            and _freeze(db, env.oid) == snap
        )

    try:
        for row in (forged, forged_cap):
            cb(owner, row, "m1", "网页")
        for act_name in ("confirm_capacity", "cancel_capacity"):
            with pytest.raises(HTTPException) as exc:
                core.act(
                    db,
                    owner,
                    sess.id,
                    CA(action=cast(Any, act_name), card_id=card.card_id),
                )
            assert exc.value.status_code == 403 and _freeze(db, env.oid) == snap
        failed = capacity_assistant.act(
            db, owner, sess, [card], CA(action="confirm_capacity", card_id=card.card_id)
        )
        assert (
            failed.status == "failed"
            and failed.result
            and "网页" in failed.result
            and _freeze(db, env.oid) == snap
        )
        for inc_row, mid in ((ia_row, "m3"), (ic_row, "m4"), (in_row, "m5")):
            cb(owner, inc_row, mid, "权限")
        cb(replace(owner, managed_department_ids=frozenset()), leave_row, "m2", "权限")
        _mode(db, env.oid, True, "department_scoped")
        cb(owner, leave_row, "m2", "权限")
    finally:
        _mode(db, env.oid, True, "department_scoped")
        db.exec(delete(ImAction).where(col(ImAction.org_id) == env.oid))
        db.commit()


def test_r2_b1_b3_bot_draft_payload_isolated(db: Session, env: _Env) -> None:
    _mode(db, env.oid, True, "department_scoped")
    ea = _p(db, env, "emp_a")
    sa, gid, w2 = _s(db, ea), str(env.gid), str(env.w2)
    b1, b2, ea_id = (str(env.users[k][1]) for k in ("emp_b1", "emp_b2", "emp_a"))
    rel = _rel_op(b1, ea_id, w2)
    cast(dict[str, Any], rel["relation"])["source_person_name"] = "伪造他部"
    cards: list[schemas.Message] = []
    ops = [_cmt_op(b1, w2, 20), _cmt_op(b2, w2, 20), rel]
    res = _sp(db, ea, sa, cards, gid, ops=ops)
    c = cards[-1]
    assert isinstance(c, schemas.CapacityCard) and c._collab_draft_payload is not None
    assert "伪造他部" not in c.model_dump_json()
    _hide(env, json.loads(c.model_dump_json()))
    saved = core._save(db, sa, cards, None, ea).model_dump_json()
    assert "collab_draft_payloads" not in saved
    pl = store.list_messages(db, ea, sa.id)[0].payload
    assert isinstance(pl, dict) and "collab_draft_payloads" not in pl
    _hide(env, pl)
    got = store.resolve_collab_draft_card(db, ea, UUID(str(res["card_id"])))
    assert got is not None and got[1] is not None and got[1]["goal_id"] == gid


def test_d1_2_retired_legacy_tools_explicitly_rejected(db: Session, env: _Env) -> None:
    from app.i18n import use_locale

    _mode(db, env.oid, True, "open")
    snap = _freeze(db, env.oid)
    legacy_top_level = (
        "prepare_plan_proposal",
        "prepare_demand",
        "prepare_demand_reply",
        "prepare_demand_response",
        "prepare_extension_request",
        "capacity_reference",
        "list_demands",
        "get_demand",
        "get_demand_basis",
        "list_my_assignments",
        "prepare_project_draft",
        "list_projects",
        "get_project",
    )
    legacy_coord_fns = (
        "assess_cross_department_feasibility",
        "read_coordination_context",
        "inspect_capacity",
        "search_qualified_candidates",
        "simulate_plan",
        "compare_plan_options",
        "get_approval_status",
        "prepare_project_draft",
        "list_projects",
        "get_project",
    )
    for role in ("admin", "owner", "emp_a"):
        p = _p(db, env, role)
        for ch in ("web", "feishu", "slack"):
            sess = _s(db, p, ch)
            for tool_name in legacy_top_level:
                cards: list[schemas.Message] = []
                res = tools.call(db, p, sess, cards, tool_name, {})
                assert isinstance(res, dict) and "error" in res
                assert "inspect_people" in str(res["error"])
                assert "submit_patch_for_confirmation" in str(res["error"])
                assert not cards
            for fn_name in legacy_coord_fns:
                cards = []
                res = tools.call(
                    db, p, sess, cards, "coordination", {"function": fn_name}
                )
                assert isinstance(res, dict) and "error" in res
                assert "inspect_people" in str(res["error"])
                assert "submit_patch_for_confirmation" in str(res["error"])
                assert not cards
    with use_locale("en"):
        p = _p(db, env, "owner")
        sess = _s(db, p, "web")
        en_err = tools.call(
            db, p, sess, [], "coordination", {"function": "simulate_plan"}
        )
        assert isinstance(en_err, dict) and "retired" in str(en_err["error"])
        assert "inspect_people" in str(en_err["error"])
    assert _freeze(db, env.oid) == snap


def test_d1b_4_no_production_env_backdoor_and_4step_prompt_contract(
    db: Session, env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    for mod in (tools, prompts):
        assert not hasattr(mod, "_PHASE5A_LEGACY_BOT_TOOLS_TEST_COMPAT")
        src = inspect.getsource(mod)
        assert "os.environ" not in src and "os.getenv" not in src
    monkeypatch.setenv("PHASE5A_LEGACY_BOT_TOOLS_TEST_COMPAT", "1")
    _mode(db, env.oid, True, "open")
    p = _p(db, env, "owner")
    names = {t.name for t in tools.definitions(p, db=db, channel="web")}
    assert "prepare_plan_proposal" not in names
    assert "prepare_demand" not in names

    pr = prompts.system_prompt(db, p, "web")
    for expected in (
        "inspect_people",
        "new_goal",
        "propose_graph_patch",
        "bottlenecks",
        "mentor_review",
        "patch_group",
        "submit_patch_for_confirmation",
        "所有确认与方案接受仅限网页端完成",
        "get_my_workload",
        "prepare_workload_request",
        "prepare_leave",
        "get_named_workload",
        "prepare_team_workload",
        "get_forecast_config",
        "prepare_forecast_policy",
        "prepare_forecast_event",
    ):
        assert expected in pr
    for legacy in (
        "assess_cross_department_feasibility",
        "simulate_plan",
        "prepare_plan_proposal",
        "prepare_demand",
        "prepare_project_draft",
        "list_demands",
        "read_coordination_context",
        "prepare_extension_request",
    ):
        assert legacy not in pr

    _mode(db, env.oid, False)
    try:
        off = prompts.system_prompt(db, p, "web")
        assert "规划与负荷功能未开启" in off
        assert "inspect_people" not in off
    finally:
        _mode(db, env.oid, True)


def test_b2_retired_project_draft_does_not_swallow_planning_reply(
    db: Session, env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from threading import Event as ThreadEvent
    from types import SimpleNamespace

    from app.domains.model import pi_client

    _mode(db, env.oid, True, "open")
    owner = _p(db, env, "owner")
    sess = _s(db, owner, "web")
    ws, we = W2.isoformat(), W2_E.isoformat()
    streamed: list[str] = []
    tool_results: list[tuple[str, Any]] = []

    monkeypatch.setattr(
        core,
        "read_setting",
        lambda _db, _oid: SimpleNamespace(enabled=True, model="synthetic"),
    )
    monkeypatch.setattr(
        core,
        "model_config",
        lambda _setting: pi_client.PiModelConfig(
            provider="openai-compatible",
            api="openai-completions",
            id="synthetic",
            baseUrl="http://127.0.0.1/v1",
        ),
    )

    def fake_run_turn(*_args: Any, **kwargs: Any) -> pi_client.TurnResult:
        on_tool = kwargs["on_tool_call"]
        retired_res = on_tool(
            "coordination", {"function": "prepare_project_draft", "arguments": {}}
        )
        tool_results.append(("prepare_project_draft", retired_res))
        ip_res = on_tool(
            "coordination",
            {
                "function": "inspect_people",
                "arguments": {"window_start": ws, "window_end": we},
            },
        )
        tool_results.append(("inspect_people", ip_res))
        turn_stream = kwargs.get("stream")
        if turn_stream is not None:
            turn_stream.on_text("已读取协作规划事实")
        return pi_client.TurnResult(
            text="已读取协作规划事实",
            stop_reason="stop",
            model_calls=2,
            tool_calls=2,
            session_state={"version": 1, "messages": []},
        )

    monkeypatch.setattr(core.pi_client, "run_turn", fake_run_turn)
    stream = pi_client.TurnStream(
        run_id="b2-regression",
        on_text=streamed.append,
        on_tool=lambda *_a: None,
        cancelled=ThreadEvent(),
    )
    resp = core.turn(db, owner, sess.id, "帮我规划一个协作项目", stream=stream)

    assert "error" in tool_results[0][1]
    assert "inspect_people" in str(tool_results[0][1]["error"])
    assert "error" not in tool_results[1][1]
    assert streamed == ["已读取协作规划事实"]
    assert all(getattr(m, "type", None) != "project_draft_card" for m in resp.messages)
    texts = [m.text for m in resp.messages if isinstance(m, schemas.TextMessage)]
    assert texts == ["已读取协作规划事实"]
    assert "已停用" not in "\n".join(texts)


def _wop(
    gid: str = "g1", wid: str = "nw1", drop: str = "", **kw: Any
) -> dict[str, JsonValue]:
    base: dict[str, Any] = {
        "work_id": wid,
        "goal_id": gid,
        "title": "联调",
        "deliverable": "交付",
        "window_start": W2.isoformat(),
        "window_end": W2_E.isoformat(),
        **kw,
    }
    base.pop(drop, None)
    return {"op": "add_work", "work": base}


def _rel(wid: str | None, src: str = "w1", dst: str = "w2") -> dict[str, JsonValue]:
    r: dict[str, Any] = {
        "relation_id": str(u()),
        "relation_type": "work_dependency",
        "source_id": src,
        "target_id": dst,
        "kind": "finish_to_start",
        "work_id": wid,
    }
    return {"op": "add_relation", "relation": r}


def test_nere1987_ops_schema_and_sanitized_diagnostics(db: Session, env: _Env) -> None:
    _mode(db, env.oid, True, "open")
    own = _p(db, env, "owner")
    sa, gid = _s(db, own), str(env.gid)
    cases: list[tuple[list[JsonValue], tuple[str, ...], tuple[str, ...]]] = [
        ([_wop(drop="deliverable")], ("ops[0](add_work).work.deliverable",), ()),
        (
            [{"op": "remove_work", "work_id": "w1", "绝密员工张三": "secret"}],
            ("ops[0](remove_work)", "unexpected extra field"),
            ("绝密员工张三", "secret"),
        ),
        (
            [_wop(work_kind="绝密工种李四")],
            ("ops[0](add_work).work.work_kind", "execution"),
            ("绝密工种李四",),
        ),
        (
            [_wop(window_start="非日期王五")],
            ("ops[0](add_work).work.window_start", "YYYY-MM-DD"),
            ("非日期王五",),
        ),
        (
            [_rel("绝密工作标题赵六")],
            ("ops[0](add_relation).relation", "work_dependency"),
            ("绝密工作标题赵六",),
        ),
        (
            [{"op": "秘密操作孙七", "work_id": "w1"}],
            ("ops[0].op", "add_work"),
            ("秘密操作孙七",),
        ),
    ]
    for bad_ops, expected_diag, forbidden in cases:
        err = _cc(db, own, sa, "propose_graph_patch", {"goal_id": gid, "ops": bad_ops})
        err_text = str(err.get("error", ""))
        assert err_text and err_text != "协作方案格式有误，请核对后重试"
        assert all(tok in err_text for tok in expected_diag)
        assert all(secret not in err_text for secret in forbidden)
        with pytest.raises(HTTPException) as exc:
            collab_tools.call_collab_function(
                db, own, "propose_graph_patch", {"goal_id": gid, "ops": bad_ops}
            )
        assert exc.value.status_code == 422


def test_nere1987_combined_planning_ops_roundtrip_and_confirm_card(
    db: Session, env: _Env
) -> None:
    _mode(db, env.oid, True, "open")
    own = _p(db, env, "owner")
    all_ops = tuple(patch_codec._OP_NAMES.values())
    for fn in (
        "propose_graph_patch",
        "submit_patch_for_confirmation",
        "analyze_output",
    ):
        sj = json.dumps(
            collab_tools.COLLAB_COORDINATION_FUNCTIONS[fn], ensure_ascii=False
        )
        assert _INTERNAL_TERM_RE.search(sj) is None and all(op in sj for op in all_ops)
    assert all(op in prompts._collab_capacity_prompt(own) for op in all_ops)
    sa, gid, w1, w2 = _s(db, own), str(env.gid), str(env.w1), str(env.w2)
    b1_id, new_wid = str(env.users["emp_b1"][1]), str(u())
    ops: list[JsonValue] = [
        _wop(gid, new_wid, allocation_percent=20),
        _rel(None, w1, new_wid),
        _cmt_op(b1_id, new_wid, 20),
        {
            "op": "shift_work_window",
            "work_id": w2,
            "delta_days": 0,
            "shift_commitments": False,
        },
    ]
    assert len(patch_codec.decode_patch(ops).ops) == 4
    assert "error" not in _cc(
        db,
        own,
        sa,
        "analyze_output",
        {"view": "dependency", "goal_ids": [gid], "ops": ops},
    )
    pv = _cc(db, own, sa, "propose_graph_patch", {"goal_id": gid, "ops": ops})
    assert pv["is_feasible"] and pv["verdict"] == "feasible"
    cards: list[schemas.Message] = []
    sub = _sp(db, own, sa, cards, gid, ops=ops)
    assert sub["status"] == "pending" and len(cards) == 1
    assert (
        isinstance(cards[0], schemas.CapacityCard) and cards[0].kind == "collab_patch"
    )


def test_mixed_ops_error_keeps_field_diagnostic(db: Session, env: _Env) -> None:
    _mode(db, env.oid, True, "open")
    p = _p(db, env, "owner")
    err = _cc(
        db,
        p,
        _s(db, p),
        "analyze_output",
        {"view": "dependency", "delay_days": -1, "ops": [{"op": "remove_work"}]},
    )
    detail = str(err["error"])
    assert "ops[0](remove_work).work_id" in detail and "delay_days" in detail


def test_sandbox_meta_position_diagnostic(db: Session, env: _Env) -> None:
    _mode(db, env.oid, True, "open")
    p, sa, gid = _p(db, env, "owner"), None, str(env.gid)
    sa = _s(db, p)
    for bad in (
        [
            {"op": "remove_work", "work_id": str(env.w1)},
            {"op": "patch_meta", "note": "n"},
        ],
        [{"op": "patch_meta", "note": "a"}, {"op": "patch_meta", "note": "b"}],
    ):
        err = _cc(
            db,
            p,
            sa,
            "analyze_output",
            {"view": "dependency", "goal_ids": [gid], "ops": bad},
        )
        detail = str(err["error"])
        assert (
            "ops[1]" in detail and "patch_meta" in detail and "first" in detail.lower()
        )


def test_feedback_missing_fields_are_diagnostic(db: Session, env: _Env) -> None:
    _mode(db, env.oid, True, "open")
    p = _p(db, env, "owner")
    sa, gid = _s(db, p), str(env.gid)
    prompt = prompts._collab_capacity_prompt(p)
    assert "work_delay" in prompt and "正式" in prompt
    for op, toks in (
        ({"op": "inject_rt_feedback", "kind": "work_delay"}, ("work_id", "delay_days")),
        (
            {"op": "inject_rt_feedback", "kind": "leave"},
            ("person_id", "week_start", "capacity_deduction_percent"),
        ),
        (
            {
                "op": "inject_rt_feedback",
                "kind": "load_change",
                "person_id": "p1",
                "week_start": "2026-06-01",
                "other_percent": 201,
            },
            ("other_percent", "200"),
        ),
        ({"op": "inject_rt_feedback", "kind": "person_offboard"}, ("person_id",)),
    ):
        err = _cc(
            db,
            p,
            sa,
            "analyze_output",
            {"view": "dependency", "goal_ids": [gid], "ops": [op]},
        )
        detail = str(err["error"])
        assert "ops[0]" in detail and all(t in detail for t in toks)


@pytest.mark.parametrize("kind", ["split_work", "merge_works"])
def test_nested_ops_schema_codec_agree_and_confirm_card(
    db: Session, env: _Env, kind: str
) -> None:
    _mode(db, env.oid, True, "open")
    own = _p(db, env, "owner")
    gid, w1, w2 = str(env.gid), str(env.w1), str(env.w2)
    b1_id, nw1, nw2 = str(env.users["emp_b1"][1]), str(u()), str(u())
    op: dict[str, JsonValue] = (
        {
            "op": "split_work",
            "source_work_id": w1,
            "new_works": [
                _wop(
                    gid, nw1, window_start=W1.isoformat(), window_end=W1_E.isoformat()
                )["work"],
                _wop(gid, nw2)["work"],
            ],
            "new_relations": [_rel(None, nw1, nw2)["relation"]],
            "new_commitments": [_cmt_op(b1_id, nw2, 20)["commitment"]],
        }
        if kind == "split_work"
        else {
            "op": "merge_works",
            "source_work_ids": [w1, w2],
            "merged_work": _wop(gid, nw1)["work"],
            "new_commitments": [_cmt_op(b1_id, nw1, 20)["commitment"]],
        }
    )
    raw: list[JsonValue] = [op]
    body = collab_tools.AnalyzeOutputInput.model_validate(
        {"view": "dependency", "ops": raw}
    )
    assert body.ops is not None
    assert patch_codec.decode_patch(
        collab_tools._dump_ops(body.ops)
    ) == patch_codec.decode_patch(raw)
    sa = _s(db, own)
    pv = _cc(db, own, sa, "propose_graph_patch", {"goal_id": gid, "ops": raw})
    assert "error" not in pv and pv["is_feasible"]
    cards: list[schemas.Message] = []
    assert _sp(db, own, sa, cards, gid, ops=raw)["status"] == "pending"
    assert len(cards) == 1 and isinstance(cards[0], schemas.CapacityCard)


def _auth_hdr(db: Session, uid: UUID) -> dict[str, str]:
    from app.core.security import create_access_token

    u_row = db.get(User, uid)
    assert u_row is not None
    tok = create_access_token(
        uid, timedelta(minutes=30), password_changed_at=u_row.password_changed_at
    )
    return {"Authorization": f"Bearer {tok}"}


def test_nere2534_staged_draft_and_c6_assistant_visible_in_plan(
    db: Session, env: _Env, client: Any
) -> None:
    _mode(db, env.oid, True, "open")
    own = _p(db, env, "owner")
    sa = _s(db, own, "web")
    assert sa.goal_id is None
    st_in = [
        {
            "title": "摸清需求",
            "stage_goal": "列出3个核心功能",
            "window_start": W1.isoformat(),
            "window_end": W1_E.isoformat(),
            "works": [
                {
                    "title": "流程访谈",
                    "window_start": W1.isoformat(),
                    "window_end": W1_E.isoformat(),
                    "allocation_percent": 20,
                }
            ],
        },
        {
            "title": "做出小样",
            "stage_goal": "完成可演示原型",
            "window_start": W2.isoformat(),
            "window_end": W2_E.isoformat(),
            "works": [
                {
                    "title": "后端接口",
                    "window_start": W2.isoformat(),
                    "window_end": W2_E.isoformat(),
                    "allocation_percent": 20,
                    "required_capabilities": [{"key": "backend"}],
                }
            ],
        },
    ]
    draft_args: dict[str, Any] = {
        "action": "draft_staged_plan",
        "title": "采购AI试点草稿",
        "description": "C6 验证",
        "target_start": W1.isoformat(),
        "target_end": W2_E.isoformat(),
        "context_department_id": str(env.da),
        "stages": st_in,
    }
    res = tools.call(db, own, sa, [], "plan_canvas_ai", draft_args)
    assert isinstance(res, dict) and "error" not in res
    gid, gid_t = UUID(str(res["goal_id"])), None
    db.commit()
    db.refresh(sa)
    assert sa.goal_id == gid
    try:
        hdr = _auth_hdr(db, env.users["owner"][0])
        r_list = client.get(
            f"{settings.API_V1_STR}/orgs/{env.oid}/collab/goals",
            params={"include_bot_drafts": True, "plan_scope": True},
            headers=hdr,
        )
        assert r_list.status_code == 200
        hit = next(g for g in r_list.json() if g["id"] == str(gid))
        assert hit["status"] == "draft" and hit["origin"] == "bot"
        assert hit["stage_count"] == 2
        r_sess = client.post(
            f"{settings.API_V1_STR}/bot/sessions",
            params={"org_id": str(env.oid), "goal_id": str(gid)},
            headers=hdr,
        )
        assert r_sess.status_code == 201 and r_sess.json()["session_id"] == str(sa.id)
        # B2: draft_source_scope enforces open -> department_scoped tightening
        g_row = db.get(cm.CollabGoal, gid)
        assert isinstance(g_row and g_row.draft_source_scope, dict)
        assert g_row.draft_source_scope["collab_visibility_mode"] == "open"
        _mode(db, env.oid, True, "department_scoped")
        assert (
            client.get(
                f"{settings.API_V1_STR}/orgs/{env.oid}/collab/goals/{gid}", headers=hdr
            ).status_code
            == 403
        )
        # B2: turn_scope merges read_employee_ids from prior turns -> employee transfer out triggers 403
        sa_t, ea_id = _s(db, own, "web"), env.users["emp_a"][1]
        t_scp = {
            "read_employee_ids": [str(ea_id)],
            "is_org_admin": False,
            "collab_visibility_mode": "department_scoped",
            "managed_department_ids": [str(env.da)],
        }
        res_t = tools.call(
            db,
            own,
            sa_t,
            [],
            "plan_canvas_ai",
            {
                **draft_args,
                "title": "跨轮草稿",
                "target_end": W1_E.isoformat(),
                "stages": st_in[:1],
            },
            turn_scope=t_scp,
        )
        assert isinstance(res_t, dict) and "error" not in res_t
        gid_t = UUID(str(res_t["goal_id"]))
        emp_a = db.get(om.Employee, ea_id)
        assert emp_a is not None
        emp_a.department_id = env.db_
        db.commit()
        assert (
            client.get(
                f"{settings.API_V1_STR}/orgs/{env.oid}/collab/goals/{gid_t}",
                headers=hdr,
            ).status_code
            == 403
        )
    finally:
        if (emp_a := db.get(om.Employee, env.users["emp_a"][1])) is not None:
            emp_a.department_id = env.da
        gids = [x for x in (gid, gid_t) if x is not None]
        db.exec(delete(cm.CollabWork).where(col(cm.CollabWork.goal_id).in_(gids)))
        db.exec(delete(cm.CollabGoal).where(col(cm.CollabGoal.id).in_(gids)))
        db.commit()


def test_fastest_preserves_nested_finish_to_start() -> None:
    from types import SimpleNamespace as NS

    s1, s2, p1, c1, t2 = u(), u(), u(), u(), u()
    d0 = date(2026, 12, 21)
    detail = NS(
        target_start=d0,
        stages=[
            NS(id=s1, window_start=d0, window_end=d0 + timedelta(days=4)),
            NS(id=s2, window_start=d0, window_end=d0 + timedelta(days=2)),
        ],
        works=[
            NS(id=p1, parent_work_id=s1),
            NS(id=c1, parent_work_id=p1),
            NS(id=t2, parent_work_id=s2),
        ],
        relations=[
            NS(
                relation_kind=cm.RelationKind.WORK_DEPENDENCY,
                dependency_kind=cm.DependencyKind.FINISH_TO_START,
                source_work_id=c1,
                target_work_id=t2,
            )
        ],
    )
    out = plan_tools._fastest_stage_windows(detail)
    assert out[s1] == (d0, d0 + timedelta(days=4))
    assert out[s2] == (d0 + timedelta(days=5), d0 + timedelta(days=7))


def test_plan_schedule_keeps_hidden_assignment_state() -> None:
    from types import SimpleNamespace as NS

    work = NS(
        draft_spec={"assignments": [{"person_redacted": True}], "person_redacted": True}
    )
    assert plan_tools._work_spec_info(work) == ("redacted", None, None)


def test_plan_schedule_keeps_visible_assignee_with_redacted_mentor() -> None:
    from types import SimpleNamespace

    before = SimpleNamespace(
        draft_spec={
            "candidate_id": "00000000-0000-4000-8000-000000000077",
            "candidate_name": "Alex",
            "mentor_employee_id": None,
            "person_redacted": True,
        }
    )
    after = SimpleNamespace(
        draft_spec={"mentor_employee_id": None, "person_redacted": True}
    )
    assert plan_tools._work_spec_info(before) == ("assigned", "Alex", None)
    assert plan_tools._work_spec_info(after) == ("redacted", None, None)


@contextmanager
def _canvas_ctx(db: Session, env: _Env) -> Generator[tuple[Any, ...]]:
    from app.domains.bot.models import BotSession
    from app.domains.collab import queries

    prev_cs = db.exec(
        select(cap.CapacitySetting).where(cap.CapacitySetting.org_id == env.oid)
    ).one()
    prev_mode = (prev_cs.enabled, prev_cs.visibility_mode.value)
    _mode(db, env.oid, True, "open")
    own = _p(db, env, "owner")
    hdr = _auth_hdr(db, env.users["owner"][0])
    gid, gid2, s1, s2, w_ex = u(), u(), u(), u(), u()
    sids: list[UUID] = []
    try:
        _ins(
            db,
            env.oid,
            cm.CollabGoal,
            "id title target_start target_end status owner_user_id origin revision",
            (
                gid,
                "AI局部修改测试",
                W1,
                W2_E,
                cm.GoalStatus.DRAFT,
                own.user_id,
                "web",
                1,
            ),
            (gid2, "无关草稿", W1, W2_E, cm.GoalStatus.DRAFT, own.user_id, "web", 1),
        )
        _ins(
            db,
            env.oid,
            cm.CollabWork,
            "id goal_id is_stage stage_goal parent_work_id sort_order title deliverable window_start window_end allocation_percent",
            (s1, gid, True, "目标1", None, 0, "阶段一", "", W1, W1_E, 20),
            (s2, gid, True, "目标2", None, 1, "阶段二", "", W2, W2_E, 20),
            (w_ex, gid, False, "", s1, 0, "接口开发", "", W1, W1_E, 20),
        )
        db.commit()
        sa = store.get_or_create_goal_session(db, own, gid)
        sids.append(sa.id)

        def compare() -> dict[str, Any]:
            result = tools.call(
                db,
                own,
                sa,
                [],
                "plan_canvas_ai",
                {"action": "compare_plan_schedules", "goal_id": str(gid)},
            )
            assert isinstance(result, dict) and "options" in result
            return {o["key"]: o for o in result["options"]}

        def wc(base: int, proj: int, *, sp: bool = False, dm: Any = None) -> Any:
            return queries.WorkCandidateOut(
                employee_id=env.users["emp_a"][1],
                display_name="合成甲员工",
                capability_status="confirmed",
                baseline_load_percent=base,
                projected_load_percent=proj,
                needs_sprint_quota=sp,
                default_mentor=dm,
            )

        yield gid, gid2, s1, s2, w_ex, own, hdr, sa, compare, wc, queries
    finally:
        if sids:
            db.exec(delete(BotSession).where(col(BotSession.id).in_(sids)))
        db.exec(
            delete(cm.CollabWork).where(col(cm.CollabWork.goal_id).in_([gid, gid2]))
        )
        db.exec(delete(cm.CollabGoal).where(col(cm.CollabGoal.id).in_([gid, gid2])))
        _mode(db, env.oid, *prev_mode)


def test_nere2534_unbound_session_stage_move_and_start_date_diff(
    db: Session, env: _Env
) -> None:
    with _canvas_ctx(db, env) as (
        gid,
        _gid2,
        _s1,
        s2,
        w_ex,
        own,
        _hdr,
        sa,
        _compare,
        _wc,
        _queries,
    ):
        # B1: unbound session cannot propose changes for any draft
        from app.domains.bot.models import BotSession

        unbound = _s(db, own, "web")
        try:
            assert "error" in tools.call(
                db,
                own,
                unbound,
                [],
                "plan_canvas_ai",
                {
                    "action": "propose_plan_changes",
                    "goal_id": str(gid),
                    "summary": "偷改",
                    "title": "偷改",
                },
            )
        finally:
            db.exec(delete(BotSession).where(col(BotSession.id) == unbound.id))
            db.commit()

        # B6: nested child moving from Stage 1 to Stage 2 preserves distinct before_stage_title & after_stage_title
        with db.begin_nested() as savepoint:
            child = u()
            _ins(
                db,
                env.oid,
                cm.CollabWork,
                "id goal_id is_stage parent_work_id sort_order title deliverable window_start window_end allocation_percent",
                (child, gid, False, w_ex, 0, "Nested work", "", W1, W1_E, 20),
            )
            res_mv = tools.call(
                db,
                own,
                sa,
                [],
                "plan_canvas_ai",
                {
                    "action": "propose_plan_changes",
                    "goal_id": str(gid),
                    "summary": "Move",
                    "upsert_works": [
                        {
                            "id": str(child),
                            "stage_id": str(s2),
                            "window_start": W2.isoformat(),
                            "window_end": W2_E.isoformat(),
                        }
                    ],
                },
            )
            assert isinstance(res_mv, dict) and "diffs" in res_mv
            diff_mv = next(
                d
                for d in res_mv["diffs"]
                if isinstance(d, dict) and d["work_id"] == str(child)
            )
            assert (diff_mv["before_stage_title"], diff_mv["after_stage_title"]) == (
                "阶段一",
                "阶段二",
            )
            savepoint.rollback()

        # B6: target_start-only change emits project_dates diff & start date fields
        cards_ts, d0_new = [], W1 - timedelta(days=1)
        ts_args = {
            "action": "propose_plan_changes",
            "goal_id": str(gid),
            "summary": "调开始日",
            "target_start": d0_new.isoformat(),
        }
        tools.call(db, own, sa, cards_ts, "plan_canvas_ai", ts_args)
        c_ts = next(c for c in cards_ts if isinstance(c, schemas.PlanChangeCard))
        assert (
            c_ts.before_start_date == W1
            and c_ts.after_start_date == d0_new
            and any(d.kind == "project_dates" for d in c_ts.diffs)
        )


def test_nere2534_compare_plan_schedules_duration_and_balanced(
    db: Session, env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace as NS

    with _canvas_ctx(db, env) as (
        gid,
        _gid2,
        s1,
        s2,
        w_ex,
        _own,
        _hdr,
        _sa,
        compare,
        _wc,
        queries,
    ):
        # B5 #1: independent overlapping stages keep parallel fastest duration_days == 5
        with db.begin_nested() as savepoint:
            goal_r, st_r = db.get(cm.CollabGoal, gid), db.get(cm.CollabWork, s2)
            assert goal_r is not None and st_r is not None
            goal_r.target_end = W1_E
            st_r.window_start, st_r.window_end = W1, W1_E
            db.flush()
            assert compare()["fastest"]["duration_days"] == 5
            savepoint.rollback()

        # B5 #2: balanced never falls back to 85% / needs_sprint_quota candidate or >70% same-week stacking
        with monkeypatch.context() as m:
            m.setattr(
                queries,
                "list_work_candidates",
                lambda *a, **k: NS(candidates=[_wc(65, 85, sp=True)]),
            )
            assert compare()["balanced"]["unassigned_count"] == 1
        with db.begin_nested() as savepoint, monkeypatch.context() as m:
            _ins(
                db,
                env.oid,
                cm.CollabWork,
                "id goal_id is_stage parent_work_id sort_order title deliverable window_start window_end allocation_percent",
                (u(), gid, False, s1, 1, "同周协作", "", W1, W1_E, 20),
            )
            m.setattr(
                queries,
                "list_work_candidates",
                lambda *a, **k: NS(candidates=[_wc(35, 55)]),
            )
            assert compare()["balanced"]["unassigned_count"] == 1
            savepoint.rollback()

        with monkeypatch.context() as m:
            unknown_mentor = queries.MentorRecommendationOut(
                mentor_employee_id=env.users["owner"][1],
                mentor_name="Mentor",
                mentor_days_per_week=0.5,
                mentor_checked=True,
            )
            m.setattr(
                queries,
                "list_work_candidates",
                lambda *a, **k: NS(candidates=[_wc(20, 40, dm=unknown_mentor)]),
            )
            balanced = compare()["balanced"]
            assert balanced["unassigned_count"] == 0
            assert balanced["mentor_pair_count"] == 0
        with db.begin_nested() as savepoint, monkeypatch.context() as m:
            row = db.get(cm.CollabWork, w_ex)
            assert row is not None
            row.allocation_percent = 60
            row.draft_spec = {
                "assignments": [
                    {
                        "employee_id": str(env.users["emp_a"][1]),
                        "role_in_work": "execution",
                    }
                ]
            }
            db.flush()
            m.setattr(
                queries, "list_work_candidates", lambda *a, **k: NS(candidates=[])
            )
            peak = compare()["balanced"]["peak_load_percent"]
            assert peak is None or peak <= 70
            savepoint.rollback()


def test_nere2534_compare_plan_schedules_mentor_overload(
    db: Session, env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace as NS

    with _canvas_ctx(db, env) as (
        gid,
        _gid2,
        s1,
        _s2,
        w_ex,
        own,
        _hdr,
        _sa,
        compare,
        _wc,
        queries,
    ):
        # B5 #3: mentor 55% + two same-week works (+10% each = 75%) -> balanced refuses mentor overload & peak reflects full participants
        with db.begin_nested() as savepoint, monkeypatch.context() as m:
            from app.domains.capacity import models as cap

            own_eid = own.employee_id
            _ins(
                db,
                env.oid,
                cap.CapacityWeek,
                "employee_id week_start other_percent confirmed_by_user_id",
                (own_eid, W1, 55, env.users["admin"][0]),
            )
            w_ex_row = db.get(cm.CollabWork, w_ex)
            assert w_ex_row is not None
            w_ex_row.allocation_percent = 10
            _ins(
                db,
                env.oid,
                cm.CollabWork,
                "id goal_id is_stage parent_work_id sort_order title deliverable window_start window_end allocation_percent",
                (u(), gid, False, s1, 1, "同周带教", "", W1, W1_E, 10),
            )
            db.flush()
            dm = queries.MentorRecommendationOut(
                mentor_employee_id=own_eid,
                mentor_name="合成负责人",
                mentor_days_per_week=0.5,
                mentor_checked=True,
            )
            m.setattr(
                queries,
                "list_work_candidates",
                lambda *a, **k: NS(candidates=[_wc(20, 30, dm=dm)]),
            )
            opts_m = compare()
            assert (
                opts_m["mentoring"]["mentor_pair_count"] == 2
                and opts_m["mentoring"]["peak_load_percent"] >= 75
            )
            assert (
                opts_m["balanced"]["peak_load_percent"] <= 70
                and opts_m["balanced"]["mentor_pair_count"] < 2
            )
            savepoint.rollback()


def test_nere2534_propose_diff_confirm_cross_goal_and_undo(
    db: Session, env: _Env, client: Any
) -> None:
    with _canvas_ctx(db, env) as (
        gid,
        gid2,
        _s1,
        _s2,
        _w_ex,
        own,
        hdr,
        sa,
        _compare,
        _wc,
        _queries,
    ):
        cards: list[schemas.Message] = []
        # C1: propose_plan_changes & compare_plan_schedules must NOT write DB before Confirm
        diff_res = tools.call(
            db,
            own,
            sa,
            cards,
            "plan_canvas_ai",
            {
                "action": "propose_plan_changes",
                "goal_id": str(gid),
                "summary": "阶段二再加一个测试",
                "upsert_works": [{"stage_index": 2, "title": "测试"}],
            },
        )
        assert isinstance(diff_res, dict) and diff_res["status"] == "pending"
        cmp_res = tools.call(
            db,
            own,
            sa,
            cards,
            "plan_canvas_ai",
            {"action": "compare_plan_schedules", "goal_id": str(gid)},
        )
        assert isinstance(cmp_res, dict) and len(cmp_res["options"]) == 3
        core._save(db, sa, cards, None, own)
        db.commit()
        works_before = db.exec(
            select(cm.CollabWork).where(
                cm.CollabWork.goal_id == gid, cm.CollabWork.is_stage.is_(False)
            )
        ).all()
        assert [w.title for w in works_before] == ["接口开发"]

        # Apply diff card -> B1 cross-goal confirm/cancel rejected (403); owner confirm persists "测试"
        c_diff = next(c for c in cards if isinstance(c, schemas.PlanChangeCard))
        c_cmp = next(c for c in cards if isinstance(c, schemas.PlanCompareCard))
        ap_u = (
            f"{settings.API_V1_STR}/orgs/{env.oid}/collab/goals/{gid}/ai-changes/apply"
        )
        ap2 = (
            f"{settings.API_V1_STR}/orgs/{env.oid}/collab/goals/{gid2}/ai-changes/apply"
        )

        def ap(u_p: str, b: dict[str, Any]) -> Any:
            return client.post(u_p, json={"session_id": str(sa.id), **b}, headers=hdr)

        for act in ("confirm", "cancel"):
            assert (
                ap(
                    ap2,
                    {
                        "card_id": str(c_diff.card_id),
                        "action": act,
                        "expected_revision": 1,
                    },
                ).status_code
                == 403
            )
        r_ok = ap(
            ap_u,
            {
                "card_id": str(c_diff.card_id),
                "action": "confirm",
                "expected_revision": 1,
            },
        )
        assert r_ok.status_code == 200, r_ok.text
        hl = r_ok.json()["highlighted_work_ids"]
        assert len(hl) == 1 and r_ok.json()["goal"]["revision"] == 2
        assert (
            ap(ap_u, {"card_id": str(c_diff.card_id), "action": "confirm"}).status_code
            == 409
        )
        assert (
            ap(
                ap_u,
                {
                    "card_id": str(c_cmp.card_id),
                    "action": "confirm",
                    "option_key": "balanced",
                    "expected_revision": 2,
                },
            ).status_code
            == 409
        )
        assert (
            ap(ap_u, {"card_id": str(c_cmp.card_id), "action": "cancel"}).status_code
            == 200
        )

        # C5: Undo removes only newly added "测试" and keeps existing stage/work intact
        r_undo = client.patch(
            f"{settings.API_V1_STR}/orgs/{env.oid}/collab/goals/{gid}",
            json={"expected_revision": 2, "delete_work_ids": hl},
            headers=hdr,
        )
        assert r_undo.status_code == 200
        assert [w["title"] for w in r_undo.json()["works"] if not w["is_stage"]] == [
            "接口开发"
        ]


def test_canvas_context_cleans_up_its_session(db: Session, env: _Env) -> None:
    from app.domains.bot.models import BotSession

    with _canvas_ctx(db, env) as context:
        _, _, _, _, _, _, _, session, _, _, _ = context
        session_id = session.id
        assert db.get(BotSession, session_id) is not None

    db.expire_all()
    assert db.get(BotSession, session_id) is None


def test_nere2534_c2_c3_web_only_channel_mcp_and_principal_isolation(
    db: Session, env: _Env, client: Any
) -> None:
    from app.mcp import server as mcp_server

    _mode(db, env.oid, True, "open")
    own = _p(db, env, "owner")
    ea = _p(db, env, "emp_a")
    assert "plan_canvas_ai" in {
        t.name for t in tools.definitions(own, db=db, channel="web")
    }
    assert "plan_canvas_ai" not in {
        t.name for t in tools.definitions(ea, db=db, channel="web")
    }
    for im_ch in ("feishu", "wecom", "telegram", "slack"):
        assert "plan_canvas_ai" not in {
            t.name for t in tools.definitions(own, db=db, channel=im_ch)
        }
    assert "plan_canvas_ai" not in mcp_server.available_tools(own, db)

    mb_uid, mb_eid, mb_ml = u(), u(), f"cbi-mb-{u().hex[:8]}@t.local"
    db.add(User(id=mb_uid, username=mb_ml, email=mb_ml, hashed_password="x"))
    db.flush()
    _ins(
        db,
        env.oid,
        om.Employee,
        "id department_id display_name",
        (mb_eid, env.db_, "乙部经理"),
    )
    mem_b = _ins(db, env.oid, om.OrgMembership, "user_id employee_id", (mb_uid, mb_eid))
    _ins(
        db,
        env.oid,
        om.RoleGrant,
        "membership_id role department_id",
        (mem_b.id, om.Role.DEPT_MANAGER, env.db_),
    )

    gid, wid = u(), u()
    b1_id = env.users["emp_b1"][1]
    _ins(
        db,
        env.oid,
        cm.CollabGoal,
        "id title target_start target_end status owner_user_id context_department_id origin revision",
        (
            gid,
            "甲部私密计划",
            W1,
            W1_E,
            cm.GoalStatus.DRAFT,
            own.user_id,
            env.da,
            "web",
            1,
        ),
    )
    _ins(
        db,
        env.oid,
        cm.CollabWork,
        "id goal_id is_stage title deliverable window_start window_end draft_spec",
        (
            wid,
            gid,
            False,
            "甲部任务",
            "",
            W1,
            W1_E,
            {
                "candidate_id": str(b1_id),
                "candidate_name": "合成乙一",
                "assignments": [
                    {"employee_id": str(b1_id), "role_in_work": "execution"}
                ],
            },
        ),
    )
    db.commit()
    try:
        web_sess = store.get_or_create_goal_session(db, own, gid)
        # B2: bound context under open collects collaborator IDs & visibility tightening invalidates state
        open_reads: set[str] = set()
        open_txt = prompts.system_prompt(
            db, own, "web", web_sess, on_collab_read=open_reads.update
        )
        assert "合成乙一" in open_txt and str(b1_id) in open_reads
        sc = store.session_scope(db, own) | {
            "collab_read_employee_ids": sorted(open_reads),
            "read_scope_format": store.READ_SCOPE_FORMAT,
        }
        store.save_scoped_state(db, own, web_sess, {"k": "v"}, scope=sc)
        db.commit()
        _mode(db, env.oid, True, "department_scoped")
        assert store.state_for_turn(db, own, web_sess) is None
        assert "合成乙一" not in prompts.system_prompt(db, own, "web", web_sess)

        # B3 + B4: partial confirm preserves hidden spec; clear_candidate keeps hidden assignments; recursive delete -> 409; upsert_relations -> 403/422
        g_u = f"{settings.API_V1_STR}/orgs/{env.oid}/collab/goals/{gid}"
        ohdr, ap_u = _auth_hdr(db, env.users["owner"][0]), f"{g_u}/ai-changes/apply"

        def _propose_confirm(rev: int, **kw: Any) -> None:
            cs: list[schemas.Message] = []
            tools.call(
                db,
                own,
                web_sess,
                cs,
                "plan_canvas_ai",
                {"action": "propose_plan_changes", "goal_id": str(gid), **kw},
            )
            core._save(db, web_sess, cs, None, own)
            db.commit()
            cid = next(c for c in cs if isinstance(c, schemas.PlanChangeCard)).card_id
            pl = {
                "session_id": str(web_sess.id),
                "card_id": str(cid),
                "action": "confirm",
                "expected_revision": rev,
            }
            assert client.post(ap_u, json=pl, headers=ohdr).status_code == 200
            db.expire_all()

        _propose_confirm(1, summary="修改标题", title="甲部改名")
        w_after = db.get(cm.CollabWork, wid)
        assert w_after is not None and isinstance(w_after.draft_spec, dict)
        assert w_after.draft_spec.get("candidate_id") == str(
            b1_id
        ) and w_after.draft_spec.get("assignments", [{}])[0].get("employee_id") == str(
            b1_id
        )

        new_end = W1_E + timedelta(days=1)
        _propose_confirm(
            2,
            summary="微调日期",
            upsert_works=[{"id": str(wid), "window_end": new_end.isoformat()}],
        )
        w_after2 = db.get(cm.CollabWork, wid)
        assert (
            w_after2 is not None
            and w_after2.window_end == new_end
            and isinstance(w_after2.draft_spec, dict)
            and w_after2.draft_spec.get("candidate_id") == str(b1_id)
        )

        s_nest, w_nest_p, w_nest_c, w_top_m, ea_id = (
            u(),
            u(),
            u(),
            u(),
            env.users["emp_a"][1],
        )
        mix_sp = {
            "candidate_id": str(ea_id),
            "candidate_name": "合成甲员工",
            "assignments": [{"employee_id": str(b1_id), "role_in_work": "mentor"}],
        }
        top_only_sp = {
            "candidate_id": str(ea_id),
            "candidate_name": "合成甲员工",
            "mentor_employee_id": str(b1_id),
            "mentor_name": "合成乙一",
            "mentor_checked": True,
        }
        _ins(
            db,
            env.oid,
            cm.CollabWork,
            "id goal_id is_stage parent_work_id sort_order title deliverable window_start window_end draft_spec",
            (s_nest, gid, True, None, 9, "嵌套", "交付", W1, W1_E, {}),
            (w_nest_p, gid, False, s_nest, 0, "混合", "", W1, W1_E, mix_sp),
            (
                w_nest_c,
                gid,
                False,
                w_nest_p,
                0,
                "隐孙",
                "",
                W1,
                W1_E,
                {"candidate_id": str(b1_id)},
            ),
            (w_top_m, gid, False, s_nest, 1, "顶层带教", "", W1, W1_E, top_only_sp),
        )
        db.commit()
        _propose_confirm(
            3,
            summary="清空可见人选",
            upsert_works=[
                {"id": str(w_nest_p), "clear_candidate": True},
                {"id": str(w_top_m), "clear_candidate": True},
            ],
        )
        w_mix, w_top = db.get(cm.CollabWork, w_nest_p), db.get(cm.CollabWork, w_top_m)
        assert (
            w_mix is not None
            and isinstance(w_mix.draft_spec, dict)
            and w_mix.draft_spec.get("candidate_id") is None
            and w_mix.draft_spec.get("assignments", [{}])[0].get("employee_id")
            == str(b1_id)
        )
        assert (
            w_top is not None
            and isinstance(w_top.draft_spec, dict)
            and w_top.draft_spec.get("candidate_id") is None
            and w_top.draft_spec.get("mentor_employee_id") == str(b1_id)
            and w_top.draft_spec.get("mentor_name") == "合成乙一"
        )
        del_args = {
            "action": "propose_plan_changes",
            "goal_id": str(gid),
            "summary": "删",
            "delete_stage_ids": [str(s_nest)],
        }
        assert "error" in tools.call(db, own, web_sess, [], "plan_canvas_ai", del_args)
        for body, code in (
            ({"delete_stage_ids": [str(s_nest)]}, 409),
            (
                {
                    "upsert_relations": [
                        {
                            "id": str(u()),
                            "relation_kind": "person_collaboration",
                            "work_id": str(w_nest_p),
                            "source_employee_id": str(ea_id),
                            "target_employee_id": str(b1_id),
                            "collaboration_kind": "co_create",
                        }
                    ]
                },
                403,
            ),
            (
                {
                    "upsert_relations": [
                        {
                            "id": str(u()),
                            "relation_kind": "work_dependency",
                            "source_work_id": str(wid),
                            "target_work_id": str(w_nest_p),
                            "source_employee_id": str(ea_id),
                            "dependency_kind": "finish_to_start",
                        }
                    ]
                },
                422,
            ),
        ):
            assert (
                client.patch(
                    g_u, json={"expected_revision": 4, **body}, headers=ohdr
                ).status_code
                == code
            )

        # C3 + C2: Unauthorized users (403/404) & IM channel session blocked (403)
        for uid, code in (
            (mb_uid, 403),
            (env.users["emp_a"][0], 403),
            (env.users["foreign"][0], 404),
        ):
            assert (
                client.post(
                    f"{settings.API_V1_STR}/bot/sessions",
                    params={"org_id": str(env.oid), "goal_id": str(gid)},
                    headers=_auth_hdr(db, uid),
                ).status_code
                == code
            )
        im_sess, cards = (
            store.create_session(db, own, channel="feishu", goal_id=gid),
            [],
        )
        cmp_args: dict[str, Any] = {
            "action": "compare_plan_schedules",
            "goal_id": str(gid),
        }
        with pytest.raises(HTTPException) as exc403:
            plan_tools.call_plan_canvas_ai(db, own, im_sess, cmp_args, cards=cards)
        assert exc403.value.status_code == 403 and "error" in tools.call(
            db, own, im_sess, cards, "plan_canvas_ai", cmp_args
        )
        assert (
            client.post(
                ap_u,
                json={
                    "session_id": str(im_sess.id),
                    "card_id": str(u()),
                    "action": "confirm",
                },
                headers=ohdr,
            ).status_code
            == 403
        )
    finally:
        db.exec(delete(cm.CollabWork).where(col(cm.CollabWork.goal_id) == gid))
        db.exec(delete(cm.CollabGoal).where(col(cm.CollabGoal.id) == gid))
        db.commit()


def test_nere2536_c4_active_side_chat_preview_cancel_confirm_and_authz(
    db: Session, env: _Env, client: Any
) -> None:
    """C4: stuck-actions preview + cancel + propose_plan_changes zero DB writes until confirm."""
    _mode(db, env.oid, True, "open")
    own = _p(db, env, "owner")
    ea_uid, ea_id, _ = env.users["emp_a"]
    b1_id = env.users["emp_b2"][1]
    ohdr, ehdr = _auth_hdr(db, env.users["owner"][0]), _auth_hdr(db, ea_uid)
    today = datetime.now(UTC).date()
    d = lambda k: today + timedelta(days=k)  # noqa: E731
    s1_s, s1_e, s2_s, s2_e = d(-8), d(-2), d(1), d(7)
    gid, s1, s2, w1 = u(), u(), u(), u()
    _ins(
        db,
        env.oid,
        cm.CollabGoal,
        "id title description target_start target_end priority status owner_user_id origin context_department_id revision",
        (
            gid,
            "试点项目",
            "",
            s1_s,
            s2_e,
            1,
            cm.GoalStatus.ACTIVE,
            env.users["owner"][0],
            "web",
            env.da,
            1,
        ),
    )
    gw_cols = "id goal_id is_stage parent_work_id sort_order title deliverable window_start window_end allocation_percent status"
    _ins(
        db,
        env.oid,
        cm.CollabWork,
        gw_cols,
        (s1, gid, True, None, 0, "阶段1", "", s1_s, s1_e, None, cm.WorkStatus.OPEN),
        (s2, gid, True, None, 1, "阶段2", "", s2_s, s2_e, None, cm.WorkStatus.OPEN),
        (
            w1,
            gid,
            False,
            s1,
            0,
            "后端接口",
            "",
            s1_s,
            s1_e,
            40,
            cm.WorkStatus.IN_PROGRESS,
        ),
    )
    _ins(
        db,
        env.oid,
        cm.CollabCommitment,
        "id goal_id work_id employee_id allocation_percent start_date end_date",
        (u(), gid, w1, ea_id, 40, s1_s, s1_e),
    )
    db.commit()
    # NERE-2756: wall-clock windows can overlap the fixed W1/W2 fixture weeks, so park
    # those fixed loads (restored below) and keep the outcome independent of today's date.
    parked_w = db.exec(
        select(cap.CapacityWeek).where(
            col(cap.CapacityWeek.employee_id).in_([ea_id, b1_id])
        )
    ).all()
    parked_c = db.exec(
        select(cm.CollabCommitment).where(
            cm.CollabCommitment.goal_id == env.gid,
            cm.CollabCommitment.employee_id == ea_id,
        )
    ).all()
    saved_w = [(r, r.other_percent) for r in parked_w]
    for r in parked_w:
        r.other_percent = 0
    for c in parked_c:
        c.status = cm.CommitmentStatus.CANCELLED
    db.commit()
    try:
        sess = store.create_session(db, own, channel="web", goal_id=gid)
        db.commit()
        base = f"{settings.API_V1_STR}/orgs/{env.oid}/collab/goals/{gid}"
        pv_u, ap_u = f"{base}/stuck-actions/preview", f"{base}/ai-changes/apply"
        cnt = lambda mdl: len(db.exec(select(mdl).where(mdl.goal_id == gid)).all())  # noqa: E731

        def tc(lst: list[schemas.Message], uw: list[dict[str, Any]], **kw: Any) -> Any:
            pl: dict[str, Any] = {
                "action": "propose_plan_changes",
                "goal_id": str(gid),
                "summary": kw.get("summary", "X"),
                "upsert_works": uw,
            }
            return tools.call(db, own, sess, lst, "plan_canvas_ai", pl)

        # 403 for non-manager participant
        pv_b = {"session_id": str(sess.id), "work_id": str(w1), "action": "add_person"}
        assert client.post(pv_u, json=pv_b, headers=ehdr).status_code == 403

        # Preview add_person + cancel -> zero CollabPatch / CollabCommitment writes
        r_pv = client.post(pv_u, json=pv_b, headers=ohdr)
        assert r_pv.status_code == 200
        card, ea_emp = r_pv.json(), db.get_one(om.Employee, ea_id)
        assert card["before_end_date"] == card["after_end_date"] is None
        assert card["stuck_action"] == "add_person"
        assert (
            card["consent_people"] and ea_emp.display_name in card["notice_only_people"]
        )
        assert cnt(cm.CollabPatch) == 0 and cnt(cm.CollabCommitment) == 1
        # NERE-2712: a plain add_person card carries the (empty) direct displacement fields
        assert card["displaced_projects"] == [] and card["safe_alternatives"] == []

        can_b = {
            "session_id": str(sess.id),
            "card_id": card["card_id"],
            "action": "cancel",
        }
        r_can = client.post(ap_u, json=can_b, headers=ohdr)
        assert r_can.status_code == 200 and r_can.json()["status"] == "cancelled"
        assert cnt(cm.CollabPatch) == 0

        # add_assignee duplicate -> error; delay preview; stale rev 409 -> valid 200
        err_add = tc(
            [], [{"id": str(w1), "candidate_id": str(ea_id), "add_assignee": True}]
        )
        assert (
            isinstance(err_add, dict)
            and "error" in err_add
            and cnt(cm.CollabCommitment) == 1
        )
        r_del = client.post(
            pv_u, json={**pv_b, "action": "delay_next_stage"}, headers=ohdr
        )
        assert r_del.status_code == 200 and r_del.json()["target_work_id"] is None

        cards: list[schemas.Message] = []
        tc(
            cards,
            [
                {
                    "id": str(w1),
                    "candidate_id": str(b1_id),
                    "add_assignee": True,
                    "allocation_percent": 40,
                }
            ],
            summary="加人",
        )
        core._save(db, sess, cards, None, own)
        db.commit()
        assert cnt(cm.CollabPatch) == 0
        cid2 = str(
            next(c for c in cards if isinstance(c, schemas.PlanChangeCard)).card_id
        )
        cf_b = {"session_id": str(sess.id), "card_id": cid2, "action": "confirm"}
        assert (
            client.post(
                ap_u, json={**cf_b, "expected_revision": 2}, headers=ohdr
            ).status_code
            == 409
        )
        assert (
            client.post(
                ap_u, json={**cf_b, "expected_revision": 1}, headers=ohdr
            ).status_code
            == 200
        )
        patches = db.exec(
            select(cm.CollabPatch).where(cm.CollabPatch.goal_id == gid)
        ).all()
        assert len(patches) == 1 and patches[0].status == cm.PatchStatus.PENDING

        rep_c: list[schemas.Message] = []
        tc(
            rep_c,
            [
                {
                    "id": str(w1),
                    "replace_employee_id": str(ea_id),
                    "candidate_id": str(b1_id),
                    "allocation_percent": 40,
                }
            ],
            summary="换人",
        )
        rc0 = next(c for c in rep_c if isinstance(c, schemas.PlanChangeCard))
        assert rc0.change_kind == "replace_person" and rc0.replace_employee_ids == [
            ea_id
        ]
        rem_c: list[schemas.Message] = []
        tc(
            rem_c,
            [
                {
                    "id": str(w1),
                    "replace_employee_id": str(ea_id),
                    "clear_candidate": True,
                }
            ],
            summary="移除",
        )
        rm0 = next(c for c in rem_c if isinstance(c, schemas.PlanChangeCard))
        assert (
            rm0.change_kind == "remove_person"
            and rm0.replace_employee_ids == [ea_id]
            and rm0.candidate_ids == []
        )

        _mode(db, env.oid, True, "department_scoped")
        from app.i18n import use_locale

        # #4 hidden candidate rejected; #8 EN locale card + notice
        assert "error" in (
            tc(
                [],
                [{"title": "H", "candidate_id": str(b1_id), "allocation_percent": 20}],
            )
            or {}
        )
        with use_locale("en"):
            ec: list[schemas.Message] = []
            er = tc(ec, [{"title": "QA", "allocation_percent": 20}])
            c0 = next(c for c in ec if isinstance(c, schemas.PlanChangeCard))
            assert (
                c0.stuck_action is None
                and c0.diffs[0].before == "None"
                and "d/wk" in c0.diffs[0].after
                and "card" in er["message"].lower()
            )
            reopen_msgs = store.list_messages(db, own, sess.id)
            conf = next(
                m
                for e in reopen_msgs
                for m in (e.payload.get("messages") or [])
                if isinstance(m, dict) and m.get("card_id") == cid2
            )
            assert conf["result"] == "Changes confirmed and applied"

        msgs = store.list_messages(db, own, sess.id)
        assert not any(
            m.get("card_id") == card["card_id"]
            for e in msgs
            for m in (e.payload.get("messages") or [])
            if isinstance(m, dict)
        )
        w_sub, c_sub = u(), u()
        ws_t = (
            w_sub,
            gid,
            False,
            s1,
            2,
            "子窗口",
            "",
            s1_s,
            s1_e,
            40,
            cm.WorkStatus.IN_PROGRESS,
        )
        _ins(db, env.oid, cm.CollabWork, gw_cols, ws_t)
        c_cols = "id goal_id work_id employee_id allocation_percent start_date end_date"
        _ins(
            db,
            env.oid,
            cm.CollabCommitment,
            c_cols,
            (
                c_sub,
                gid,
                w_sub,
                ea_id,
                40,
                s1_s + timedelta(days=1),
                s1_e - timedelta(days=1),
            ),
        )
        db.exec(delete(cm.CollabPatch).where(col(cm.CollabPatch.goal_id) == gid))
        db.commit()
        pv_req = {
            "session_id": str(sess.id),
            "work_id": str(w_sub),
            "action": "shift_week",
        }
        sw_card = client.post(pv_u, json=pv_req, headers=ohdr).json()
        assert (
            sw_card["diffs"][0]["after_window"]
            == f"{s1_s + timedelta(days=8)}→{s1_e + timedelta(days=6)}"
        )
        db.expire_all()
        cf = {
            "session_id": str(sess.id),
            "card_id": sw_card["card_id"],
            "action": "confirm",
            "allow_elastic": True,
            "expected_revision": db.get_one(cm.CollabGoal, gid).revision,
        }
        r_sw = client.post(ap_u, json=cf, headers=ohdr)
        assert r_sw.status_code == 200, r_sw.text
        q_sw = select(cm.CollabPatch).where(
            cm.CollabPatch.goal_id == gid,
            cm.CollabPatch.status == cm.PatchStatus.PENDING,
        )
        sw_ops = [op for p in db.exec(q_sw).all() for op in (p.ops or [])]
        es, ee = (
            (s1_s + timedelta(days=8)).isoformat(),
            (s1_e + timedelta(days=6)).isoformat(),
        )
        assert any(
            op.get("op") == "upsert_commitment"
            and op.get("commitment", {}).get("start_date") == es
            and op.get("commitment", {}).get("end_date") == ee
            for op in sw_ops
        )
    finally:
        for mdl in (cm.CollabPatch, cm.CollabCommitment, cm.CollabWork):
            db.exec(delete(mdl).where(col(mdl.goal_id) == gid))
        db.exec(delete(cm.CollabGoal).where(col(cm.CollabGoal.id) == gid))
        for r, pct in saved_w:
            r.other_percent = pct
        for c in parked_c:
            c.status = cm.CommitmentStatus.ACTIVE
        db.commit()


def test_shift_week_preserves_commitment_span(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import date
    from types import SimpleNamespace as NS

    d = lambda day: date(2026, 12, day)  # noqa: E731
    gid, wid, cid, eid = (u() for _ in range(4))
    w_s, c_s = cm.WorkStatus.IN_PROGRESS, cm.CommitmentStatus.ACTIVE
    w = NS(
        id=wid,
        title="W",
        is_stage=False,
        window_start=d(7),
        window_end=d(18),
        status=w_s,
    )
    cm_a = {"id": cid, "work_id": wid, "employee_id": eid, "employee_name": "A"}
    cm_b = {
        "role_in_work": "execution",
        "person_redacted": False,
        "allocation_percent": 40,
    }
    c = NS(**cm_a, **cm_b, start_date=d(9), end_date=d(11), status=c_s)
    dtl_a = {"works": [w], "commitments": [c], "stages": [], "stuck_alerts": []}
    dtl_b = {
        "target_end": d(25),
        "expected_end_date": None,
        "revision": 1,
        "title": "P",
    }
    dtl = NS(**dtl_a, **dtl_b, status=cm.GoalStatus.ACTIVE)
    monkeypatch.setattr(plan_tools, "_check_session_goal", lambda *a, **kw: dtl)
    monkeypatch.setattr(store, "session_scope", lambda *_: {})
    monkeypatch.setattr(store, "append_message", lambda *_: None)
    card = plan_tools.preview_stuck_action(None, None, None, gid, wid, "shift_week")  # type: ignore[arg-type]
    assert card.diffs[0].after_window == "2026-12-16→2026-12-18"
    upd = card._plan_patch_payload["active_ops"]["commitment_updates"][0]  # type: ignore[index]
    assert (upd["start_date"], upd["end_date"]) == ("2026-12-16", "2026-12-18")


def test_plan_work_change_rejects_internal_shift_days() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="shift_days"):
        plan_tools.PlanWorkChangeInput.model_validate({"id": str(u()), "shift_days": 7})


def test_nere2622_cb1_cb4_active_extend_days_and_combo_diff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """NERE-2622 CB1/CB4: extend_days keeps work start & notice; combo & rename diffs."""
    from types import SimpleNamespace as NS

    d = lambda m, day: date(2026, m, day)  # noqa: E731
    gid, sid, wid, w2id, cid, eid = (u() for _ in range(6))
    ss, se = d(4, 15), d(4, 29)
    st = NS(
        id=sid,
        title="S2",
        stage_goal="G1",
        window_start=ss,
        window_end=se,
        work_ids=[wid, w2id],
    )
    wb = {"parent_work_id": sid, "is_stage": False, "window_end": se}
    w = NS(id=wid, title="W1", window_start=ss, allocation_percent=40, **wb)
    w2 = NS(id=w2id, title="W2", window_start=d(4, 24), allocation_percent=20, **wb)
    cmt = NS(
        id=cid,
        work_id=wid,
        employee_id=eid,
        employee_name="Alice",
        role_in_work="execution",
        person_redacted=False,
        allocation_percent=40,
        start_date=ss,
        end_date=se,
        status=cm.CommitmentStatus.ACTIVE,
    )
    dtl = NS(
        id=gid,
        title="P",
        target_start=ss,
        target_end=se,
        expected_end_date=None,
        revision=1,
        stages=[st],
        works=[w, w2],
        commitments=[cmt],
        stuck_alerts=[],
    )
    pm = Principal(ActorKind.USER, u(), u(), u(), True, frozenset())

    for ext, exp_e, exp_l, exp_c, exp_n in [
        (7, "2026-05-06", None, ["Alice"], []),
        (-7, "2026-04-22", ("2026-04-22", "2026-04-22"), [], ["Alice"]),
    ]:
        cards: list[schemas.Message] = []
        inp = plan_tools.ProposePlanChangesInput(
            action="propose_plan_changes",
            goal_id=gid,
            summary="ext",
            upsert_stages=[plan_tools.PlanStageChangeInput(id=sid, extend_days=ext)],
        )
        plan_tools._propose_active_plan_changes(None, pm, dtl, inp, cards, None)  # type: ignore[arg-type]
        c0 = cast(schemas.PlanChangeCard, cards[0])
        pl = cast(dict[str, Any], c0._plan_patch_payload)["active_ops"]
        wu = {x["id"]: x for x in pl["work_updates"]}
        assert (wu[str(wid)]["window_start"], wu[str(wid)]["window_end"]) == (
            "2026-04-15",
            exp_e,
        )
        if exp_l:
            w2u = wu[str(w2id)]
            assert (w2u["window_start"], w2u["window_end"]) == exp_l
        assert (c0.consent_people, c0.notice_only_people) == (exp_c, exp_n)

    cards_c: list[schemas.Message] = []
    inp_c = plan_tools.ProposePlanChangesInput(
        action="propose_plan_changes",
        goal_id=gid,
        summary="combo",
        upsert_stages=[
            plan_tools.PlanStageChangeInput(
                id=sid, title="S2B", stage_goal="G2", extend_days=2
            )
        ],
        upsert_works=[plan_tools.PlanWorkChangeInput(id=wid, title="W1B")],
    )
    plan_tools._propose_active_plan_changes(None, pm, dtl, inp_c, cards_c, None)  # type: ignore[arg-type]
    card = cast(schemas.PlanChangeCard, cards_c[0])
    dc = card.diffs
    sd = next(x for x in dc if x.kind == "stage")
    wd = next(x for x in dc if x.work_id == wid)
    assert (sd.before_title, sd.after_title) == ("S2", "S2B")
    assert (sd.before_stage_goal, sd.after_stage_goal) == ("G1", "G2")
    assert (wd.before_title, wd.after_title, wd.before_assignee_name) == (
        "W1",
        "W1B",
        "Alice",
    )
    ops = cast(dict[str, Any], card._plan_patch_payload)["active_ops"]
    same_work = [x for x in ops["work_updates"] if x["id"] == str(wid)]
    assert [(x["title"], x["window_end"]) for x in same_work] == [("W1B", "2026-05-01")]
    assert wd.after_window and wd.after_window.endswith("2026-05-01")
    assert any(
        x.work_id == w2id and (x.after_window or "").endswith("2026-05-01")
        for x in card.diffs
    )
    w_early = NS(
        id=wid,
        title="W1",
        window_start=ss,
        window_end=d(4, 18),
        parent_work_id=sid,
        is_stage=False,
        allocation_percent=40,
    )
    c_early = NS(
        id=cid,
        work_id=wid,
        employee_id=eid,
        employee_name="Alice",
        role_in_work="execution",
        person_redacted=False,
        allocation_percent=40,
        start_date=ss,
        end_date=d(4, 18),
        status=cm.CommitmentStatus.ACTIVE,
    )
    dtl_l = NS(
        id=gid,
        title="P",
        target_start=ss,
        target_end=se,
        expected_end_date=None,
        revision=1,
        stages=[
            NS(
                id=sid,
                title="S2",
                stage_goal="G1",
                window_start=ss,
                window_end=se,
                work_ids=[wid],
            )
        ],
        works=[w_early],
        commitments=[c_early],
        stuck_alerts=[],
    )
    cards_l: list[schemas.Message] = []
    plan_tools._propose_active_plan_changes(
        None,
        pm,
        dtl_l,
        plan_tools.ProposePlanChangesInput(
            action="propose_plan_changes",
            goal_id=gid,
            summary="left",
            upsert_stages=[
                plan_tools.PlanStageChangeInput(id=sid, window_start=d(4, 24))
            ],
        ),
        cards_l,
        None,
    )  # type: ignore[arg-type]
    cl = cast(schemas.PlanChangeCard, cards_l[0])
    dwl = next(x for x in cl.diffs if x.work_id == wid)
    assert (
        cl.consent_people,
        cl.notice_only_people,
        dwl.after_assignee_state,
        dwl.after_assignee_name,
    ) == ([], ["Alice"], "unassigned", None)

    bob = NS(employee_id=u(), display_name="Bob", blocked_over_100=False)
    monkeypatch.setattr(plan_tools.queries, "require_visible_candidate", lambda *_: bob)
    monkeypatch.setattr(
        plan_tools.queries, "list_work_candidates", lambda *_: NS(candidates=[bob])
    )
    cards_add: list[schemas.Message] = []
    change_add = inp_c.model_copy(
        update={
            "upsert_works": [
                plan_tools.PlanWorkChangeInput(
                    id=wid, candidate_id=bob.employee_id, add_assignee=True
                )
            ]
        }
    )
    plan_tools._propose_active_plan_changes(None, pm, dtl, change_add, cards_add, None)  # type: ignore[arg-type]
    card_add = cast(schemas.PlanChangeCard, cards_add[0])
    ops_add = cast(dict[str, Any], card_add._plan_patch_payload)["active_ops"]
    assert [
        x["window_end"] for x in ops_add["work_updates"] if x["id"] == str(wid)
    ] == ["2026-05-01"]
    assert any(
        x.work_id == wid and (x.after_window or "").endswith("2026-05-01")
        for x in card_add.diffs
    )

    w_early.window_end = c_early.end_date = ss
    cards_one: list[schemas.Message] = []
    change_one = inp_c.model_copy(
        update={
            "upsert_works": [],
            "upsert_stages": [
                plan_tools.PlanStageChangeInput(id=sid, window_start=d(4, 24))
            ],
        }
    )
    plan_tools._propose_active_plan_changes(
        None, pm, dtl_l, change_one, cards_one, None
    )  # type: ignore[arg-type]
    card_one = cast(schemas.PlanChangeCard, cards_one[0])
    diff_one = next(x for x in card_one.diffs if x.work_id == wid)
    assert (card_one.consent_people, card_one.notice_only_people) == ([], ["Alice"])
    assert (diff_one.after_assignee_state, diff_one.after_assignee_name) == (
        "unassigned",
        None,
    )
    cards_one_add: list[schemas.Message] = []
    change_one_add = change_one.model_copy(
        update={"upsert_works": change_add.upsert_works}
    )
    plan_tools._propose_active_plan_changes(
        None, pm, dtl_l, change_one_add, cards_one_add, None
    )  # type: ignore[arg-type]
    card_one_add = cast(schemas.PlanChangeCard, cards_one_add[0])
    assert card_one_add.consent_people == ["Bob"]
    assert card_one_add.notice_only_people == ["Alice"]
    wd = next(x for x in card_one_add.diffs if x.work_id == wid)
    assert "Bob" in wd.after and "Alice" not in wd.after
    cards_sh: list[schemas.Message] = []
    plan_tools._propose_active_plan_changes(
        None,
        pm,
        dtl_l,
        plan_tools.ProposePlanChangesInput(
            action="propose_plan_changes",
            goal_id=gid,
            summary="explicit1d",
            upsert_works=[
                plan_tools.PlanWorkChangeInput(
                    id=wid, window_start=d(4, 24), window_end=d(4, 24)
                )
            ],
        ),
        cards_sh,
        None,
    )  # type: ignore[arg-type]
    assert cast(schemas.PlanChangeCard, cards_sh[0]).consent_people == ["Alice"]


def test_compare_simulation_and_confirmation_agree_on_mentor() -> None:
    from types import SimpleNamespace as NS

    from app.domains.collab import queries as cq

    mentor, executor = u(), u()
    day = date(2026, 12, 21)
    old = {
        "assignments": [
            {
                "employee_id": str(mentor),
                "role_in_work": "mentor",
                "allocation_percent": 10,
            },
            {
                "employee_id": str(executor),
                "role_in_work": "execution",
                "allocation_percent": 40,
            },
        ]
    }

    def merge(spec: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any] | None:
        return cq._merge_preserved_draft_spec(spec, patch, is_patch=True)

    def roles(spec: dict[str, Any] | None) -> list[tuple[UUID, int, date, date, str]]:
        return cq._work_role_entries(
            cast(
                cm.CollabWork,
                NS(
                    draft_spec=spec,
                    allocation_percent=40,
                    window_start=day,
                    window_end=day,
                ),
            )
        )

    candidate = cast(
        cq.WorkCandidateOut,
        NS(employee_id=executor, display_name="Alice", default_mentor=None),
    )
    chosen = plan_tools._cand_spec_patch(candidate, mentor_checked=False)
    sim = merge(merge(old, plan_tools._cand_spec_patch(None)) or {}, chosen)
    assert roles(sim) == roles(merge(old, chosen))
    candidate.default_mentor = NS(
        mentor_employee_id=mentor, mentor_name="Mentor", mentor_days_per_week=0.5
    )  # type: ignore[assignment]
    confirmed = roles(merge(old, plan_tools._cand_spec_patch(candidate)))
    assert sum(row[1] for row in confirmed if row[0] == mentor) == 10


def test_nere2622_cb2_cb3_materialized_draft_sync_and_compare_no_double_count(
    db: Session, env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NERE-2622 CB2/CB3: single assignment truth & real DB compare no double-count."""
    from app.domains.collab import queries

    _mode(db, env.oid, True, "open")
    own = _p(db, env, "owner")
    ea, eb1, eb2 = env.users["emp_a"][1], env.users["emp_b1"][1], env.users["emp_b2"][1]
    W3, W3_E = date(2026, 12, 21), date(2026, 12, 25)
    w3s, w3e = W3.isoformat(), W3_E.isoformat()
    cw_cols = "employee_id week_start other_percent confirmed_by_user_id"
    cw = _ins(
        db,
        env.oid,
        cap.CapacityWeek,
        cw_cols,
        (eb2, W3, 0, env.users["admin"][0]),
        (ea, W3, 50, env.users["admin"][0]),
    )
    wid_1, wid_2, gid_tmp = str(u()), str(u()), str(u())
    bw = {"goal_id": gid_tmp, "deliverable": "", "window_start": w3s, "window_end": w3e}
    ops = [
        {
            "op": "add_work",
            "work": {"work_id": k, "title": t, "allocation_percent": p, **bw},
        }
        for k, t, p in [(wid_1, "主", 40), (wid_2, "辅", 30)]
    ] + [
        {
            "op": "upsert_commitment",
            "commitment": {
                "commitment_id": str(u()),
                "work_id": k,
                "person_id": str(pid),
                "allocation_percent": p,
                "start_date": w3s,
                "end_date": w3e,
                "role_in_work": rl,
            },
        }
        for k, pid, p, rl in [
            (wid_1, eb2, 40, "execution"),
            (wid_1, ea, 10, "mentor"),
            (wid_2, eb2, 30, "execution"),
        ]
    ]
    ng = {"title": "物化", "description": "", "target_start": w3s, "target_end": w3e}
    gid = queries.materialize_bot_draft(
        own, db, u(), {}, {"new_goal": ng, "ops": ops}
    ).id
    db.commit()
    try:
        adm = _p(db, env, "admin")
        sa = store.get_or_create_goal_session(db, own, gid)
        det = queries.get_goal_detail(own, db, gid, plan_scope=True)
        w1 = next(x for x in det.works if not x.is_stage and x.title == "主")
        w2 = next(x for x in det.works if not x.is_stage and x.title == "辅")

        cr = tools.call(
            db,
            adm,
            store.get_or_create_goal_session(db, adm, gid),
            [],
            "plan_canvas_ai",
            {"action": "compare_plan_schedules", "goal_id": str(gid)},
        )
        assert isinstance(cr, dict) and all(
            o["unassigned_count"] == 0 for o in cr["options"]
        )
        assert any(
            o["key"] == "balanced" and o["peak_load_percent"] == 70
            for o in cr["options"]
        )

        original = queries.list_work_candidates

        def only_candidate(
            p: Any, session: Any, goal_id: Any, work_id: Any, **kw: Any
        ) -> Any:
            result = original(p, session, goal_id, work_id, **kw)
            selected = {w1.id: eb2, w2.id: ea}[work_id]
            return result.model_copy(
                update={
                    "candidates": [
                        c for c in result.candidates if c.employee_id == selected
                    ]
                }
            )

        with db.begin_nested() as sp, monkeypatch.context() as mp:
            row = db.get_one(cm.CollabWork, w2.id)
            row.allocation_percent = 10
            db.flush()
            mp.setattr(queries, "list_work_candidates", only_candidate)
            out = tools.call(
                db,
                adm,
                store.get_or_create_goal_session(db, adm, gid),
                [],
                "plan_canvas_ai",
                {"action": "compare_plan_schedules", "goal_id": str(gid)},
            )
            assert isinstance(out, dict)
            balanced = next(o for o in out["options"] if o["key"] == "balanced")
            assert (
                balanced["unassigned_count"],
                balanced["peak_load_percent"],
            ) == (0, 70)
            assert balanced["mentor_pair_count"] == 1
            sp.rollback()

        cs: list[schemas.Message] = []
        up = {
            "id": str(w1.id),
            "candidate_id": str(eb1),
            "allocation_percent": 20,
            "mentor_checked": False,
        }
        tools.call(
            db,
            own,
            sa,
            cs,
            "plan_canvas_ai",
            {
                "action": "propose_plan_changes",
                "goal_id": str(gid),
                "summary": "换",
                "upsert_works": [up],
            },
        )
        sc0 = next(c for c in cs if isinstance(c, schemas.PlanChangeCard))
        sd0 = next(d for d in sc0.diffs if d.work_id == w1.id)
        assert (sd0.before_assignee_name, sd0.after_assignee_name) == (
            "合成乙二",
            "合成乙一",
        )
        assert sc0._plan_patch_payload is not None
        p_in = queries.GoalPatchInput.model_validate(sc0._plan_patch_payload["patch"])
        queries.update_goal(own, db, gid, p_in)
        pv = queries.publish_preview(own, db, gid)
        w1_i = {
            (i.employee_id, i.role_in_work, i.allocation_percent)
            for i in pv.invitations
            if i.work_id == w1.id
        }
        assert w1_i == {(eb1, "execution", 20), (ea, "mentor", 10)}

        rev = queries.get_goal_detail(own, db, gid, plan_scope=True).revision
        w2u = queries.WorkUpsertInput(
            id=w2.id,
            parent_work_id=w2.parent_work_id,
            title=w2.title,
            window_start=w2.window_start,
            window_end=w2.window_end,
            allocation_percent=20,
        )
        queries.update_goal(
            own,
            db,
            gid,
            queries.GoalPatchInput(expected_revision=rev, upsert_works=[w2u]),
        )
        pv2 = queries.publish_preview(own, db, gid)
        assert [
            (i.employee_id, i.allocation_percent)
            for i in pv2.invitations
            if i.work_id == w2.id
        ] == [(eb2, 20)]
        from fastapi import HTTPException

        from app.domains.collab import policy as cp

        hid_spec = {
            "candidate_id": str(eb2),
            "mentor_employee_id": str(eb1),
            "mentor_checked": True,
            "assignments": [
                {
                    "employee_id": str(eb2),
                    "role_in_work": "execution",
                    "allocation_percent": 40,
                },
                {
                    "employee_id": str(eb1),
                    "role_in_work": "mentor",
                    "allocation_percent": 10,
                },
            ],
        }
        emps_h = {
            ea: db.get_one(om.Employee, ea),
            eb1: db.get_one(om.Employee, eb1),
            eb2: db.get_one(om.Employee, eb2),
        }
        for bad_inc, patch_flag in (
            ({"candidate_id": str(ea)}, True),
            ({"candidate_id": str(ea)}, False),
            ({"mentor_employee_id": str(ea)}, False),
            (
                {
                    "assignments": [
                        {"employee_id": str(ea), "role_in_work": "execution"}
                    ]
                },
                False,
            ),
        ):
            with pytest.raises(HTTPException) as hid_exc:
                queries._merge_preserved_draft_spec(
                    hid_spec,
                    bad_inc,
                    is_patch=patch_flag,
                    principal=own,
                    vis=cp.VisibilityMode.DEPARTMENT_SCOPED,
                    emps=emps_h,
                )
            assert hid_exc.value.status_code == 403
        for keep_inc in (None, {}, {"note": "edit"}):
            kept_res = queries._merge_preserved_draft_spec(
                hid_spec,
                keep_inc,
                is_patch=False,
                principal=own,
                vis=cp.VisibilityMode.DEPARTMENT_SCOPED,
                emps=emps_h,
            )
            assert kept_res is not None
            assert kept_res.get("candidate_id") == str(eb2)
            assert kept_res.get("mentor_employee_id") == str(eb1)
            assert {
                (r["employee_id"], r["role_in_work"]) for r in kept_res["assignments"]
            } == {(str(eb2), "execution"), (str(eb1), "mentor")}
        hid_only_asg: dict[str, Any] = {
            "assignments": [
                {
                    "employee_id": str(eb2),
                    "role_in_work": "execution",
                    "allocation_percent": 30,
                },
                {
                    "employee_id": str(eb1),
                    "role_in_work": "mentor",
                    "allocation_percent": 10,
                },
            ]
        }
        for is_p, pay in ((True, {"assignments": None}), (False, None)):
            kept_only = queries._merge_preserved_draft_spec(
                hid_only_asg,
                pay,
                is_patch=is_p,
                principal=own,
                vis=cp.VisibilityMode.DEPARTMENT_SCOPED,
                emps=emps_h,
            )
            assert kept_only is not None
            assert {
                (r["employee_id"], r["role_in_work"]) for r in kept_only["assignments"]
            } == {(str(eb2), "execution"), (str(eb1), "mentor")}
    finally:
        db.exec(delete(cm.CollabWork).where(col(cm.CollabWork.goal_id) == gid))
        db.exec(delete(cm.CollabGoal).where(col(cm.CollabGoal.id) == gid))
        db.exec(
            delete(cap.CapacityWeek).where(
                col(cap.CapacityWeek.id).in_([r.id for r in cw])
            )
        )
        db.commit()
