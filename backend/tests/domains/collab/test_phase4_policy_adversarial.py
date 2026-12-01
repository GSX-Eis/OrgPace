"""Phase 4 4-quadrant policy adversarial probes (visibility x approval modes)."""

from __future__ import annotations

from collections.abc import Callable, Generator, Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlmodel import Session, col, func, select

from app.authz.principal import Principal
from app.core.config import settings
from app.core.db import engine
from app.core.security import create_access_token
from app.domains.audit.models import AuditEvent
from app.domains.bot import collab_tools
from app.domains.bot.models import BotSession
from app.domains.capability import models as capm
from app.domains.capacity import models as cap
from app.domains.collab import models as cm
from app.domains.collab import rt_feedback
from app.domains.evidence import models as em
from app.domains.im import models as im_m
from app.domains.im import notifications
from app.domains.inbox.models import InboxItem
from app.domains.org import models as om
from app.domains.profile.models import ProfileClaim, ProfileVersion
from app.models import User
from tests.domains import test_collab_bot_im as bi
from tests.domains.test_collab_bot_im import env as env  # noqa: F401

W1, W2, W2_E, SECRET, u = bi.W1, bi.W2, bi.W2_E, "拒绝敏感词_TOKEN", uuid4
_W2S, _W2E = W2.isoformat(), W2_E.isoformat()
MODES = [
    (v, a)
    for v in ("open", "department_scoped")
    for a in ("direct_consent", "manager_routed")
]
_RQ = [{"key": "backend", "minimum_level": "routine", "required": True}]
_ct = collab_tools.call_collab_function


def _walk(obj: Any) -> Iterator[str]:
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield str(k)
            yield from _walk(v)
    elif isinstance(obj, list | tuple):
        for it in obj:
            yield from _walk(it)
    elif obj is not None:
        yield str(obj)


def _no_leak(pl: Any, *secs: str) -> None:
    ts = list(_walk(pl))
    for s in secs:
        assert all(s not in t for t in ts), f"Leaked {s!r} in {pl!r}"


@pytest.fixture(scope="module")
def adv(db: Session, env: bi._Env) -> Generator[dict[str, Any]]:  # noqa: F811
    e, oid, u_ = env, env.oid, dict(env.users)
    dbs, dc, glo, wlo, clo, fg = (u() for _ in range(6))
    with Session(engine) as sdb:
        ex_u = set(sdb.exec(select(User.id)).all())
        ins = lambda cls, cols, *r: bi._ins(sdb, oid, cls, cols, *r)  # noqa: E731
        ins(
            om.Department,
            "id name parent_department_id",
            (dbs, "BSub", e.db_),
            (dc, "C", None),
        )
        M = om.Role.DEPT_MANAGER
        for k, dp, nm, rg in (
            ("mgr_a2", e.da, "非管", (M, e.da)),
            ("mgr_b", e.db_, "管乙", (M, e.db_)),
            ("emp_c", dc, "丙", None),
        ):
            uid, eid, ml = u(), u(), f"adv-{u().hex[:8]}@t.local"
            sdb.add(User(id=uid, username=ml, email=ml, hashed_password="x"))
            sdb.flush()
            ins(om.Employee, "id department_id display_name", (eid, dp, nm))
            mem = ins(om.OrgMembership, "user_id employee_id", (uid, eid))
            if rg:
                ins(om.RoleGrant, "membership_id role department_id", (mem.id, *rg))
            u_[k] = (uid, eid, nm)
        for k, cd, dp in (
            ("emp_b1", "SEC-CODE-B1", e.db_),
            ("emp_b2", "SEC-CODE-B2", dbs),
        ):
            emp = sdb.get_one(om.Employee, u_[k][1])
            emp.employee_code, emp.department_id = cd, dp
            sdb.add(emp)
        b1, b2 = u_["emp_b1"][1], u_["emp_b2"][1]
        be = sdb.exec(
            select(capm.CapabilityDefinition).where(
                capm.CapabilityDefinition.org_id == oid,
                capm.CapabilityDefinition.key == "backend",
            )
        ).one()
        pv2 = sdb.exec(
            select(ProfileVersion).where(
                ProfileVersion.org_id == oid, ProfileVersion.subject_employee_id == b2
            )
        ).one()
        pv2.snapshot = {
            "claims": [
                {
                    "id": str(u()),
                    "capability_definition_id": str(be.id),
                    "level": "needs_support",
                    "assessment_status": "tentative",
                    "evidence": [{"id": str(u())}],
                }
            ]
        }
        sdb.add(pv2)
        sdb.get_one(cm.CollabGoal, e.gid).priority = 80
        ins(
            cm.CollabGoal,
            "id title priority target_start target_end status owner_user_id",
            (glo, "低优", 20, W1, W2_E, cm.GoalStatus.ACTIVE, u_["owner"][0]),
        )
        bi._ins(
            sdb,
            e.foid,
            cm.CollabGoal,
            "id title priority target_start target_end status owner_user_id",
            (fg, "外", 50, W1, W2_E, cm.GoalStatus.ACTIVE, u_["foreign"][0]),
        )
        ins(
            cm.CollabWork,
            "id goal_id title window_start window_end required_capabilities allocation_percent",
            (wlo, glo, "维护", W2, W2_E, _RQ, 30),
        )
        ins(
            cm.CollabCommitment,
            "id goal_id work_id employee_id allocation_percent start_date end_date",
            (clo, glo, wlo, b1, 30, W2, W2_E),
        )
        for cw in sdb.exec(
            select(cap.CapacityWeek).where(
                cap.CapacityWeek.org_id == oid,
                col(cap.CapacityWeek.employee_id).in_((b1, b2)),
                cap.CapacityWeek.week_start == W2,
            )
        ).all():
            cw.other_percent = 20 if cw.employee_id == b1 else 10
            sdb.add(cw)
        sdb.commit()
    try:
        yield {"e": e, "u": u_, "glo": glo, "clo": clo, "fg": fg}
    finally:
        db.rollback()
        with Session(engine) as cdb:
            bi.cleanup_new_users(cdb, ex_u)
            cdb.commit()


def _modes(db: Session, oid: UUID, vis: str, app_m: str) -> None:
    row = db.exec(
        select(cap.CapacitySetting).where(cap.CapacitySetting.org_id == oid)
    ).one()
    row.enabled, row.visibility_mode, row.approval_mode = (
        True,
        cap.VisibilityMode(vis),
        cap.ApprovalMode(app_m),
    )
    db.add(row)
    db.commit()


def _p(db: Session, a: dict[str, Any], k: str) -> Principal:
    oid = a["e"].foid if k == "foreign" else a["e"].oid
    return bi.get_org_principal(oid, db.get_one(User, a["u"][k][0]), db)


def _mk_go(cl: TestClient, a: dict[str, Any]) -> Callable[..., Any]:
    def go(w: str, m: str, p: str, b: Any = None, org: UUID | None = None) -> Any:
        tok = create_access_token(a["u"][w][0], expires_delta=timedelta(minutes=30))
        h = {"Authorization": f"Bearer {tok}"}
        return getattr(cl, m)(
            f"{settings.API_V1_STR}/orgs/{org or a['e'].oid}{p}",
            headers=h,
            **({"json": b} if b is not None else {}),
        )

    return go


def _ng(ttl: str, wid: str, *pairs: tuple[UUID, int]) -> dict[str, Any]:
    ng = {"title": ttl, "target_start": _W2S, "target_end": _W2E, "priority": 80}
    work_op = {
        "op": "add_work",
        "work": {
            "work_id": wid,
            "goal_id": "tg",
            "title": "研发",
            "deliverable": "交付",
            "window_start": _W2S,
            "window_end": _W2E,
            "required_capabilities": _RQ,
        },
    }
    return {
        "new_goal": ng,
        "ops": [work_op, *(bi._cmt_op(str(eid), wid, pct) for eid, pct in pairs)],
    }


def _grp(
    a: dict[str, Any], ttl: str, wid: str, *pairs: tuple[UUID, int]
) -> dict[str, Any]:
    return {
        "members": [
            {
                "goal_id": str(a["glo"]),
                "ops": [{"op": "remove_commitment", "commitment_id": str(a["clo"])}],
            },
            _ng(ttl, wid, *pairs),
        ]
    }


def _cnt(db: Session) -> tuple[int, ...]:
    return tuple(
        db.exec(select(func.count()).select_from(m)).one()
        for m in (em.Evidence, ProfileClaim, ProfileVersion)
    )


@pytest.fixture
def ca(db: Session, adv: dict[str, Any]) -> Generator[dict[str, Any]]:
    yield adv
    db.rollback()
    for tbl in (
        cm.CollabPatchApproval,
        cm.CollabPatch,
        InboxItem,
        BotSession,
        AuditEvent,
        im_m.ImBinding,
        im_m.ImSetting,
    ):
        db.execute(delete(tbl).where(col(tbl.org_id) == adv["e"].oid))
    db.commit()


@pytest.mark.parametrize(("vis", "app_m"), MODES)
def test_p4_adv_cross_dept_redaction(
    db: Session, client: TestClient, ca: dict[str, Any], vis: str, app_m: str
) -> None:
    """E8/E52: Cross-department redaction across new_goal, bottlenecks, patch_group & RT Feedback."""
    a, oid, b1, b2 = ca, ca["e"].oid, ca["u"]["emp_b1"][1], ca["u"]["emp_b2"][1]
    _modes(db, oid, vis, app_m)
    go, init_p = _mk_go(client, a), _p(db, a, "owner")
    secs = (
        a["u"]["emp_b1"][2],
        a["u"]["emp_b2"][2],
        str(b1),
        str(b2),
        "SEC-CODE-B1",
        "SEC-CODE-B2",
    )
    ng_pl = _ng("跨部", "w_ng", (b1, 30), (b2, 20))
    j_ng = go("owner", "post", "/collab/patches/preview", ng_pl).json()
    bn_res = _ct(db, init_p, "propose_graph_patch", ng_pl)
    assert isinstance(bn_res, dict) and "bottlenecks" in bn_res
    bn = bn_res["bottlenecks"]
    j_grp = go(
        "owner",
        "post",
        "/collab/patch-groups/preview",
        _grp(a, "联", "w_g2", (b1, 30), (b2, 20)),
    ).json()
    rt_pl = {"week_start": _W2S, "capacity_deduction_percent": 60}
    assert (
        rt_feedback.evaluate_rt_feedback_for_org(
            db, oid, trigger_kind="leave", employee_id=b1, payload=rt_pl
        )
        >= 1
    )
    db.commit()
    j_ib = go("owner", "get", "/me/inbox").json()
    q_it = select(InboxItem).where(
        InboxItem.org_id == oid,
        InboxItem.recipient_user_id == a["u"]["owner"][0],
        InboxItem.target_type == rt_feedback.RT_FEEDBACK_TARGET_TYPE,
    )
    it = db.exec(q_it).first()
    assert it is not None
    im_txt = notifications.collab_rt_feedback_notice(db, it, init_p)
    assert im_txt is not None
    if vis == "department_scoped":
        for pl in (j_ng, bn_res, j_grp, j_ib, im_txt):
            _no_leak(pl, *secs)
        assert (
            j_ng["feasibility"]["matched_count"] is None
            and j_ng["feasibility"]["has_redacted_cross_department"]
        )
        assert (
            j_grp["feasibility"]["matched_count"] is None
            and bn["mentee_candidates"] == []
        )
        for k in (
            "has_redacted_cross_department",
            "has_redacted_mentee_candidates",
            "has_redacted_displaceable_commitments",
        ):
            assert bn[k] is True
        assert all(
            x["person_id"] == "redacted" and x["total_load"] is None
            for x in bn["overloaded_people"]
        )
        assert all(
            x["person_id"] == "redacted" and x["allocation_percent"] is None
            for x in bn["displaceable_commitments"]
        )
        wh = go(
            "owner", "post", "/collab/patches/preview", _ng("单", "ws", (b1, 10))
        ).json()
        assert (
            wh["verdict"] == "withheld" and wh["feasibility"]["matched_count"] is None
        )
    else:
        assert (
            not j_ng["feasibility"]["has_redacted_cross_department"]
            and j_ng["feasibility"]["matched_count"] == 2
            and not bn["has_redacted_cross_department"]
        )
        assert go("foreign", "post", "/collab/patches/preview", ng_pl).status_code in {
            403,
            404,
        }


@pytest.mark.parametrize(("vis", "app_m"), MODES)
def test_p4_adv_no_self_approval_and_unauthorized_decide(
    db: Session, client: TestClient, ca: dict[str, Any], vis: str, app_m: str
) -> None:
    """Verify anti-self-approval, non-governing manager, unrelated user, & cross-tenant blocks."""
    a, e, oid, b1, b2 = (
        ca,
        ca["e"],
        ca["e"].oid,
        ca["u"]["emp_b1"][1],
        ca["u"]["emp_b2"][1],
    )
    _modes(db, oid, vis, app_m)
    go = _mk_go(client, a)

    def dec(w: str, pid: str, org: UUID | None = None) -> int:
        return int(
            go(
                w,
                "post",
                f"/collab/patches/{pid}/decide",
                {"decision": "approved"},
                org,
            ).status_code
        )

    rs = go("owner", "post", "/collab/patches", _ng("自批", "ws", (b1, 10)))
    rg = go("owner", "post", "/collab/patch-groups", _grp(a, "联动", "wg", (b2, 15)))
    assert rs.status_code == 201 and rg.status_code == 201
    pg_ids = [p["id"] for p in rg.json()["patches"]]

    re_pl = _ng("自提", "we", (b1, 10))["ops"]
    re_pl[0]["work"]["goal_id"] = str(e.gid)
    re = go("emp_b1", "post", "/collab/patches", {"goal_id": str(e.gid), "ops": re_pl})
    assert re.status_code == 201 and dec("emp_b1", re.json()["id"]) == 403

    for pid in (rs.json()["id"], *pg_ids):
        for bad in ("owner", "mgr_a2", "emp_c", "foreign"):
            assert dec(bad, pid) in {403, 404}
        assert dec("owner", pid, e.foid) in {403, 404}

    fg_op = _ng("跨租", "wx")["ops"]
    fg_op[0]["work"]["goal_id"] = str(a["fg"])
    assert (
        go(
            "owner", "post", "/collab/patches", {"goal_id": str(a["fg"]), "ops": fg_op}
        ).status_code
        == 404
    )
    assert dec("mgr_b", pg_ids[1]) == (200 if app_m == "manager_routed" else 403)


@pytest.mark.parametrize(("vis", "app_m"), MODES)
def test_p4_adv_rejection_safety_and_zero_profile_pollution(
    db: Session, client: TestClient, ca: dict[str, Any], vis: str, app_m: str
) -> None:
    """E27(7)/E39(6): Rejection reason visible only to self; zero Evidence/ProfileClaim/ProfileVersion writes."""
    a, oid, b1, b2 = ca, ca["e"].oid, ca["u"]["emp_b1"][1], ca["u"]["emp_b2"][1]
    _modes(db, oid, vis, app_m)
    go, cnt0 = _mk_go(client, a), _cnt(db)
    rs = go("owner", "post", "/collab/patches", _ng("单拒", "wsr", (b1, 10)))
    rg = go("owner", "post", "/collab/patch-groups", _grp(a, "组拒", "wgr", (b2, 15)))
    assert rs.status_code == 201 and rg.status_code == 201
    ps_id, pgid = rs.json()["id"], rg.json()["patch_group_id"]
    pm1 = next(p["id"] for p in rg.json()["patches"] if p["goal_id"] == str(a["glo"]))
    for pid in (ps_id, pm1):
        assert (
            go(
                "emp_b1",
                "post",
                f"/collab/patches/{pid}/decide",
                {"decision": "rejected", "reason": SECRET},
            ).json()["status"]
            == "failed"
        )

    sp, sg = (
        go("emp_b1", "get", f"/collab/patches/{ps_id}").json(),
        go("emp_b1", "get", f"/collab/patch-groups/{pgid}").json(),
    )
    assert any(
        ap["decision"] == "rejected" and ap["reason"] == SECRET
        for ap in sp["approvals"]
    )
    assert any(ap["reason"] == SECRET for m in sg["patches"] for ap in m["approvals"])

    for vw in ("owner", "mgr_b", "admin", "emp_c"):
        for p in (
            f"/collab/patches/{ps_id}",
            "/collab/patches",
            f"/collab/patch-groups/{pgid}",
            "/me/inbox",
        ):
            _no_leak(go(vw, "get", p).json(), SECRET)
    _no_leak(go("admin", "get", "/audit-events").json(), SECRET)
    for vw in ("owner", "mgr_b"):
        _no_leak(_ct(db, _p(db, a, vw), "inspect_graph", {"patch_id": ps_id}), SECRET)
    assert _cnt(db) == cnt0


@pytest.mark.parametrize(("vis", "app_m"), MODES)
def test_p4_adv_ai_never_commits_and_zero_silent_mutation(
    db: Session, ca: dict[str, Any], vis: str, app_m: str
) -> None:
    """AI tools and RT Feedback evaluation must never silently create or mutate commitments."""
    a, e, oid, b1, b2 = (
        ca,
        ca["e"],
        ca["e"].oid,
        ca["u"]["emp_b1"][1],
        ca["u"]["emp_b2"][1],
    )
    _modes(db, oid, vis, app_m)
    init_p, before = _p(db, a, "owner"), bi._freeze(db, oid)
    single, grp = _ng("AI只读", "wai", (b2, 15)), _grp(a, "AI组", "wai2", (b2, 15))
    m2 = grp["members"][1]
    grp["members"][1] = {
        "goal_id": str(e.gid),
        "ops": [
            m2["ops"][0] | {"work": m2["ops"][0]["work"] | {"goal_id": str(e.gid)}},
            m2["ops"][1],
        ],
    }
    for pl in (single, grp):
        _ct(db, init_p, "propose_graph_patch", pl)
        _ct(db, init_p, "submit_patch_for_confirmation", pl, cards=[])
    rt_feedback.evaluate_rt_feedback_for_org(
        db,
        oid,
        trigger_kind="leave",
        employee_id=b1,
        payload={"week_start": _W2S, "capacity_deduction_percent": 60},
    )
    db.commit()
    assert bi._freeze(db, oid) == before
