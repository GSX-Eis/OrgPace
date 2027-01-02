"""Session privacy follows server-reported reads, including legacy compatibility and lazy state loading."""

import json
from typing import Literal
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.core.secrets import encrypt_secret
from app.domains.bot import core, delivery, store
from app.domains.bot.models import BotMessage
from app.domains.bot.schemas import TextMessage, TurnResponse
from app.domains.capacity.models import CapacitySetting
from app.domains.model.pi_client import TurnResult
from app.domains.org.models import (
    Employee,
    EmploymentStatus,
    OrgMembership,
    Role,
    RoleGrant,
)
from tests.api.routes.test_m8_employee_session_visibility import (
    demo as demo,  # noqa: F401
)
from tests.api.routes.test_m8_session_scope import _headers
from tests.api.routes.test_m8_session_scope import (
    coordination as coordination,  # noqa: F401
)
from tests.domains.test_im_gateway import principal


@pytest.mark.parametrize("channel", ["web", "feishu"])
@pytest.mark.parametrize("change", ["transfer", "offboard"])
@pytest.mark.parametrize("source", ["tracked", "unreported", "legacy"])
@pytest.mark.parametrize("read_target", [False, True])
def test_employee_change_checks_only_reads_with_conservative_fallback(
    coordination: tuple,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    channel: Literal["web", "feishu"],
    change: str,
    source: str,
    read_target: bool,
) -> None:
    people, _, demand = coordination
    p = principal(db, demand.org_id, people["E05"].id)
    row = store.create_session(db, p, channel=channel)
    states: list[object] = []
    original_call = core.tools.call

    def unreported(*args: object, **kwargs: object) -> object:
        kwargs.pop("on_read", None)
        return original_call(*args, **kwargs)

    if source == "unreported":
        monkeypatch.setattr(core.tools, "call", unreported)

    def model(_config: object, **kwargs: object) -> TurnResult:
        states.append(kwargs["session_state"])
        if len(states) == 1:
            result = kwargs["on_tool_call"](
                "get_member_profile", {"employee_id": str(people["E04"].id)}
            )
            assert "error" not in result
        return TurnResult(
            text="已读取甲的画像",
            stop_reason="stop",
            model_calls=1,
            tool_calls=1 if len(states) == 1 else 0,
            session_state={"messages": ["已读取甲的画像"]},
        )

    monkeypatch.setattr(core.pi_client, "run_turn", model)
    pending = core.turn(db, p, row.id, "只看甲")
    if source == "legacy":
        scope = store.session_scope(db, p)
        message = store.messages_for(db, row)[-1]
        payload = message.payload
        payload["scope"] = scope
        stored = db.get_one(BotMessage, message.id)
        stored.ciphertext = encrypt_secret(json.dumps(payload, ensure_ascii=False))
        db.add(stored)
        store.save_scoped_state(
            db, p, row, {"messages": ["已读取甲的画像"]}, scope=scope
        )
        db.commit()
        pending._scope = scope
    else:
        # A no-tool turn must retain the employees in the inherited Pi context.
        pending = core.turn(db, p, row.id, "沿用旧上下文")
    target = people["E04"] if read_target else people["E06"]
    assert target.department_id in p.managed_department_ids
    if change == "transfer":
        target.department_id = people["E10"].department_id
    else:
        target.employment_status = EmploymentStatus.INACTIVE
    db.add(target)
    db.commit()
    hidden = read_target or source != "tracked"
    history = str(store.list_messages(db, p, row.id))
    if hidden:
        assert "已读取甲的画像" not in history
        assert store.HIDDEN_REPLY in history
        assert delivery.protect(db, pending).messages[0].text == delivery.SCOPE_CHANGED
        assert store.state_for_turn(db, p, row) is None
        db.refresh(row)
        assert row.state_ciphertext is None
    else:
        assert "已读取甲的画像" in history
        assert delivery.protect(db, pending).messages == pending.messages
        assert store.state_for_turn(db, p, row) == {"messages": ["已读取甲的画像"]}


@pytest.mark.parametrize("channel", ["web", "feishu"])
def test_admin_stores_only_two_server_reported_employee_ids(
    coordination: tuple,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    channel: Literal["web", "feishu"],
) -> None:
    people, _, demand = coordination
    member = db.exec(
        select(OrgMembership).where(
            OrgMembership.org_id == demand.org_id,
            OrgMembership.employee_id == people["E05"].id,
        )
    ).one()
    db.add(
        RoleGrant(org_id=demand.org_id, membership_id=member.id, role=Role.ORG_ADMIN)
    )
    db.commit()
    p = principal(db, demand.org_id, people["E05"].id)
    assert p.is_org_admin
    row = store.create_session(db, p, channel=channel)
    expected = {str(people[code].id) for code in ("E04", "E06")}

    def model(_config: object, **kwargs: object) -> TurnResult:
        for id in expected:
            assert "error" not in kwargs["on_tool_call"](
                "get_member_profile", {"employee_id": id}
            )
        return TurnResult(
            text="只读两人",
            stop_reason="stop",
            model_calls=1,
            tool_calls=2,
            session_state={"messages": []},
        )

    monkeypatch.setattr(core.pi_client, "run_turn", model)
    core.turn(db, p, row.id, "只读两人")
    payload = store.messages_for(db, row)[-1].payload
    saved = store.load_state(db, row, scoped=True)
    for scope in (payload["scope"], saved["scope"]):
        assert set(scope["read_employee_ids"]) == expected
        assert "visible_employee_ids" not in scope


@pytest.mark.parametrize("channel", ["web", "feishu"])
@pytest.mark.parametrize("change", ["revoke", "move", "disable", "admin_revoke"])
def test_metadata_shrink_still_hides_even_without_employee_reads(
    coordination: tuple,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    channel: Literal["web", "feishu"],
    change: str,
) -> None:
    people, _, demand = coordination
    member = db.exec(
        select(OrgMembership).where(
            OrgMembership.org_id == demand.org_id,
            OrgMembership.employee_id == people["E05"].id,
        )
    ).one()
    if change == "admin_revoke":
        db.add(
            RoleGrant(
                org_id=demand.org_id, membership_id=member.id, role=Role.ORG_ADMIN
            )
        )
        db.commit()
    p = principal(db, demand.org_id, people["E05"].id)
    row = store.create_session(db, p, channel=channel)

    def model(_config: object, **_kwargs: object) -> TurnResult:
        return TurnResult(
            text="受范围保护的回复",
            stop_reason="stop",
            model_calls=1,
            tool_calls=0,
            session_state={"messages": ["合成上下文"]},
        )

    monkeypatch.setattr(core.pi_client, "run_turn", model)
    pending = core.turn(db, p, row.id, "你好")
    assert pending._scope["read_employee_ids"] == []
    if change == "disable":
        setting = db.exec(
            select(CapacitySetting).where(CapacitySetting.org_id == p.org_id)
        ).one()
        setting.enabled = False
        db.add(setting)
    else:
        role = Role.ORG_ADMIN if change == "admin_revoke" else Role.DEPT_MANAGER
        for grant in db.exec(
            select(RoleGrant).where(
                RoleGrant.org_id == p.org_id,
                RoleGrant.membership_id == member.id,
                RoleGrant.role == role,
            )
        ).all():
            db.delete(grant)
        if change == "move":
            db.add(
                RoleGrant(
                    org_id=p.org_id,
                    membership_id=member.id,
                    role=Role.DEPT_MANAGER,
                    department_id=people["E10"].department_id,
                )
            )
    db.commit()
    current = principal(db, p.org_id, p.employee_id)
    assert store.HIDDEN_REPLY in str(store.list_messages(db, current, row.id))
    assert "受范围保护的回复" not in str(store.list_messages(db, current, row.id))
    assert delivery.protect(db, pending).messages[0].text == delivery.SCOPE_CHANGED
    assert store.state_for_turn(db, current, row) is None
    assert row.state_ciphertext is None


@pytest.mark.parametrize("channel", ["web", "feishu"])
@pytest.mark.parametrize("change", ["transfer", "offboard"])
def test_unread_employee_change_during_turn_keeps_final_reply(
    coordination: tuple,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    channel: Literal["web", "feishu"],
    change: str,
) -> None:
    people, _, demand = coordination
    p = principal(db, demand.org_id, people["E05"].id)
    row = store.create_session(db, p, channel=channel)

    def model(_config: object, **kwargs: object) -> TurnResult:
        assert "error" not in kwargs["on_tool_call"](
            "get_member_profile",
            {
                "employee_id": str(people["E04"].id),
            },
        )
        with Session(db.get_bind()) as other:
            target = other.get_one(Employee, people["E06"].id)
            if change == "transfer":
                target.department_id = people["E10"].department_id
            else:
                target.employment_status = EmploymentStatus.INACTIVE
            other.add(target)
            other.commit()
        return TurnResult(
            text="甲的安全回复",
            stop_reason="stop",
            model_calls=1,
            tool_calls=1,
            session_state={"messages": ["安全上下文"]},
        )

    monkeypatch.setattr(core.pi_client, "run_turn", model)
    pending = core.turn(db, p, row.id, "只看甲")
    assert pending.messages[0].text == "甲的安全回复"
    with delivery.guard(db, pending) as protected:
        assert protected.messages == pending.messages
    assert "甲的安全回复" in str(store.list_messages(db, p, row.id))
    assert store.state_for_turn(db, p, row) == {"messages": ["安全上下文"]}


@pytest.mark.parametrize(
    ("kind", "calls", "hidden"),
    [
        ("visible", 0, True),
        ("tracked", 0, True),
        ("legacy", 1, True),
        ("legacy-message", 0, True),
        ("legacy-clean", 1, False),
    ],
)
def test_list_messages_loads_state_only_for_legacy_scope(
    demo: tuple, db: Session, kind: str, calls: int, hidden: bool
) -> None:
    people = demo[1]
    p = principal(db, people["E01"].org_id, people["E01"].id)
    session = store.create_session(db, p)
    scope = store.session_scope(db, p)
    target = people["E02"]
    assert str(target.id) in scope["visible_employee_ids"]
    payload = {"messages": [{"type": "text", "text": "synthetic reply"}]}
    if kind == "visible":
        payload["scope"] = scope
    elif kind == "tracked":
        payload["scope"] = {
            **scope,
            "read_employee_ids": [str(target.id)],
            "read_scope_format": store.READ_SCOPE_FORMAT,
        }
    elif kind == "legacy-message":
        payload["steps"] = [{"name": "find_people"}]
    for _ in range(2):
        store.append_message(db, session, "assistant", payload)
    store.save_state(
        db,
        session,
        {"messages": ["ordinary" if kind == "legacy-clean" else "find_people"]},
    )
    target.employment_status = EmploymentStatus.INACTIVE
    db.add(target)
    db.commit()
    with patch.object(store, "load_state", wraps=store.load_state) as load:
        legacy = store._legacy_sensitive(
            store.messages_for(db, session), store.load_state(db, session)
        )
        assert load.call_count == 1
        current = store.session_scope(db, p)
        assert (
            store.scope_shrank(payload.get("scope"), current, legacy_sensitive=legacy)
            == hidden
        )
        load.reset_mock()
        history = store.list_messages(db, p, session.id)
        assert len(history) == 2
        assert all((store.HIDDEN_REPLY in str(m.payload)) == hidden for m in history)
        assert all(("synthetic reply" in str(m.payload)) != hidden for m in history)
        assert load.call_count == calls


@pytest.mark.parametrize("channel", ["web", "feishu"])
@pytest.mark.parametrize("surface", ["history", "continuation", "delivery"])
@pytest.mark.parametrize("old_scope", ["partial", "full_unchanged", "full_narrowed"])
def test_upgrade_safeguards_saved_coordination_context(
    coordination: tuple,
    db: Session,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    channel: Literal["web", "feishu"],
    surface: str,
    old_scope: str,
) -> None:
    people, _, demand = coordination
    p = principal(db, demand.org_id, people["E05"].id)
    session = store.create_session(db, p, channel)
    private = f"只有{people['E04'].display_name}能参加的合成条件"
    text = TextMessage(text=private)
    scope = store.session_scope(db, p)
    if old_scope == "partial":
        # Legacy S3 scopes omitted visible_employee_ids when read_employee_ids was partial.
        del scope["visible_employee_ids"]
        scope["read_employee_ids"] = [str(people["E05"].id)]
    for steps in ([{"name": "调查并模拟部门协调方案", "ok": True}], []):
        store.append_message(
            db,
            session,
            "assistant",
            {
                "messages": [text.model_dump(mode="json")],
                "steps": steps,
                "scope": scope,
            },
        )
    old_state = {
        "messages": [
            {"role": "toolResult", "toolName": "coordination", "content": private},
            {"role": "assistant", "content": private},
        ]
    }
    store.save_scoped_state(db, p, session, old_state, scope=scope)
    hidden = old_scope != "full_unchanged"
    if hidden:
        people["E04"].department_id = people["E10"].department_id
        db.add(people["E04"])
    db.commit()

    if surface == "history":
        response = client.get(
            f"/api/v1/bot/sessions/{session.id}/messages",
            params={"org_id": str(p.org_id)},
            headers=_headers(db, demand.org_id, people["E05"].id),
        )
        assert response.status_code == 200, response.text
        assert (private in response.text) is not hidden
        if hidden:
            assert response.text.count(store.HIDDEN_REPLY) == 2
    elif surface == "delivery":
        pending = TurnResponse(messages=[text])
        pending._principal, pending._scope = p, scope
        with delivery.guard(db, pending) as protected:
            assert protected.messages == [
                TextMessage(text=delivery.SCOPE_CHANGED) if hidden else text
            ]
    else:
        states: list[object] = []

        def model(_config: object, **kwargs: object) -> TurnResult:
            states.append(kwargs["session_state"])
            if hidden:
                db.refresh(session)
                assert session.state_ciphertext is None
            return TurnResult(
                text="新回复", stop_reason="stop", model_calls=1, tool_calls=0
            )

        monkeypatch.setattr(core.pi_client, "run_turn", model)
        core.turn(db, p, session.id, "继续上一轮")
        assert states == [None if hidden else old_state]


def test_persisted_legacy_project_draft_card_coerces_on_history_load(
    coordination: tuple, db: Session, client: TestClient
) -> None:
    people, _, demand = coordination
    p = principal(db, demand.org_id, people["E05"].id)
    session = store.create_session(db, p, "web")
    scope = store.session_scope(db, p)
    mixed_payload = {
        "messages": [
            {
                "type": "project_draft_card",
                "project": {
                    "title": "旧版跨部门草稿",
                    "requesting_department_id": str(people["E05"].department_id),
                    "description": "legacy",
                    "roles": [],
                },
                "fields": [],
                "actions": [],
            },
            {"type": "text", "text": "正常保留消息"},
        ],
        "steps": [],
        "scope": scope,
    }
    store.append_message(db, session, "assistant", mixed_payload)
    db.commit()

    auth = _headers(db, demand.org_id, people["E05"].id)
    zh = client.get(
        f"/api/v1/bot/sessions/{session.id}/messages",
        params={"org_id": str(p.org_id)},
        headers=auth,
    )
    assert zh.status_code == 200, zh.text
    zh_msgs = zh.json()[0]["payload"]["messages"]
    assert zh_msgs[0]["type"] == "text"
    assert "排期总览" in zh_msgs[0]["text"]
    assert zh_msgs[1] == {"type": "text", "text": "正常保留消息"}

    en = client.get(
        f"/api/v1/bot/sessions/{session.id}/messages",
        params={"org_id": str(p.org_id)},
        headers={**auth, "Accept-Language": "en"},
    )
    assert en.status_code == 200, en.text
    en_msgs = en.json()[0]["payload"]["messages"]
    assert en_msgs[0]["type"] == "text"
    assert "Schedule Overview" in en_msgs[0]["text"]
    assert en_msgs[1] == {"type": "text", "text": "正常保留消息"}


def test_open_to_department_scoped_tightens_bot_session_state_nere4015(
    coordination: tuple,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """NERE-4015 C9: open mode keeps cross-dept bot session; switching back clears state & hides reply."""
    from app.domains.capacity.models import VisibilityMode

    people, _, demand = coordination
    p = principal(db, demand.org_id, people["E05"].id)
    other = people["E10"]
    assert other.department_id not in p.managed_department_ids

    setting = db.exec(
        select(CapacitySetting).where(CapacitySetting.org_id == p.org_id)
    ).one()
    setting.visibility_mode = VisibilityMode.OPEN
    db.add(setting)
    db.commit()

    row = store.create_session(db, p, channel="web")

    def model(_config: object, **kwargs: object) -> TurnResult:
        res = kwargs["on_tool_call"](
            "get_member_profile", {"employee_id": str(other.id)}
        )
        assert "error" not in res
        return TurnResult(
            text="跨部门员工画像摘要",
            stop_reason="stop",
            model_calls=1,
            tool_calls=1,
            session_state={"messages": ["跨部门上下文"]},
        )

    monkeypatch.setattr(core.pi_client, "run_turn", model)
    core.turn(db, p, row.id, "查看跨部门员工画像")

    # Still in open mode: scope did NOT shrink, session state and message remain intact.
    open_scope = store.session_scope(db, p)
    saved = store.load_state(db, row, scoped=True)
    assert saved is not None
    assert store.scope_shrank(saved["scope"], open_scope) is False
    assert store.state_for_turn(db, p, row) == {"messages": ["跨部门上下文"]}
    assert "跨部门员工画像摘要" in str(store.list_messages(db, p, row.id))

    # Admin switches visibility_mode from open -> department_scoped
    setting.visibility_mode = VisibilityMode.DEPARTMENT_SCOPED
    db.add(setting)
    db.commit()

    scoped = store.session_scope(db, p)
    assert store.scope_shrank(saved["scope"], scoped) is True
    assert store.state_for_turn(db, p, row) is None
    db.refresh(row)
    assert row.state_ciphertext is None
    history = str(store.list_messages(db, p, row.id))
    assert "跨部门员工画像摘要" not in history
    assert store.HIDDEN_REPLY in history
