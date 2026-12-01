"""Spec-First tests for Track D1a planning brain, bottlenecks & RT."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

import pydantic
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.core.security import create_access_token
from app.domains.collab import rt_feedback
from app.domains.inbox.models import InboxItem, InboxKind
from app.domains.profile.models import ProfileVersion as PV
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
    assert pv["is_feasible"] and pv["verdict"] == "feasible"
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
    s1, s2 = (_api(cl, e, "post", f"/draft-cards/{cid}/submit") for _ in (0, 1))
    assert gd["is_group"] is is_grp and pr["verdict"] == "feasible"
    assert s1.status_code == 201 and s2.status_code == 201
    return cast(dict[str, Any], s1.json()), cast(dict[str, Any], s2.json()), cid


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
    ma, bp, lo, lw, lc_a, lc_b = (uuid4() for _ in range(6))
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
    assert ov[ea]["total_load"] == 150 and ov["redacted"]["total_load"] is None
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
    tw = {"work_id": "tw1", "goal_id": "tg1", "title": "联调", "deliverable": "D"}
    tw |= {"window_start": w2s, "window_end": w2e}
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
    assert not _JG.search(bi.json.dumps(bi.collab_tools.COLLAB_COORDINATION_FUNCTIONS))
    prow = db.get(bi.cm.CollabPatch, UUID(g1["patches"][0]["id"]))
    assert prow is not None
    prow.status = bi.cm.PatchStatus.WITHDRAWN
    db.add(prow)
    db.commit()
    assert _api(client, e, "post", f"/draft-cards/{cid}/submit").status_code == 409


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
