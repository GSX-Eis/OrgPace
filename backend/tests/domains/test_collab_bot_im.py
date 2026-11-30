"""Spec-First tests (C1-C5 & Policy Shell) for 5 read-only collab primitives."""

from __future__ import annotations

import json
import re
from collections.abc import Generator
from dataclasses import replace
from datetime import UTC, date, datetime
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from pydantic import JsonValue
from sqlmodel import Session, col, select

from app.authz.deps import get_org_principal
from app.authz.principal import Principal
from app.core.db import engine
from app.domains import scheduling_core as sc
from app.domains.bot import collab_tools, delivery, prompts, schemas, store, tools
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
            cl: dict[str, Any] = {
                "id": str(u()),
                "capability_definition_id": str(cd.id),
            }
            cl |= {
                "level": "routine",
                "assessment_status": "confirmed",
                "evidence": refs,
            }
            pv_row = (eid, 1, sv.id, {"claims": [cl]}, NOW, {"actor_type": "user"})
            put(ProfileVersion, pvc, pv_row)
        sdb.commit()
    try:
        yield e
    finally:
        session.rollback()
        with Session(engine) as cdb:
            delete_test_organization(cdb, org, e.foid)
            cleanup_new_users(cdb, ex_uids)
            cdb.commit()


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
        (cm.CollabWork, cm.CollabCommitment, cm.CollabPatch, cm.CollabPatchApproval),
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
    c5 = {
        "inspect_people",
        "inspect_graph",
        "analyze_output",
        "propose_graph_patch",
        "solve_schedule",
    }
    if ch == "slack":
        assert len(defs) <= 29 and fns == c5
        assert not ({"prepare_plan_proposal", "prepare_leave", "get_demand"} & names)
    else:
        assert (len(defs) == 29) if role == "admin" else (len(defs) <= 29)
        assert c5 <= fns and ("prepare_plan_proposal" in names) is (role != "emp_a")
    assert "submit_patch_for_confirmation" not in fns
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
        )
    )
    assert "submit_patch_for_confirmation" not in pr
    _mode(db, env.oid, False)
    try:
        off_names = {t.name for t in tools.definitions(p, db=db, channel=ch)}
        assert "coordination" not in off_names
        off_pr = prompts.system_prompt(db, p, ch)
        assert "inspect_people" not in off_pr and "propose_graph_patch" not in off_pr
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
    w1s, w1e, w2s, w2e = (
        W1.isoformat(),
        W1_E.isoformat(),
        W2.isoformat(),
        W2_E.isoformat(),
    )
    nw1, nw2, aw = str(u()), str(u()), str(u())

    def wk(
        wid: str, title: str, kind: str, sd: str, ed: str, **ex: Any
    ) -> dict[str, Any]:
        return {
            "work_id": wid,
            "goal_id": gid,
            "title": title,
            "deliverable": title,
            "window_start": sd,
            "window_end": ed,
            "work_kind": kind,
            **ex,
        }

    def cm_d(pid: str, wid: str, sd: str, ed: str, **ex: Any) -> dict[str, Any]:
        return {
            "commitment_id": str(u()),
            "person_id": pid,
            "work_id": wid,
            "allocation_percent": 20,
            "start_date": sd,
            "end_date": ed,
            **ex,
        }

    ops: list[JsonValue] = [
        {
            "op": "split_work",
            "source_work_id": w1,
            "new_works": [
                wk(
                    nw1, "带教评审", "review_mentoring", w1s, w1e, allocation_percent=20
                ),
                wk(nw2, "核心实现", "execution", w1s, w1e, allocation_percent=30),
            ],
            "new_relations": [
                {
                    "relation_id": str(u()),
                    "relation_type": "person_collaboration",
                    "source_id": b1_id,
                    "target_id": ea_id,
                    "kind": "mentor_review",
                    "work_id": nw1,
                }
            ],
            "new_commitments": [cm_d(b1_id, nw1, w1s, w1e, role_in_work="mentor")],
        },
        {"op": "add_work", "work": wk(aw, "验收确认", "verification", w2s, w2e)},
        {
            "op": "add_relation",
            "relation": {
                "relation_id": str(u()),
                "relation_type": "work_dependency",
                "source_id": nw2,
                "target_id": aw,
                "kind": "finish_to_start",
            },
        },
        {"op": "upsert_commitment", "commitment": cm_d(b2_id, aw, w2s, w2e)},
        {
            "op": "shift_work_window",
            "work_id": w2,
            "delta_days": 7,
            "shift_commitments": False,
        },
        {
            "op": "inject_rt_feedback",
            "kind": "work_delay",
            "work_id": w2,
            "delay_days": 3,
        },
    ]
    res = _cc(db, ea, sa, "propose_graph_patch", {"goal_id": gid, "ops": ops})
    joined = "\n".join(str(x) for x in cast(list[Any], res["plain_summary"]))
    assert all(
        w in joined
        for w in (
            "拆分为 2 项协作工作",
            "老带新结对建议",
            "跨部门协作成员（已脱敏）",
            "协作邀请",
            "延期影响提示",
            "调整工作先后顺序",
        )
    )
    _hide(env, res)
    assert _INTERNAL_TERM_RE.search(json.dumps(res, ensure_ascii=False)) is None
    all10 = "\n".join(
        collab_tools._plain_op_summary(
            [
                {"op": "remove_work", "work_id": w1},
                {
                    "op": "merge_works",
                    "source_work_ids": [w1, w2],
                    "merged_work": {"work_id": str(u()), "title": "合并联调"},
                },
                {"op": "remove_relation", "relation_id": str(u())},
                {"op": "remove_commitment", "commitment_id": str(u())},
                {"op": "inject_rt_feedback", "kind": "load_change"},
            ],
            ea,
            collab_tools.cp.VisibilityMode.DEPARTMENT_SCOPED,
            {},
            {w1: "接口"},
        )
    )
    assert all(
        w in all10
        for w in (
            "移除工作项：接口",
            "合并为协作工作：合并联调",
            "解除协作",
            "取消一项",
            "负荷调整",
        )
    )
    assert _INTERNAL_TERM_RE.search(all10) is None
    for bad_ops in ([{"op": "bad"}], [{"op": "remove_work", "work_id": str(u())}]):
        err = _cc(db, ea, sa, "propose_graph_patch", {"goal_id": gid, "ops": bad_ops})
        assert "error" in err and _INTERNAL_TERM_RE.search(json.dumps(err)) is None
        with pytest.raises(HTTPException) as exc:
            collab_tools.call_collab_function(
                db, ea, "propose_graph_patch", {"goal_id": gid, "ops": bad_ops}
            )
        assert exc.value.status_code == 422
    assert "error" in _cc(
        db, ea, sa, "propose_graph_patch", {"goal_id": gid, "ops": []}
    )
    assert _freeze(db, env.oid) == snap


def test_c4_solve_schedule_visibility_redaction_and_open_handoff(
    db: Session, env: _Env
) -> None:
    from sqlalchemy import delete

    sgid, sw1, sw2, own_uid = u(), u(), u(), env.users["owner"][0]
    rq: list[dict[str, JsonValue]] = [
        {"key": "backend", "minimum_level": "routine", "required": True}
    ]
    wc = "id goal_id title window_start window_end required_capabilities headcount allocation_percent"
    _ins(
        db,
        env.oid,
        cm.CollabGoal,
        "id title target_start target_end status owner_user_id",
        (sgid, "联合求解", W2, W2_E, cm.GoalStatus.ACTIVE, own_uid),
    )
    _ins(db, env.oid, cm.CollabWork, wc, (sw1, sgid, "核心A", W2, W2_E, rq, 1, 30))
    db.commit()
    try:
        snap, gid = _freeze(db, env.oid), str(sgid)
        _mode(db, env.oid, True, "department_scoped")
        ea = _p(db, env, "emp_a")
        sa = _s(db, ea)
        scoped = _cc(db, ea, sa, "solve_schedule", {"goal_id": gid})
        assert scoped["status"] == "withheld" and scoped["withheld"] is True
        assert scoped["has_redacted_cross_department"] is True
        assert scoped["suggested_ops"] == [] and scoped["assignments"] == []
        _hide(env, scoped)
        assert _INTERNAL_TERM_RE.search(json.dumps(scoped, ensure_ascii=False)) is None
        _ins(db, env.oid, cm.CollabWork, wc, (sw2, sgid, "核心B", W2, W2_E, rq, 1, 30))
        db.commit()
        snap2 = _freeze(db, env.oid)
        dual = _cc(db, ea, sa, "solve_schedule", {"goal_id": gid})
        assert (
            dual["status"] == "solved"
            and dual["withheld"] is False
            and dual["has_redacted_cross_department"] is True
        )
        assert dual["suggested_ops"] == [] and all(
            a["person_redacted"] is True for a in dual["assignments"]
        )
        _hide(env, dual)
        assert _freeze(db, env.oid) == snap2
        _mode(db, env.oid, True, "open")
        own, reads = _p(db, env, "owner"), set[str]()
        so = _s(db, own)
        opened = tools.call(
            db,
            own,
            so,
            [],
            "coordination",
            {"function": "solve_schedule", "arguments": {"goal_id": gid}},
            on_collab_read=reads.update,
        )
        assert isinstance(opened, dict) and opened["status"] == "solved"
        assert (
            opened["withheld"] is False and len(opened["suggested_ops"]) >= 2 and reads
        )
        pv = _cc(
            db,
            own,
            so,
            "propose_graph_patch",
            {"goal_id": gid, "ops": opened["suggested_ops"]},
        )
        assert (
            "error" not in pv
            and pv["plain_summary"]
            and _freeze(db, env.oid) == snap2
            and snap != snap2
        )
    finally:
        _mode(db, env.oid, True, "department_scoped")
        db.exec(delete(cm.CollabWork).where(col(cm.CollabWork.goal_id) == sgid))
        db.exec(delete(cm.CollabGoal).where(col(cm.CollabGoal.id) == sgid))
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
