"""Phase 4 planning brain evaluation: person-swap & bottleneck restructuring."""

from __future__ import annotations

from collections.abc import Generator
from datetime import timedelta
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.authz.deps import get_org_principal
from app.core.config import settings
from app.core.db import engine
from app.core.security import create_access_token
from app.domains import scheduling_core as sc
from app.domains.bot import collab_tools as ct
from app.domains.bot import core as bcore
from app.domains.bot import schemas as bs
from app.domains.bot import store as bstore
from app.domains.capability import models as capm
from app.domains.capacity import models as cap
from app.domains.collab import graph_store
from app.domains.collab import models as cm
from app.domains.evidence import models as em
from app.domains.model import pi_client
from app.domains.org import models as om
from app.domains.profile.models import ProfileVersion
from app.models import User
from tests.domains import test_collab_bot_im as bi
from tests.utils.org import cleanup_new_users, delete_test_organization

W1, W2, W2_E, NOW, u = bi.W1, bi.W2, bi.W2_E, bi.NOW, uuid4
_W2S, _W2E, _ct = W2.isoformat(), W2_E.isoformat(), ct.call_collab_function
_RQ = [{"key": "backend", "minimum_level": "routine", "required": True}]


def _mk_pool(
    db: Session, pfx: str, specs: tuple[tuple[str, int, list[Any]], ...]
) -> dict[str, Any]:
    oid, dept = u(), u()
    db.add(om.Organization(id=oid, slug=f"{pfx}-{oid.hex[:6]}", name=pfx))
    db.flush()

    def ins(c: Any, cols: str, *r: Any) -> Any:
        return bi._ins(db, oid, c, cols, *r)

    ins(om.Department, "id name", (dept, "Eng"))
    SV, CD = capm.CapabilitySchemaVersion, capm.CapabilityDefinition
    sv = ins(SV, "version status", (1, capm.SchemaStatus.ACTIVE))
    lv = [
        {"key": k, "label": k, "description": k}
        for k in ("needs_support", "routine", "mastery")
    ]
    cdc, rb = "schema_version_id key name category level_rubric", {"levels": lv}
    be, fe = (
        ins(CD, cdc, (sv.id, "backend", "后端", "eng", rb)),
        ins(CD, cdc, (sv.id, "frontend", "前端", "eng", rb)),
    )
    cm_, ppl, adm = {"backend": be.id, "frontend": fe.id}, {}, None
    ec = "subject_employee_id source source_ref title content_hash content kind visibility provenance status occurred_at"
    pc = "subject_employee_id revision schema_version_id snapshot published_at published_by"
    EK, EV, ES = (
        em.EvidenceKind.WORK_RECORD,
        em.Visibility.STANDARD,
        em.EvidenceStatus.ACTIVE,
    )
    for k, oth, caps in specs:
        uid, eid, ml = u(), u(), f"{pfx}-{u().hex[:8]}@t.local"
        db.add(User(id=uid, username=ml, email=ml, hashed_password="x"))
        db.flush()
        ins(om.Employee, "id department_id display_name", (eid, dept, k))
        mem = ins(om.OrgMembership, "user_id employee_id", (uid, eid))
        if k == "own":
            ins(
                om.RoleGrant,
                "membership_id role department_id",
                (mem.id, om.Role.ORG_ADMIN, None),
            )
            adm = uid
        ins(
            cap.CapacityWeek,
            "employee_id week_start other_percent confirmed_by_user_id",
            (eid, W2, oth, adm or uid),
        )
        cl = []
        for ck, lv_, st in caps:
            rf = f"{eid.hex[:6]}-{ck}-{u().hex[:4]}"
            ev = ins(
                em.Evidence, ec, (eid, "manual", rf, rf, rf, {}, EK, EV, {}, ES, NOW)
            )
            cl.append(
                {
                    "id": str(u()),
                    "capability_definition_id": str(cm_[ck]),
                    "level": lv_,
                    "assessment_status": st,
                    "evidence": [{"id": str(ev.id)}],
                }
            )
        ins(
            ProfileVersion,
            pc,
            (eid, 1, sv.id, {"claims": cl}, NOW, {"actor_type": "user"}),
        )
        ppl[k] = (uid, eid)
    assert adm is not None
    cs_c = "enabled visibility_mode approval_mode updated_by_user_id"
    ins(
        cap.CapacitySetting,
        cs_c,
        (True, cap.VisibilityMode.OPEN, cap.ApprovalMode.DIRECT_CONSENT, adm),
    )
    return {"oid": oid, "own": ppl["own"][0], "ppl": ppl}


@pytest.fixture(scope="module")
def eval_env() -> Generator[dict[str, dict[str, Any]]]:
    with Session(engine) as sdb:
        ex_u = set(sdb.exec(select(User.id)).all())
        M, R, C, T, NS = "mastery", "routine", "confirmed", "tentative", "needs_support"
        sp_a = (("own", 10, []), ("poly", 10, [("backend", M, C), ("frontend", R, C)]))
        sp_b = (
            ("own", 10, []),
            ("be", 50, [("backend", M, C)]),
            ("fe", 10, [("frontend", R, C)]),
            ("jr", 10, [("backend", NS, T)]),
        )
        sp_r = (
            ("own", 10, []),
            ("exp", 10, [("backend", M, C)]),
            ("jr", 10, [("backend", NS, T)]),
        )
        pa, pb, rg = (
            _mk_pool(sdb, "eva", sp_a),
            _mk_pool(sdb, "evb", sp_b),
            _mk_pool(sdb, "evr", sp_r),
        )
        ghi, glo, wlo, clo, oid, act = (
            u(),
            u(),
            u(),
            u(),
            rg["oid"],
            cm.GoalStatus.ACTIVE,
        )
        gc = "id title priority target_start target_end status owner_user_id"
        bi._ins(
            sdb,
            oid,
            cm.CollabGoal,
            gc,
            (ghi, "急A", 80, W1, W2_E, act, rg["own"]),
            (glo, "低B", 20, W1, W2_E, act, rg["own"]),
        )
        bi._ins(
            sdb,
            oid,
            cm.CollabWork,
            "id goal_id title window_start window_end required_capabilities allocation_percent",
            (wlo, glo, "维护", W2, W2_E, _RQ, 40),
        )
        bi._ins(
            sdb,
            oid,
            cm.CollabCommitment,
            "id goal_id work_id employee_id allocation_percent start_date end_date",
            (clo, glo, wlo, rg["ppl"]["exp"][1], 40, W2, W2_E),
        )
        rg |= {"ghi": ghi, "glo": glo, "clo": clo}
        sdb.commit()
    try:
        yield {"a": pa, "b": pb, "r": rg}
    finally:
        with Session(engine) as cdb:
            delete_test_organization(cdb, pa["oid"], pb["oid"], rg["oid"])
            cleanup_new_users(cdb, ex_u)
            cdb.commit()


def _hdr(uid: UUID) -> dict[str, str]:
    tok = create_access_token(uid, expires_delta=timedelta(minutes=30))
    return {"Authorization": f"Bearer {tok}"}


def _u(oid: UUID, p: str) -> str:
    return f"{settings.API_V1_STR}/orgs/{oid}/collab{p}"


def _w(
    wid: str, gid: str, k: str, caps: list[str], pct: int, par: str | None = None
) -> dict[str, Any]:
    rq = [{"key": c, "minimum_level": "routine", "required": True} for c in caps]
    w: dict[str, Any] = {
        "work_id": wid,
        "goal_id": gid,
        "title": wid,
        "deliverable": "ok",
        "work_kind": k,
        "window_start": _W2S,
        "window_end": _W2E,
        "allocation_percent": pct,
        "required_capabilities": rq,
    }
    return {"op": "add_work", "work": w | ({"parent_work_id": par} if par else {})}


def _r(rt: str, k: str, s: str, t: str, wid: str | None = None) -> dict[str, Any]:
    r: dict[str, Any] = {
        "relation_id": str(u()),
        "relation_type": rt,
        "source_id": s,
        "target_id": t,
        "kind": k,
    }
    return {"op": "add_relation", "relation": r | ({"work_id": wid} if wid else {})}


def _free(p: dict[str, Any]) -> int:
    loads = p.get("weekly_loads") or []
    return 70 - (int(loads[0][1]) if loads else 0)


def _plan_ops(
    bv: dict[str, Any], fv: dict[str, Any], bn: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    if bn and bn.get("mentee_candidates"):
        mid, jid, fp = (
            bn["overloaded_people"][0]["person_id"],
            bn["mentee_candidates"][0]["person_id"],
            next(iter(fv)),
        )
        return [
            _w("w_m", "tg", "review_mentoring", ["backend"], 15),
            _w("w_be", "tg", "execution", ["backend"], 30, "w_m"),
            _w("w_fe", "tg", "execution", ["frontend"], 30),
            _r("person_collaboration", "mentor_review", mid, jid, "w_be"),
            _r("work_dependency", "start_to_start", "w_be", "w_fe"),
            bi._cmt_op(mid, "w_m", 15),
            bi._cmt_op(jid, "w_be", 30),
            bi._cmt_op(fp, "w_fe", 30),
        ]
    poly = [i for i, p in bv.items() if i in fv and _free(p) >= 40]
    if poly:
        return [
            _w("w_full", "tg", "execution", ["backend", "frontend"], 40),
            bi._cmt_op(poly[0], "w_full", 40),
        ]
    bp, fp = next(iter(bv)), next(iter(fv))
    return [
        _w("w_be", "tg", "execution", ["backend"], 40),
        _w("w_fe", "tg", "execution", ["frontend"], 30),
        _r("work_dependency", "start_to_start", "w_be", "w_fe"),
        bi._cmt_op(bp, "w_be", 40),
        bi._cmt_op(fp, "w_fe", 30),
    ]


def _formal_cmts(db: Session, oid: UUID) -> dict[str, sc.CommitmentEdge]:
    db.expire_all()
    graph = graph_store.load_world_graph(db, oid, include_pending_holds=False)
    return {c.commitment_id: c for c in graph.all_commitments()}


def _commit_card(
    db: Session, cl: TestClient, oid: UUID, own_uid: UUID, cid: Any, apps: list[UUID]
) -> dict[str, Any]:
    h = _hdr(own_uid)
    assert cl.post(_u(oid, f"/draft-cards/{cid}/preview"), headers=h).status_code == 200
    sub = cl.post(_u(oid, f"/draft-cards/{cid}/submit"), headers=h)
    assert sub.status_code == 201, sub.text
    out, formal0 = sub.json(), _formal_cmts(db, oid)
    steps = [
        (p_row["id"], uid)
        for p_row in (out["patches"] if "patches" in out else [out])
        for uid in apps
    ]
    for idx, (pid, uid) in enumerate(steps):
        dec = cl.post(
            _u(oid, f"/patches/{pid}/decide"),
            headers=_hdr(uid),
            json={"decision": "approved"},
        )
        assert dec.status_code == 200, dec.text
        if idx < len(steps) - 1:
            assert dec.json()["status"] == "pending"
            assert _formal_cmts(db, oid) == formal0
        else:
            assert dec.json()["status"] == "committed"
    db.expire_all()
    assert sc.validate(graph_store.load_world_graph(db, oid)).is_feasible
    return out


def _drive(
    db: Session, cl: TestClient, mp: pytest.MonkeyPatch, pool: dict[str, Any]
) -> tuple[sc.WorldGraph, dict[str, Any], list[dict[str, Any]]]:
    oid, own_uid = pool["oid"], pool["own"]
    owner = get_org_principal(oid, db.get_one(User, own_uid), db)
    sess = bstore.create_session(db, owner, "web")
    ng, log = (
        {"title": "全栈目标", "target_start": _W2S, "target_end": _W2E, "priority": 70},
        [],
    )
    cfg = pi_client.PiModelConfig(
        provider="openai-compatible",
        api="openai-completions",
        id="d",
        baseUrl="http://127.0.0.1/v1",
    )
    mp.setattr(
        bcore,
        "read_setting",
        lambda _d, _o: type("S", (), {"enabled": True, "model": "d"})(),
    )
    mp.setattr(bcore, "model_config", lambda _s: cfg)

    def fake_turn(*_a: Any, **kw: Any) -> pi_client.TurnResult:
        on_tool = kw["on_tool_call"]

        def cc(fn: str, arg: dict[str, Any]) -> Any:
            return on_tool("coordination", {"function": fn, "arguments": arg})

        def ip(ck: str) -> dict[str, Any]:
            r = cc(
                "inspect_people",
                {
                    "required_capabilities": [
                        {"key": ck, "minimum_level": "routine", "required": True}
                    ],
                    "window_start": _W2S,
                    "window_end": _W2E,
                },
            )
            return {p["employee_id"]: p for p in r["visible_people"]}

        bv, fv = ip("backend"), ip("frontend")
        ops = _plan_ops(bv, fv)
        pv = cc("propose_graph_patch", {"new_goal": ng, "ops": ops})
        log.append(pv)
        if not pv["is_feasible"] and (bn := pv.get("bottlenecks")):
            ops = _plan_ops(bv, fv, bn)
            pv = cc("propose_graph_patch", {"new_goal": ng, "ops": ops})
            log.append(pv)
        assert pv["is_feasible"] and pv["verdict"] == "feasible", pv
        assert "card_id" in cc(
            "submit_patch_for_confirmation",
            {"new_goal": ng, "ops": ops, "note": "规划"},
        )
        return pi_client.TurnResult(
            text="ok",
            stop_reason="stop",
            model_calls=4,
            tool_calls=5,
            session_state={"version": 1, "messages": []},
        )

    mp.setattr(bcore.pi_client, "run_turn", fake_turn)
    resp = bcore.turn(db, owner, sess.id, "规划")
    cid = next(m for m in resp.messages if isinstance(m, bs.CapacityCard)).card_id
    po = _commit_card(
        db,
        cl,
        oid,
        own_uid,
        cid,
        [u_ for k, (u_, _) in pool["ppl"].items() if k != "own"],
    )
    po = cl.get(_u(oid, f"/patches/{po['id']}"), headers=_hdr(own_uid)).json()
    return graph_store.load_world_graph(db, oid), po, log


def test_person_swap_falsification_changes_topology(
    db: Session,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    eval_env: dict[str, dict[str, Any]],
) -> None:
    """D4-1: Swapping candidate pools on the same Goal yields distinct feasible topologies."""
    g_a, p_a, la = _drive(db, client, monkeypatch, eval_env["a"])
    g_b, p_b, lb = _drive(db, client, monkeypatch, eval_env["b"])
    assert (
        len(la) == 1
        and len(lb) == 2
        and not lb[0]["is_feasible"]
        and lb[1]["is_feasible"]
    )
    assert p_a["status"] == "committed" and p_b["status"] == "committed"
    assert (len(g_a.works), len(g_b.works)) == (1, 3) and (
        len(g_a.relations),
        len(g_b.relations),
    ) == (0, 2)
    assert {w.work_kind for w in g_a.works} == {"execution"}
    assert {w.work_kind for w in g_b.works} == {"execution", "review_mentoring"}
    assert {r.kind for r in g_b.relations} == {"mentor_review", "start_to_start"}
    assert [f.code for f in sc.validate(g_b).soft_risks] == [
        "unverified_capability_with_mentor"
    ]


def test_overload_mentor_and_low_priority_displacement(
    db: Session, client: TestClient, eval_env: dict[str, dict[str, Any]]
) -> None:
    """Verify bottleneck mentor-mentee restructuring & cross-goal patch_group displacement."""
    r = eval_env["r"]
    oid, own_uid, (exp_uid, exp_eid) = r["oid"], r["own"], r["ppl"]["exp"]
    jr_eid, ghi, glo, clo = (
        r["ppl"]["jr"][1],
        str(r["ghi"]),
        str(r["glo"]),
        str(r["clo"]),
    )
    prp = lambda arg: cast(dict[str, Any], _ct(db, owner, "propose_graph_patch", arg))  # noqa: E731
    owner = get_org_principal(oid, db.get_one(User, own_uid), db)

    naive = [
        _w("w_hi", ghi, "execution", ["backend"], 40),
        bi._cmt_op(str(exp_eid), "w_hi", 40),
    ]
    npv = prp({"goal_id": ghi, "ops": naive})
    assert not npv["is_feasible"]
    bn = npv["bottlenecks"]
    ov0 = bn["overloaded_people"][0]
    assert (ov0["person_id"], ov0["regular_excess_percent"]) == (str(exp_eid), 20)
    assert [m["person_id"] for m in bn["mentee_candidates"]] == [str(jr_eid)]
    assert [
        (d["commitment_id"], d["goal_id"]) for d in bn["displaceable_commitments"]
    ] == [(clo, glo)]

    with db.begin_nested() as sp:
        rel_m = _r(
            "person_collaboration", "mentor_review", str(exp_eid), str(jr_eid), "w_j"
        )
        m_ops = [
            _w("w_m", ghi, "review_mentoring", ["backend"], 15),
            _w("w_j", ghi, "execution", ["backend"], 30, "w_m"),
            rel_m,
            bi._cmt_op(str(exp_eid), "w_m", 15),
            bi._cmt_op(str(jr_eid), "w_j", 30),
        ]
        mpv = prp({"goal_id": ghi, "ops": m_ops})
        assert (
            mpv["is_feasible"]
            and mpv["verdict"] == "feasible"
            and not mpv["hard_findings"]
        )
        assert [sr["code"] for sr in mpv["soft_risks"]] == [
            "unverified_capability_with_mentor"
        ]
        sp.rollback()

    rm = {"op": "remove_commitment", "commitment_id": clo}
    grp = [
        {"goal_id": glo, "ops": [rm], "note": "释放"},
        {"goal_id": ghi, "ops": naive, "note": "保障"},
    ]
    gpv = prp({"members": grp})
    assert gpv["is_feasible"] and gpv["verdict"] == "feasible"
    cards: list[bs.Message] = []
    sub = _ct(
        db,
        owner,
        "submit_patch_for_confirmation",
        {"members": grp, "note": "置换"},
        cards=cards,
    )
    assert isinstance(sub, dict)
    bcore._save(db, bstore.create_session(db, owner, "web"), cards, None, owner)
    db.commit()

    gd = _commit_card(db, client, oid, own_uid, sub["card_id"], [exp_uid])
    assert gd["patch_group_id"] is not None and len(gd["patches"]) == 2
    ga = client.get(
        _u(oid, f"/patch-groups/{gd['patch_group_id']}"), headers=_hdr(own_uid)
    ).json()
    c_old = db.get(cm.CollabCommitment, r["clo"])
    assert all(p["status"] == "committed" for p in ga["patches"])
    assert (
        c_old is not None
        and c_old.status == cm.CommitmentStatus.CANCELLED
        and c_old.closed_at is not None
    )
    fg = graph_store.load_world_graph(db, oid, include_pending_holds=False)
    formal = {c.commitment_id: c for c in fg.all_commitments()}
    assert str(r["clo"]) not in formal
    hi_w = {w.work_id for w in fg.works if w.goal_id == ghi}
    assert [
        (c.person_id, c.allocation_percent)
        for c in formal.values()
        if c.work_id in hi_w
    ] == [(str(exp_eid), 40)]
