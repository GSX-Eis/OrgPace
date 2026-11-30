"""Spec-First tests (C1-C5) for 6 collab graph primitives and Web/Feishu/Slack cards."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Generator
from dataclasses import replace
from datetime import UTC, date, datetime
from typing import Any, cast
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import HTTPException
from pydantic import JsonValue
from sqlmodel import Session, col, delete, select

from app.authz.deps import get_org_principal
from app.authz.principal import Principal
from app.core.config import settings
from app.core.db import engine
from app.domains.bot import core, prompts, store, tools
from app.domains.bot import schemas as s
from app.domains.capability import models as capm
from app.domains.capacity import models as cap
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
NOW, JARGON, u = (
    datetime(2026, 12, 7, 9, 0, tzinfo=UTC),
    ("WorldGraph", "GraphPatch", "RelationEdge", "CommitmentEdge"),
    uuid4,
)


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
    with Session(engine) as db:
        ex_uids = set(db.exec(select(User.id)).all())
        db.add_all(
            [
                om.Organization(
                    id=e.oid, slug=f"cbi-{e.oid.hex[:6]}", name="CollabBotIM"
                ),
                om.Organization(
                    id=e.foid, slug=f"cbif-{e.foid.hex[:6]}", name="ForeignCBI"
                ),
            ]
        )
        db.flush()
        _mk(db, e.oid, om.Department, id=e.da, name="DeptA")
        _mk(db, e.oid, om.Department, id=e.db_, name="DeptB")
        df = _mk(db, e.foid, om.Department, name="ForeignDept")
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
            db.add(User(id=uid, username=ml, email=ml, hashed_password="x"))
            db.flush()
            _mk(db, oid, om.Employee, id=eid, department_id=did, display_name=nm)
            mem = _mk(db, oid, om.OrgMembership, user_id=uid, employee_id=eid)
            if rg:
                _mk(
                    db,
                    oid,
                    om.RoleGrant,
                    membership_id=mem.id,
                    role=rg[0],
                    department_id=rg[1],
                )
            e.users[k] = (uid, eid, nm)
        u0, uf = e.users["admin"][0], e.users["foreign"][0]
        _mk(db, e.oid, cap.CapacitySetting, enabled=True, updated_by_user_id=u0)
        _mk(db, e.foid, cap.CapacitySetting, enabled=True, updated_by_user_id=uf)
        sv = _mk(
            db,
            e.oid,
            capm.CapabilitySchemaVersion,
            version=1,
            status=capm.SchemaStatus.ACTIVE,
        )
        lv = [{"key": k, "label": k, "description": k} for k in ("junior", "routine")]
        cd = _mk(
            db,
            e.oid,
            capm.CapabilityDefinition,
            schema_version_id=sv.id,
            key="backend",
            name="后端研发",
            level_rubric={"levels": lv},
        )
        _mk(
            db,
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
            db,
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
            db,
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
            db,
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
                    db,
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
                db,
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
                    db,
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
            db,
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
            db,
            e.oid,
            cm.CollabPatchApproval,
            patch_id=e.p_rej,
            approver_user_id=e.users["emp_b1"][0],
            subject_employee_id=e.users["emp_b1"][1],
            approval_role=cm.ApprovalRole.SELF_CONSENT,
            decision=cm.ApprovalDecision.REJECTED,
            reason="个人家庭原因",
        )
        db.commit()
    try:
        yield e
    finally:
        session.rollback()
        with Session(engine) as db:
            delete_test_organization(db, e.oid, e.foid)
            cleanup_new_users(db, ex_uids)
            db.commit()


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
    assert {
        "inspect_people",
        "inspect_graph",
        "analyze_output",
        "propose_graph_patch",
        "solve_schedule",
        "submit_patch_for_confirmation",
    } <= fn_enum
    assert all(
        w in prompts.system_prompt(db, mx, channel)
        for w in ("协作邀请", "老带新结对建议", "延期影响提示", "负荷调整")
    )
    _set_mode(db, env.oid, enabled=False)
    try:
        assert "coordination" not in {
            t.name for t in tools.definitions(mx, db=db, channel=channel)
        }
        assert "collab" not in prompts.system_prompt(db, mx, channel)
    finally:
        _set_mode(db, env.oid, enabled=True)


def test_c2_c3_read_only_tools_and_im_plain_cards(
    db: Session, env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "FRONTEND_HOST", "https://orgpace.invalid")
    _set_mode(db, env.oid, enabled=True, vis="open")
    owner, snap = _prin(db, env, "owner"), _freeze(db, env.oid)
    cards: list[s.Message] = []
    sess = store.create_session(db, owner, "web")

    def run(fn: str, **a: Any) -> dict[str, Any]:
        res = tools.call(
            db, owner, sess, cards, "coordination", {"function": fn, "arguments": a}
        )
        assert isinstance(res, dict)
        return res

    solved = run("solve_schedule", goal_id=str(env.gid))
    assert (
        solved["status"] == "solved"
        and len(solved["filled_work_ids"]) == 2
        and solved["suggested_ops"]
        and _freeze(db, env.oid) == snap
    )
    ops = [
        *solved["suggested_ops"],
        {
            "op": "add_relation",
            "relation": {
                "relation_id": str(u()),
                "relation_type": "person_collaboration",
                "kind": "mentor_review",
                "source_id": str(env.users["emp_b1"][1]),
                "target_id": str(env.users["emp_b2"][1]),
                "work_id": str(env.w2),
            },
        },
    ]
    prop = run("propose_graph_patch", goal_id=str(env.gid), ops=ops)
    assert (
        prop["is_feasible"] is True
        and prop["plain_summary"]
        and _freeze(db, env.oid) == snap
    )
    sub = run("submit_patch_for_confirmation", goal_id=str(env.gid), ops=ops)
    assert (
        sub["status"] == "pending"
        and sub["detail_link"]["href"] == f"/collab?goal={env.gid}"
        and _freeze(db, env.oid) == snap
    )
    card = cards[-1]
    assert (
        isinstance(card, s.CapacityCard)
        and card.kind == "collab_patch"
        and card.actions == []
    )
    txt, offered = rendering.render(card)
    links = rendering.plan_links(card)
    assert offered == [] and links == [
        ("前往网页协作工作台确认", f"https://orgpace.invalid/collab?goal={env.gid}")
    ]
    assert all(
        t not in txt and t not in links[0][0] and t not in card.model_dump_json()
        for t in JARGON
    )

    async def send_both() -> tuple[dict[str, Any], dict[str, Any]]:
        caps: dict[str, list[dict[str, Any]]] = {"feishu": [], "slack": []}

        def tr_fn(pf: str) -> httpx.MockTransport:
            def _h(req: httpx.Request) -> httpx.Response:
                if pf == "feishu" and "/auth/" in req.url.path:
                    return httpx.Response(
                        200,
                        json={"code": 0, "tenant_access_token": "t", "expire": 7200},
                    )
                caps[pf].append(json.loads(req.content))
                return httpx.Response(
                    200,
                    json={"code": 0, "data": {"message_id": "fm"}}
                    if pf == "feishu"
                    else {"ok": True, "ts": "1.1"},
                )

            return httpx.MockTransport(_h)

        fa, sa = (
            Feishu(env.oid, {"app_id": "a", "app_secret": "s"}),
            Slack(env.oid, {"app_token": "xapp-1", "bot_token": "xoxb-1"}),
        )
        await fa.client.aclose()
        await sa.client.aclose()
        fa.client = httpx.AsyncClient(
            base_url="https://open.feishu.cn/open-apis/", transport=tr_fn("feishu")
        )
        sa.client = httpx.AsyncClient(
            base_url="https://slack.com/api/", transport=tr_fn("slack")
        )
        try:
            for pf, cid, ad in (
                (cast(Any, "feishu"), "fc", fa),
                (cast(Any, "slack"), "sc", sa),
            ):
                ev = Event(env.oid, pf, f"e-{pf}", external_chat_id=cid)
                rp = actions.Reply(
                    store.create_session(db, owner, pf).id,
                    s.TurnResponse(messages=[card]),
                )
                await actions.deliver(db, owner, ev, f"{pf}-id", rp, ad)
        finally:
            await fa.close()
            await sa.close()
        return caps["feishu"][0], caps["slack"][0]

    fb, sb = asyncio.run(send_both())
    assert (
        len(json.loads(fb["content"])["elements"]) == 2
        and json.loads(fb["content"])["elements"][1]["actions"][0]["url"] == links[0][1]
    )
    assert (
        sb["blocks"][1]["elements"][0]["action_id"] == "im_link_0"
        and sb["blocks"][1]["elements"][0]["url"] == links[0][1]
    )
    assert not db.exec(select(ImAction).where(ImAction.org_id == env.oid)).all()


@pytest.mark.parametrize("platform", ["feishu", "slack"])
def test_c4_forged_im_callbacks_and_scope_shrink_blocked(
    db: Session, env: _Env, platform: str
) -> None:
    _set_mode(db, env.oid, enabled=True, vis="open")
    owner = _prin(db, env, "owner")
    assert owner.employee_id is not None
    pf: Any = platform
    sess = store.create_session(db, owner, pf, "chat-1", "bot-1")
    card = s.CapacityCard(
        kind="collab_patch",
        title="协作方案确认",
        content="请网页确认",
        arguments={"goal_id": str(env.gid)},
        actions=[],
        detail_link=s.CardLink(
            label="前往网页协作工作台确认", href=f"/collab?goal={env.gid}"
        ),
    )
    core._save(db, sess, [card], principal=owner, scope=store.session_scope(db, owner))
    db.commit()

    def mk_act(px: str, mid: str, act: dict[str, JsonValue]) -> ImAction:
        return ImAction(
            token=f"{px}-{u().hex[:12]}",
            org_id=env.oid,
            platform=pf,
            bot_identity="bot-1",
            employee_id=owner.employee_id or env.users["owner"][1],
            session_id=sess.id,
            external_chat_id="chat-1",
            message_id=mid,
            action=act,
            expires_at=datetime(2099, 1, 1, tzinfo=UTC),
        )

    forged, forged_cap, leave_row = (
        mk_act(
            "f", "m1", {"action": "confirm_collab_patch", "card_id": str(card.card_id)}
        ),
        mk_act("c", "m1", {"action": "confirm_capacity", "card_id": str(card.card_id)}),
        mk_act("l", "m2", {"action": "confirm_capacity", "card_id": str(u())}),
    )
    db.add_all([forged, forged_cap, leave_row])
    db.commit()
    snap = _freeze(db, env.oid)

    def cb_ev(tok: str, mid: str) -> Event:
        return Event(
            env.oid,
            pf,
            f"ev-{u().hex[:6]}",
            "u1",
            "chat-1",
            True,
            callback_id="cb",
            token=tok,
            message_id=mid,
        )

    for row in (forged, forged_cap):
        res = actions.callback(db, owner, cb_ev(row.token, "m1"), "bot-1")
        db.refresh(row)
        assert isinstance(res, str) and "网页" in res and row.consumed_at is None
    with pytest.raises(HTTPException) as exc:
        core.act(
            db,
            owner,
            sess.id,
            s.CapacityAction(action="confirm_capacity", card_id=card.card_id),
        )
    assert exc.value.status_code == 403 and _freeze(db, env.oid) == snap
    replay = actions.callback(
        db,
        replace(owner, managed_department_ids=frozenset()),
        cb_ev(leave_row.token, "m2"),
        "bot-1",
    )
    db.refresh(leave_row)
    assert (
        isinstance(replay, str) and "权限" in replay and leave_row.consumed_at is None
    )
    db.exec(delete(ImAction).where(col(ImAction.org_id) == env.oid))
    db.commit()


def test_c5_department_scoped_privacy_redaction_and_rejection_isolation(
    db: Session, env: _Env
) -> None:
    _set_mode(db, env.oid, enabled=True, vis="department_scoped")
    emp_a, emp_b1 = _prin(db, env, "emp_a"), _prin(db, env, "emp_b1")
    sa, sb1 = (
        store.create_session(db, emp_a, "web"),
        store.create_session(db, emp_b1, "web"),
    )

    def run(p: Principal, se: Any, fn: str, **a: Any) -> dict[str, Any]:
        res = tools.call(
            db, p, se, [], "coordination", {"function": fn, "arguments": a}
        )
        assert isinstance(res, dict)
        return res

    def no_hid(payload: JsonValue) -> None:
        raw = json.dumps(payload, ensure_ascii=False)
        assert all(
            str(env.users[k][1]) not in raw and env.users[k][2] not in raw
            for k in ("emp_b1", "emp_b2")
        )

    reqs = [{"key": "backend", "minimum_level": "routine", "required": True}]
    ip = run(
        emp_a,
        sa,
        "inspect_people",
        window_start=W2.isoformat(),
        window_end=W2_E.isoformat(),
        required_capabilities=reqs,
        min_evidence_count=1,
    )
    assert (
        isinstance(ip, dict)
        and ip["withheld"] is False
        and ip["matched_count"] is None
        and ip["visible_people"] == []
    )
    no_hid(ip)
    ip_wh = run(
        emp_a,
        sa,
        "inspect_people",
        window_start=W2.isoformat(),
        window_end=W2_E.isoformat(),
        required_capabilities=reqs,
        min_evidence_count=2,
    )
    assert (
        isinstance(ip_wh, dict)
        and ip_wh["withheld"] is True
        and ip_wh["conclusion"] is None
        and ip_wh["matched_count"] is None
    )
    no_hid(ip_wh)
    for vk, sv, raw_ok in (
        ("emp_a", sa, False),
        ("owner", sa, False),
        ("emp_b1", sb1, True),
    ):
        raw = json.dumps(
            ig := run(_prin(db, env, vk), sv, "inspect_graph", patch_id=str(env.p_rej)),
            ensure_ascii=False,
        )
        assert (
            ("个人家庭原因" in raw and '"rejected"' in raw)
            if raw_ok
            else (
                "个人家庭原因" not in raw
                and '"rejected"' not in raw
                and "未达成" in raw
            )
        )
        if vk == "emp_a":
            no_hid(ig)
    dep = run(
        emp_a,
        sa,
        "analyze_output",
        view="dependency",
        goal_ids=[str(env.gid)],
        delay_work_id=str(env.w1),
        delay_days=7,
    )
    assert isinstance(dep, dict) and dep["diff_impact"] is not None
    no_hid(dep)
    solved = run(emp_a, sa, "solve_schedule", goal_id=str(env.gid))
    assert isinstance(solved, dict) and solved["suggested_ops"] == []
    no_hid(solved)
    inc = run(
        _prin(db, env, "owner"),
        sa,
        "solve_schedule",
        goal_id=str(env.gid),
        timeout_seconds=0.15,
    )
    assert (
        inc["status"] in ("withheld", "incomplete")
        and inc.get("suggested_ops", []) == []
    )
    fg = _prin(db, env, "foreign")
    assert "error" in run(
        fg, store.create_session(db, fg, "web"), "inspect_graph", goal_id=str(env.gid)
    )
    _set_mode(db, env.oid, enabled=False)
    try:
        assert run(emp_a, sa, "inspect_graph") == {"error": "不允许调用此工具"}
    finally:
        _set_mode(db, env.oid, enabled=True)
