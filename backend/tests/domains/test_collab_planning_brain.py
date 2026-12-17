"""Spec-First tests for Track D1a planning brain, bottlenecks & RT."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from typing import Any, cast
from uuid import UUID, uuid4

import pydantic
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, func, select

from app.core.security import create_access_token
from app.domains.collab import rt_feedback
from app.domains.inbox.models import InboxItem, InboxKind
from app.domains.profile.models import ProfileVersion as PV
from app.main import app
from tests.domains import test_collab_bot_im as bi
from tests.domains.test_collab_bot_im import env as env  # noqa: F401

_JG = bi.re.compile(r"(WorldGraph|GraphPatch|RelationEdge|CommitmentEdge)", bi.re.I)


def _api(cl: TestClient, e: bi._Env, m: str, p: str) -> Any:
    t = create_access_token(e.users["owner"][0], expires_delta=timedelta(minutes=30))
    u = f"{bi.settings.API_V1_STR}/orgs/{e.oid}/collab{p}"
    return getattr(cl, m)(u, headers={"Authorization": f"Bearer {t}"})


def _pg(db: Any, p: Any, s: Any, a: Any, cb: Any = None) -> dict[str, Any]:
    arg: Any = {"function": "propose_graph_patch", "arguments": a}
    res = bi.tools.call(db, p, s, [], "coordination", arg, on_collab_read=cb)
    assert isinstance(res, dict)
    return res


def _draft(
    db: Session, cl: TestClient, e: bi._Env, pv_a: dict[str, Any], is_grp: bool
) -> tuple[dict[str, Any], dict[str, Any], str]:
    own = bi._p(db, e, "owner")
    se, snap = bi._s(db, own), bi._freeze(db, e.oid)
    pv = _pg(db, own, se, pv_a)
    assert pv["is_feasible"] and pv["verdict"] == "feasible", pv
    assert bi._freeze(db, e.oid) == snap
    cards: list[bi.schemas.Message] = []
    fn, a = bi.collab_tools.call_collab_function, {**pv_a, "note": "GraphPatch"}
    sub = fn(db, own, "submit_patch_for_confirmation", a, cards=cards)
    assert isinstance(sub, dict) and bi._freeze(db, e.oid) == snap
    cid = str(sub["card_id"])
    assert cast(dict[str, Any], sub["detail_link"])["href"] == f"/collab?draft={cid}"
    assert not _JG.search(cards[0].model_dump_json())
    bi.core._save(db, se, cards, None, own)
    db.commit()
    gd = _api(cl, e, "get", f"/draft-cards/{cid}").json()
    pr = _api(cl, e, "post", f"/draft-cards/{cid}/preview").json()
    assert not _JG.search(bi.json.dumps(gd, ensure_ascii=False))
    CP = bi.cm.CollabPatch
    n0 = db.exec(select(func.count()).select_from(CP).where(CP.org_id == e.oid)).one()
    if is_grp:
        bar = Barrier(2)

        def _race() -> Any:
            with TestClient(app) as c:
                bar.wait(timeout=10)
                return _api(c, e, "post", f"/draft-cards/{cid}/submit")

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1, f2 = pool.submit(_race), pool.submit(_race)
            s1, s2 = f1.result(timeout=15), f2.result(timeout=15)
    else:
        s1, s2 = (_api(cl, e, "post", f"/draft-cards/{cid}/submit") for _ in (0, 1))
    assert gd["is_group"] is is_grp and pr["verdict"] == "feasible"
    assert s1.status_code == 201 and s2.status_code == 201
    j1, j2 = cast(dict[str, Any], s1.json()), cast(dict[str, Any], s2.json())
    if is_grp:
        gid_s = j1["patch_group_id"]
        assert gid_s == j2["patch_group_id"]
        ids = {x["id"] for x in j1["patches"]}
        assert ids == {x["id"] for x in j2["patches"]} and len(ids) == len(
            pv_a["members"]
        )
        db.expire_all()
        rows = db.exec(
            select(CP).where(CP.org_id == e.oid, CP.patch_group_id == UUID(gid_s))
        ).all()
        n1 = db.exec(
            select(func.count()).select_from(CP).where(CP.org_id == e.oid)
        ).one()
        assert {str(r.id) for r in rows} == ids and n1 - n0 == len(pv_a["members"])
    return j1, j2, cid


def test_bottleneck_hold_recomputed(db: Session, env: bi._Env) -> None:
    e, cm = env, bi.cm
    bi._mode(db, e.oid, True, "open")
    p = bi._p(db, e, "owner")
    c = db.exec(
        select(cm.CollabCommitment).where(
            cm.CollabCommitment.org_id == e.oid,
            cm.CollabCommitment.work_id == e.w2,
            cm.CollabCommitment.employee_id == e.users["emp_a"][1],
        )
    ).one()
    op = bi._cmt_op(str(c.employee_id), str(c.work_id), 60)
    op["commitment"]["commitment_id"] = str(c.id)
    hold = bi._ins(
        db,
        e.oid,
        cm.CollabPatch,
        "goal_id kind status ops proposed_by_user_id hold_expires_at",
        (
            e.gid,
            cm.PatchKind.PROPOSE,
            cm.PatchStatus.PENDING,
            [op],
            p.user_id,
            datetime.now(UTC) + timedelta(hours=1),
        ),
    )
    try:
        bn = _pg(db, p, bi._s(db, p), {"goal_id": str(e.gid), "ops": [op]})[
            "bottlenecks"
        ]
        row = next(
            x for x in bn["overloaded_people"] if x["person_id"] == str(c.employee_id)
        )
        assert row["total_load"] == 80 and isinstance(row["lower_bound"], bool)
    finally:
        db.delete(hold[0] if isinstance(hold, list) else hold)
        db.flush()


@pytest.fixture(scope="module")
def brain(db: Session, env: bi._Env) -> dict[str, Any]:  # noqa: F811
    oid, w1, w2, w2e = env.oid, bi.W1, bi.W2, bi.W2_E
    CD, SV, cm = bi.capm.CapabilityDefinition, bi.capm.CapabilitySchemaVersion, bi.cm
    for r in db.exec(select(CD).where(CD.org_id == oid)).all():
        r.category = "eng"
        db.add(r)
    db.get_one(cm.CollabGoal, env.gid).priority = 80
    sv = db.exec(select(SV).where(SV.org_id == oid)).one()
    fe = db.exec(select(CD).where(CD.org_id == oid, CD.key == "frontend")).one()
    ma, bp, lo, lw, lc_a, lc_b, u_ma = (uuid4() for _ in range(7))
    own, adm = env.users["owner"][0], env.users["admin"][0]
    ea, b1, mb = env.users["emp_a"][1], env.users["emp_b1"][1], env.users["emp_b2"][1]
    rq = [{"key": "backend", "minimum_level": "routine", "required": True}]
    c0: dict[str, Any] = {"id": str(uuid4()), "capability_definition_id": str(fe.id)}
    ev = [{"id": str(uuid4())}]
    cl = [c0 | {"level": "routine", "assessment_status": "confirmed", "evidence": ev}]
    q2 = select(PV).where(PV.org_id == oid, PV.subject_employee_id == mb)
    pv_b2 = db.exec(q2).one()
    pv_b2.snapshot = {"claims": cl}
    db.add(pv_b2)
    exp, K = datetime.now(UTC) + timedelta(hours=1), bi.em.EvidenceKind.WORK_RECORD
    V, h_op = bi.em.Visibility.STANDARD, [bi._cmt_op(str(ea), str(lw), 10)]
    add = lambda m, c, *r: bi._ins(db, oid, m, c, *r)  # noqa: E731
    e_c = "subject_employee_id kind source source_ref title content visibility provenance content_hash"
    cw_c = "employee_id week_start other_percent confirmed_by_user_id"
    pv_c = "subject_employee_id revision schema_version_id snapshot published_at published_by"
    g_c = "id title priority target_start target_end status owner_user_id"
    w_c = "id goal_id title window_start window_end required_capabilities allocation_percent"
    c_c = "id goal_id work_id employee_id allocation_percent start_date end_date"
    p_c = "goal_id kind status ops proposed_by_user_id hold_expires_at"
    e_u = bi.om.Employee
    db_b = db.get_one(e_u, b1).department_id
    add(e_u, "id department_id display_name", (ma, env.da, "甲"), (bp, db_b, "乙"))
    ml_ma = f"cbi-ma-{u_ma.hex[:8]}@t.local"
    db.add(bi.User(id=u_ma, username=ml_ma, email=ml_ma, hashed_password="x"))
    db.flush()
    add(bi.om.OrgMembership, "user_id employee_id", (u_ma, ma))
    add(bi.em.Evidence, e_c, (bp, K, "manual", "m1", "m", {}, V, {}, "h1"))
    add(bi.cap.CapacityWeek, cw_c, (ma, w2, 10, adm), (bp, w2, 0, adm))
    pv_r = (ma, 1, sv.id, {"claims": cl}, bi.NOW, {"actor_type": "user"})
    pv_b = (bp, 1, sv.id, {"claims": []}, bi.NOW, {"actor_type": "user"})
    add(PV, pv_c, pv_r, pv_b)
    add(cm.CollabGoal, g_c, (lo, "低优", 20, w1, w2e, cm.GoalStatus.ACTIVE, own))
    add(cm.CollabWork, w_c, (lw, lo, "维护", w2, w2e, rq, 40))
    r1, r2 = (lc_a, lo, lw, ea, 40, w2, w2e), (lc_b, lo, lw, b1, 70, w2, w2e)
    add(cm.CollabCommitment, c_c, r1, r2)
    p_r = (lo, cm.PatchKind.PROPOSE, cm.PatchStatus.PENDING, h_op, own, exp)
    add(cm.CollabPatch, p_c, p_r)
    db.commit()
    return {"e": env, "ma": ma, "mb": mb, "bp": bp, "lo": lo, "lc": (lc_a, lc_b)}


def test_d1_3_bottlenecks(db: Session, brain: dict[str, Any]) -> None:
    e: bi._Env = brain["e"]
    ea, b1 = str(e.users["emp_a"][1]), str(e.users["emp_b1"][1])
    ma, mb, bp, w2 = str(brain["ma"]), str(brain["mb"]), str(brain["bp"]), str(e.w2)
    bi._mode(db, e.oid, True, "department_scoped")
    own, ea_p = bi._p(db, e, "owner"), bi._p(db, e, "emp_a")
    s_own, reads = bi._s(db, own), set[str]()
    ops = [bi._cmt_op(ea, w2, 50), bi._cmt_op(b1, w2, 50), bi._cmt_op(bp, w2, 20)]
    arg = {"goal_id": str(e.gid), "ops": ops}
    bn = _pg(db, own, s_own, arg, reads.update)["bottlenecks"]
    assert not bn["withheld"] and bn["has_redacted_cross_department"]
    assert bn["has_redacted_mentee_candidates"]
    assert bn["has_redacted_displaceable_commitments"]
    bi._hide(e, bn)
    ov = {x["person_id"]: x for x in bn["overloaded_people"]}
    assert ov[ea]["total_load"] == 150 and ov[ea]["lower_bound"] is False
    assert (
        ov["redacted"]["total_load"] is None and ov["redacted"]["lower_bound"] is None
    )
    mc = bn["mentee_candidates"]
    assert [m["person_id"] for m in mc] == [ma] and mc[0][
        "match_kind"
    ] == "adjacent_capability"
    dcs = bn["displaceable_commitments"]
    assert all("::hold::" not in str(d.get("commitment_id") or "") for d in dcs)
    vis = next(d for d in dcs if not d["person_redacted"])
    red = next(d for d in dcs if d["person_redacted"])
    assert vis["commitment_id"] == str(brain["lc"][0]) and red["commitment_id"] is None
    assert {ea, ma} <= reads and not ({mb, b1, bp} & reads)
    w_a = {"goal_id": str(e.gid), "ops": [bi._cmt_op(b1, w2, 50)]}
    wh = _pg(db, ea_p, bi._s(db, ea_p), w_a)
    assert wh["verdict"] == "withheld" and wh["bottlenecks"]["withheld"]
    assert not wh["bottlenecks"]["overloaded_people"]
    bi._mode(db, e.oid, True, "open")
    op_bn = _pg(db, own, bi._s(db, own), arg)["bottlenecks"]
    assert not op_bn["has_redacted_cross_department"]
    assert mb in {m["person_id"] for m in op_bn["mentee_candidates"]}


def test_group_bottleneck_work_union(db: Session, brain: dict[str, Any]) -> None:
    e = brain["e"]
    bi._mode(db, e.oid, True, "open")
    p = bi._p(db, e, "owner")
    low = db.get_one(bi.cm.CollabCommitment, brain["lc"][0])
    eid, w1, w2 = str(low.employee_id), str(e.w2), str(low.work_id)
    a = {"goal_id": str(e.gid), "ops": [bi._cmt_op(eid, w1, 10)]}
    b = {"goal_id": str(brain["lo"]), "ops": [bi._cmt_op(eid, w2, 10)]}
    for members in ([a, b], [b, a]):
        bn = _pg(db, p, bi._s(db, p), {"members": members})["bottlenecks"]
        rows = [x for x in bn["overloaded_people"] if x["person_id"] == eid]
        assert len(rows) == 1 and set(rows[0]["work_ids"]) == {w1, w2}


def test_d1_4_5_6(db: Session, client: TestClient, brain: dict[str, Any]) -> None:
    e: bi._Env = brain["e"]
    ma, w2 = str(brain["ma"]), str(e.w2)
    bi._mode(db, e.oid, True, "open")
    w1s, w2s, w2e = bi.W1.isoformat(), bi.W2.isoformat(), bi.W2_E.isoformat()
    rm = {"op": "remove_work", "work_id": w2}
    ng_m = {"title": "x", "target_start": w1s, "target_end": w2e}
    mod = bi.collab_tools.COLLAB_INPUT_MODELS["submit_patch_for_confirmation"]
    m_b = [{"goal_id": str(e.gid), "ops": [rm]}, {"goal_id": str(uuid4()), "ops": [rm]}]
    b1 = {"goal_id": str(e.gid), "new_goal": ng_m, "ops": [rm]}
    b2 = {"new_goal": ng_m, "ops": [rm], "patch_id": str(uuid4())}
    for bad in (b1, b2, {"members": m_b, "ops": []}):
        with pytest.raises(pydantic.ValidationError):
            mod.model_validate(bad)
    ng = {"title": "新目标WorldGraph", "priority": 60}
    ng |= {"target_start": w2s, "target_end": w2e, "context_department_id": str(e.da)}
    tw = {
        "work_id": "tw1",
        "goal_id": "tg1",
        "title": "联调 GraphPatch",
        "deliverable": "交付 RelationEdge",
        "window_start": w2s,
        "window_end": w2e,
    }
    ops_ng = [{"op": "add_work", "work": tw}, bi._cmt_op(ma, "tw1", 20)]
    s1, s2, _ = _draft(db, client, e, {"new_goal": ng, "ops": ops_ng}, False)
    assert s1["id"] == s2["id"]
    gw = tw | {"work_id": "gw1", "goal_id": str(e.gid)}
    rms = [{"op": "remove_commitment", "commitment_id": str(c)} for c in brain["lc"]]
    m1_o = [{"op": "add_work", "work": gw}, bi._cmt_op(ma, "gw1", 20)]
    m1 = {"goal_id": str(e.gid), "ops": m1_o, "note": "WorldGraph"}
    m2 = {"goal_id": str(brain["lo"]), "ops": rms, "note": "CommitmentEdge"}
    g1, g2, cid = _draft(db, client, e, {"members": [m1, m2]}, True)
    assert g1["patch_group_id"] == g2["patch_group_id"] and len(g1["patches"]) == 2
    ng_m2 = {**ng, "title": "联动新目标 RelationEdge"}
    mw = {**tw, "work_id": "mw1"}
    m1_x = {"goal_id": str(brain["lo"]), "ops": rms, "note": "WorldGraph"}
    m2_x = {
        "new_goal": ng_m2,
        "ops": [{"op": "add_work", "work": mw}, bi._cmt_op(ma, "mw1", 5)],
        "note": "GraphPatch",
    }
    mx1, _, _ = _draft(db, client, e, {"members": [m1_x, m2_x]}, True)
    assert (
        len(mx1["patches"]) == 2
        and mx1["patches"][0]["goal_id"] != mx1["patches"][1]["goal_id"]
    )
    assert not _JG.search(bi.json.dumps(bi.collab_tools.COLLAB_COORDINATION_FUNCTIONS))
    prow = db.get(bi.cm.CollabPatch, UUID(g1["patches"][0]["id"]))
    assert prow is not None
    prow.status = bi.cm.PatchStatus.WITHDRAWN
    db.add(prow)
    db.commit()
    assert _api(client, e, "post", f"/draft-cards/{cid}/submit").status_code == 409
    # Post-preview state change invalidates submit with zero new patches written
    own = bi._p(db, e, "owner")
    se, cds = bi._s(db, own), list[bi.schemas.Message]()
    st_ops = [
        {"op": "add_work", "work": {**tw, "work_id": "sw1"}},
        bi._cmt_op(ma, "sw1", 5),
    ]
    st_args = {
        "members": [m1_x, {"new_goal": {**ng, "title": "待失效草稿"}, "ops": st_ops}]
    }
    st_sub = bi.collab_tools.call_collab_function(
        db, own, "submit_patch_for_confirmation", st_args, cards=cds
    )
    st_cid = str(cast(dict[str, Any], st_sub)["card_id"])
    bi.core._save(db, se, cds, None, own)
    db.commit()
    pv1 = _api(client, e, "post", f"/draft-cards/{st_cid}/preview")
    assert pv1.status_code == 200
    assert pv1.json()["verdict"] == "feasible" and len(pv1.json()["members"]) == 2
    CP = bi.cm.CollabPatch
    n_before = db.exec(
        select(func.count()).select_from(CP).where(CP.org_id == e.oid)
    ).one()
    cw = db.exec(
        select(bi.cap.CapacityWeek).where(
            bi.cap.CapacityWeek.org_id == e.oid,
            bi.cap.CapacityWeek.employee_id == brain["ma"],
        )
    ).one()
    cw.other_percent = 95
    db.add(cw)
    db.commit()
    try:
        pv2 = _api(client, e, "post", f"/draft-cards/{st_cid}/preview")
        assert pv2.status_code == 200 and not pv2.json()["is_feasible"]
        assert _api(client, e, "post", f"/draft-cards/{st_cid}/submit").status_code in {
            409,
            422,
        }
        assert (
            db.exec(
                select(func.count()).select_from(CP).where(CP.org_id == e.oid)
            ).one()
            == n_before
        )
    finally:
        cw.other_percent = 10
        db.add(cw)
        db.commit()


def test_d1a_7_rt_event(db: Session, brain: dict[str, Any]) -> None:
    e: bi._Env = brain["e"]
    bi._mode(db, e.oid, True, "department_scoped")
    II, ev_fn = InboxItem, rt_feedback.evaluate_rt_feedback_for_org
    pl = {"work_id": str(e.w2), "delay_days": 7}
    assert ev_fn(db, e.oid, trigger_kind="work_delay", payload=pl) >= 1
    db.commit()
    p = bi._p
    own, b1, fr = p(db, e, "owner"), p(db, e, "emp_b1"), p(db, e, "foreign")
    q = select(II).where(II.org_id == e.oid, II.recipient_user_id == own.user_id)
    it = db.exec(q.where(II.kind == InboxKind.CAPACITY, II.target_id == e.gid)).first()
    assert it is not None
    tok, snap = it.message.rpartition("rt_event=")[2].strip(), bi._freeze(db, e.oid)
    arg = {"goal_id": str(e.gid), "rt_event": tok}
    ctx = bi._cc(db, own, bi._s(db, own), "inspect_graph", arg)["rt_feedback_context"]
    assert ctx["read_only"] is True and ctx["rt_event"] == tok
    assert bi._freeze(db, e.oid) == snap
    bad = {"rt_event": tok}
    a1, a2 = {"goal_id": str(uuid4()), **bad}, {"goal_id": str(e.gid), "rt_event": "x"}
    for c, a in ((b1, arg), (own, a1), (own, a2), (own, bad), (fr, arg)):
        with pytest.raises(bi.commit_gate.CollabNotFound):
            bi.collab_tools.call_collab_function(db, c, "inspect_graph", a)
