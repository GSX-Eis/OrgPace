import asyncio
import json
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import TypeAdapter, ValidationError
from sqlmodel import Session, select

from app.authz.principal import Principal
from app.core.db import engine
from app.core.security import create_access_token
from app.domains.bot import core, store, tools
from app.domains.bot import schemas as s
from app.domains.bot.models import BotSession
from app.domains.im import actions, notifications, rendering
from app.domains.im.models import ImAction, ImBinding, ImNotification, ImSetting
from app.domains.inbox.models import InboxItem
from app.domains.org.models import (
    Department,
    Employee,
    EmploymentStatus,
    OrgMembership,
    Role,
    RoleGrant,
)
from app.domains.review import direct
from tests.api.routes.test_direct_profile_edits import edit_body
from tests.api.routes.test_reviews import actor
from tests.domains.test_bot_core import enable
from tests.domains.test_im_conversation import button
from tests.domains.test_im_gateway import event


def prepared(db: Session, demo: tuple, channel: str) -> tuple:
    subject = demo[1]["E02"]
    p = actor(db, subject.org_id, "manager.platform@demo.example.com")
    # A grant on the parent must include the subject's child department.
    parent = Department(org_id=p.org_id, name="合成上级部门")
    db.add(parent)
    db.flush()
    department = db.get(Department, subject.department_id)
    department.parent_department_id = parent.id
    db.add(department)
    membership = db.exec(
        select(OrgMembership).where(
            OrgMembership.org_id == p.org_id, OrgMembership.user_id == p.user_id
        )
    ).one()
    grant = db.exec(
        select(RoleGrant).where(
            RoleGrant.org_id == p.org_id,
            RoleGrant.membership_id == membership.id,
            RoleGrant.role == Role.DEPT_MANAGER,
        )
    ).one()
    grant.department_id = parent.id
    db.add(grant)
    db.commit()
    p = actor(db, subject.org_id, "manager.platform@demo.example.com")
    assert subject.department_id in p.managed_department_ids
    session = store.create_session(db, p, channel, "100", "12345")
    args = {"employee_id": str(subject.id), **edit_body(db, subject)}
    cards: list[s.Message] = []
    tools.call(db, p, session, cards, "prepare_profile_edit", args)
    return subject, p, session, cards[0], args


def invoke(
    db: Session, client: TestClient, p: Principal, session: BotSession, action: dict
) -> int:
    if session.channel == "web":
        response = client.post(
            f"/api/v1/bot/sessions/{session.id}/actions",
            params={"org_id": str(p.org_id)},
            headers={
                "Authorization": f"Bearer {create_access_token(p.user_id, expires_delta=timedelta(minutes=5))}"
            },
            json=action,
        )
        return response.status_code
    try:
        core.act(db, p, session.id, TypeAdapter(s.Action).validate_python(action))
        return 200
    except HTTPException as error:
        return error.status_code
    except ValidationError:
        return 422


@pytest.mark.parametrize("channel", ["web", "feishu"])
def test_team_read_confirm_and_notify(
    demo: tuple, db: Session, client: TestClient, channel: str
) -> None:
    subject, p, session, card, args = prepared(db, demo, channel)
    members = tools.call(
        db, p, session, [], "list_team_members", {"q": subject.display_name}
    )
    assert members["data"][0]["employee_id"] == str(subject.id)
    assert set(members["data"][0]) == {"employee_id", "name", "department", "title"}
    assert members == {
        "data": members["data"],
        "total": 1,
        "offset": 0,
        "limit": 100,
        "has_more": False,
        "truncated": False,
        "next_offset": None,
    }
    profile = tools.call(
        db, p, session, [], "get_member_profile", {"employee_id": str(subject.id)}
    )
    assert profile["revision"] == args["base_revision"]
    assert "evidence" not in json.dumps(profile) and "source" not in json.dumps(profile)
    assert set(profile["items"][0]) == {"capability", "claim", "status"}
    assert profile["items"][0]["claim"]["level_name"] == "能独立完成复杂任务"
    assert card.items[0].after.level_name == "能完成常规任务"
    assert "routine" not in rendering.render(card)[0]
    assert "确认后立即发布" in rendering.render(card)[0]
    core._save(db, session, [card])
    db.add(
        ImBinding(
            org_id=p.org_id,
            employee_id=subject.id,
            platform="feishu",
            external_user_id="owner",
            external_chat_id="owner-chat",
            bot_identity="12345",
        )
    )
    db.add(
        ImSetting(
            org_id=p.org_id,
            platform="feishu",
            enabled=True,
            bot_identity="12345",
            credentials="synthetic",
            updated_by_user_id=p.user_id,
        )
    )
    db.commit()
    assert edit_body(db, subject)["base_revision"] == args["base_revision"]
    assert (
        invoke(db, client, p, session, card.actions[1].model_dump(mode="json")) == 200
    )
    assert edit_body(db, subject)["base_revision"] == args["base_revision"]
    if channel == "feishu":
        incoming = replace(event(p.org_id, "改画像"), platform="feishu")
        sent = []

        class FakePlatform:
            async def render(self, chat: str, text: str, buttons: list) -> str:
                sent.append((text, buttons))
                return "team-message"

        asyncio.run(
            actions.deliver(
                db,
                p,
                incoming,
                "12345",
                actions.Reply(session.id, s.TurnResponse(messages=[card])),
                FakePlatform(),
            )
        )
        row = db.exec(
            select(ImAction).where(
                ImAction.org_id == p.org_id,
                ImAction.action["action"].astext == "confirm_profile_edit",
            )
        ).one()
        assert sent[0][1][0][0] == "确认修改"
        callback = button(incoming, row)
        assert isinstance(actions.callback(db, p, callback, "12345"), actions.Reply)
        assert isinstance(actions.callback(db, p, callback, "12345"), actions.Reply)
    else:
        assert (
            invoke(db, client, p, session, card.actions[0].model_dump(mode="json"))
            == 200
        )
    db.expire_all()
    assert edit_body(db, subject)["base_revision"] == args["base_revision"] + 1
    profile = tools.call(
        db, p, session, [], "get_member_profile", {"employee_id": str(subject.id)}
    )
    claim = next(
        i["claim"] for i in profile["items"] if i["capability"]["key"] == "backend_api"
    )
    assert (
        claim["assessment_status"] == "confirmed"
        and claim["statement"] == "合成的直接修改"
    )
    item = db.exec(
        select(InboxItem).where(
            InboxItem.org_id == p.org_id,
            InboxItem.kind == "profile_edited",
            InboxItem.recipient_employee_id == subject.id,
        )
    ).one()
    notice = db.exec(
        select(ImNotification).where(
            ImNotification.org_id == p.org_id,
            ImNotification.inbox_item_id == item.id,
        )
    ).one()
    sent_notices = []

    class NoticePlatform:
        async def send_text(self, chat: str, text: str) -> str:
            sent_notices.append(text)
            return "notice"

    asyncio.run(
        notifications.send_pending(
            engine, {(p.org_id, "feishu"): ("synthetic", NoticePlatform())}
        )
    )
    db.refresh(notice)
    assert notice.status == "sent" and item.message in sent_notices[0]
    assert (
        invoke(db, client, p, session, card.actions[0].model_dump(mode="json")) == 409
    )


def test_team_list_pagination(demo: tuple, db: Session) -> None:
    subject, p, session, _, _ = prepared(db, demo, "web")
    p = replace(p, is_org_admin=True)
    department = db.get(Department, subject.department_id)
    assert department is not None
    rows = [
        Employee(
            org_id=p.org_id,
            department_id=department.id,
            display_name=f"合成分页成员 {index}",
        )
        for index in range(101)
    ]
    db.add_all(
        [
            *rows,
            Employee(
                org_id=p.org_id,
                department_id=department.id,
                display_name="合成非匹配成员",
            ),
            Employee(
                org_id=p.org_id,
                department_id=department.parent_department_id,
                display_name="合成分页成员 同管辖其他部门",
            ),
            Employee(
                org_id=p.org_id,
                department_id=demo[1]["E04"].department_id,
                display_name="合成分页成员 非管辖",
            ),
            Employee(
                org_id=p.org_id,
                department_id=department.id,
                display_name="合成分页成员 离职",
                employment_status=EmploymentStatus.INACTIVE,
            ),
        ]
    )
    db.flush()

    filters = {"q": "合成分页成员", "department_id": str(department.id)}
    first = tools.call(db, p, session, [], "list_team_members", filters)
    assert first == {
        "data": first["data"],
        "total": 101,
        "offset": 0,
        "limit": 100,
        "has_more": True,
        "truncated": True,
        "next_offset": 100,
    }
    last = tools.call(
        db,
        p,
        session,
        [],
        "list_team_members",
        {**filters, "offset": first["next_offset"]},
    )
    assert last == {
        "data": last["data"],
        "total": 101,
        "offset": 100,
        "limit": 100,
        "has_more": False,
        "truncated": False,
        "next_offset": None,
    }
    expected_ids = sorted(str(row.id) for row in rows)
    assert [row["employee_id"] for row in first["data"]] == expected_ids[:100]
    assert [row["employee_id"] for row in last["data"]] == expected_ids[100:]

    beyond_end = 10**20
    empty = tools.call(
        db, p, session, [], "list_team_members", {**filters, "offset": beyond_end}
    )
    assert empty == {**last, "data": [], "offset": beyond_end}

    small_page = tools.call(
        db, p, session, [], "list_team_members", {"q": filters["q"], "limit": 1}
    )
    assert small_page == {
        "data": small_page["data"],
        "total": 102,
        "offset": 0,
        "limit": 1,
        "has_more": True,
        "truncated": True,
        "next_offset": 1,
    }
    assert len(small_page["data"]) == 1


@pytest.mark.parametrize("channel", ["web", "feishu"])
@pytest.mark.parametrize(
    "invalid", ["outside", "admin_outside", "self", "tenant", "missing", "employee"]
)
def test_team_scope(demo: tuple, db: Session, channel: str, invalid: str) -> None:
    subject, p, session, card, args = prepared(db, demo, channel)
    if invalid == "self":
        args["employee_id"] = str(p.employee_id)
    elif invalid in ("outside", "admin_outside"):
        args["employee_id"] = str(demo[1]["E04"].id)
        p = replace(p, is_org_admin=invalid == "admin_outside")
    elif invalid == "tenant":
        p = replace(p, org_id=uuid4())
    elif invalid == "missing":
        args["employee_id"] = str(uuid4())
    else:
        p = actor(db, subject.org_id, "employee.platform@demo.example.com")
    for name, body in [
        ("get_member_profile", {"employee_id": args["employee_id"]}),
        ("prepare_profile_edit", args),
    ]:
        if invalid == "employee":
            assert tools.call(db, p, session, [], name, body) == {
                "error": "不允许调用此工具"
            }
        elif invalid == "self" and name == "get_member_profile":
            assert tools.call(db, p, session, [], name, body)
        else:
            cards = []
            assert tools.call(db, p, session, cards, name, body) == {
                "error": "不能直接修改自己的画像，请在画像页提交修改"
                if invalid == "self"
                else "找不到该员工"
            }
            assert not cards
    names = {d.name for d in tools.definitions(p)}
    assert ("prepare_profile_edit" in names) == bool(p.managed_department_ids)
    if invalid == "employee":
        assert tools.call(db, p, session, [], "list_team_members", {}) == {
            "error": "不允许调用此工具"
        }
    if invalid == "admin_outside":
        members = tools.call(db, p, session, [], "list_team_members", {})
        assert args["employee_id"] not in [r["employee_id"] for r in members["data"]]
    if invalid == "tenant":
        members = tools.call(db, p, session, [], "list_team_members", {})
        assert members["data"] == []
        assert members["total"] == 0


@pytest.mark.parametrize("channel", ["web", "feishu"])
@pytest.mark.parametrize(
    "invalid",
    [
        "unseen",
        "card_id",
        "tamper",
        "stale",
        "revoked",
        "tenant",
        "outside",
        "admin_outside",
        "self",
        "employee",
    ],
)
def test_team_action_guards(
    demo: tuple, db: Session, client: TestClient, channel: str, invalid: str
) -> None:
    subject, p, session, card, args = prepared(db, demo, channel)
    expected = 409
    if invalid in ("outside", "admin_outside"):
        card.employee_id = demo[1]["E04"].id
        expected = 404
        if invalid == "admin_outside":
            membership = db.exec(
                select(OrgMembership).where(
                    OrgMembership.org_id == p.org_id,
                    OrgMembership.user_id == p.user_id,
                )
            ).one()
            db.add(
                RoleGrant(
                    org_id=p.org_id, membership_id=membership.id, role=Role.ORG_ADMIN
                )
            )
            p = replace(p, is_org_admin=True)
    elif invalid == "self":
        card.employee_id = p.employee_id
        expected = 403
    elif invalid == "employee":
        p = actor(db, subject.org_id, "employee.platform@demo.example.com")
        session = store.create_session(db, p, channel, "100", "12345")
        expected = 404
    if invalid != "unseen":
        core._save(db, session, [card])
    action = card.actions[0].model_dump(mode="json")
    if invalid == "card_id":
        action["card_id"] = str(uuid4())
    elif invalid == "tamper":
        action["items"] = [{"statement": "篡改"}]
        expected = 422
    elif invalid == "stale":
        direct.direct_edit(p, db, subject.id, card.edit, via="web", client_name="other")
    elif invalid == "revoked":
        subject.department_id = demo[1]["E04"].department_id
        db.add(subject)
        expected = 404
    elif invalid == "tenant":
        p = replace(p, org_id=uuid4())
        expected = 404
    db.commit()
    assert invoke(db, client, p, session, action) == expected
    db.expire_all()
    assert edit_body(db, subject)["base_revision"] == args["base_revision"] + (
        invalid == "stale"
    )


@pytest.mark.parametrize("channel", ["web", "feishu"])
def test_text_and_model_cannot_publish(
    demo: tuple, db: Session, channel: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    subject, p, session, card, args = prepared(db, demo, channel)
    enable(db, p.org_id)

    def model(*_args: object, **kwargs: object) -> core.pi_client.TurnResult:
        assert kwargs["on_tool_call"]("confirm_profile_edit", args)["error"]
        kwargs["on_tool_call"]("prepare_profile_edit", args)
        return core.pi_client.TurnResult(
            text="已确认并修改", stop_reason="stop", model_calls=1, tool_calls=2
        )

    monkeypatch.setattr(core.pi_client, "run_turn", model)
    response = core.turn(db, p, session.id, "确认，立即修改")
    assert any(isinstance(c, s.ProfileEditCard) for c in response.messages)
    assert edit_body(db, subject)["base_revision"] == args["base_revision"]
    assert not db.exec(
        select(InboxItem).where(
            InboxItem.org_id == p.org_id,
            InboxItem.kind == "profile_edited",
        )
    ).all()


@pytest.mark.parametrize("channel", ["web", "feishu"])
def test_admin_manager_scope_rechecked_after_lock(
    demo: tuple,
    db: Session,
    client: TestClient,
    channel: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    subject, p, session, card, args = prepared(db, demo, channel)
    membership = db.exec(
        select(OrgMembership).where(
            OrgMembership.org_id == p.org_id,
            OrgMembership.user_id == p.user_id,
        )
    ).one()
    db.add(RoleGrant(org_id=p.org_id, membership_id=membership.id, role=Role.ORG_ADMIN))
    p = replace(p, is_org_admin=True)
    core._save(db, session, [card])
    db.commit()
    original_lock = direct._lock_organization
    outside_department = demo[1]["E04"].department_id

    def transfer(principal: Principal, session: Session) -> None:
        original_lock(principal, session)
        row = session.get(type(subject), subject.id)
        row.department_id = outside_department
        session.add(row)
        session.flush()

    monkeypatch.setattr(direct, "_lock_organization", transfer)
    assert (
        invoke(db, client, p, session, card.actions[0].model_dump(mode="json")) == 404
    )
    db.rollback()
    assert edit_body(db, subject)["base_revision"] == args["base_revision"]


def test_people_search_invalid_returns_tool_error(demo: tuple, db: Session) -> None:
    _, p, session, _, _ = prepared(db, demo, "web")
    cards = []
    assert tools.call(
        db,
        p,
        session,
        cards,
        "find_people",
        {"capability_key": "synthetic-missing-capability"},
    ) == {"error": "能力不在当前启用的词典中"}
    assert cards == []


@pytest.mark.parametrize("visibility_mode", ["open", "department_scoped"])
def test_open_visibility_bot_tools_and_web_consistency_nere4015(
    demo: tuple,
    db: Session,
    client: TestClient,
    visibility_mode: str,
) -> None:
    """NERE-4015 C4/C7 + multi-entry consistency across Web API and Bot tools."""
    from app.domains.bot import team_workload
    from app.domains.capability.search import export_published_claims
    from app.domains.capability.stats import read_stats
    from app.domains.capacity.models import CapacitySetting, VisibilityMode

    url, employees, auth = demo
    org_id = employees["E01"].org_id
    p = actor(db, org_id, "manager.platform@demo.example.com")
    other = employees["E05"]
    assert other.department_id not in p.managed_department_ids

    # Add an INACTIVE employee in other department to verify C7 exclusion across bot tools
    inactive = Employee(
        org_id=org_id,
        department_id=other.department_id,
        display_name="合成离职助手测试员",
        employment_status=EmploymentStatus.INACTIVE,
    )
    db.add(inactive)
    setting = db.exec(
        select(CapacitySetting).where(CapacitySetting.org_id == org_id)
    ).one_or_none()
    if setting is None:
        setting = CapacitySetting(
            org_id=org_id,
            enabled=True,
            visibility_mode=VisibilityMode(visibility_mode),
            updated_by_user_id=p.user_id,
        )
    else:
        setting.enabled = True
        setting.visibility_mode = VisibilityMode(visibility_mode)
    db.add(setting)
    db.commit()

    # Pick an existing published capability on cross-dept active employee for find_people
    other_profile = client.get(
        f"{url}/employees/{other.id}/profile", headers=auth["admin"]
    ).json()
    published_item = next(
        (
            item
            for item in other_profile["items"]
            if item["claim"] and item["status"] != "unknown"
        ),
        None,
    )
    if published_item is not None:
        cap_key = published_item["capability"]["key"]
    else:
        cap_key = client.get(f"{url}/capabilities", headers=auth["admin"]).json()[
            "data"
        ][0]["key"]
        direct_resp = client.post(
            f"{url}/employees/{other.id}/profile/direct-edits",
            headers=auth["admin"],
            json={
                "base_revision": other_profile["latest_published"]["revision"]
                if other_profile["latest_published"]
                else None,
                "items": [
                    {
                        "op": "add",
                        "capability_key": cap_key,
                        "statement": "合成跨部门能力",
                    }
                ],
            },
        )
        assert direct_resp.status_code in (200, 201), direct_resp.text

    session = store.create_session(db, p, "web")
    is_open = visibility_mode == "open"

    # 1. Multi-entry consistency: list_employees == list_workloads == list_team_members
    web_emps = {
        r["id"]
        for r in client.get(
            f"{url}/employees", params={"limit": 100}, headers=auth["manager"]
        ).json()["data"]
    }
    web_workloads = {
        r["employee_id"]
        for r in client.get(
            f"{url}/capacity/workloads", headers=auth["manager"]
        ).json()["data"]
    }
    bot_members_res = tools.call(
        db, p, session, [], "list_team_members", {"limit": 100}
    )
    assert isinstance(bot_members_res, dict) and "data" in bot_members_res
    bot_members = {r["employee_id"] for r in bot_members_res["data"]}
    assert web_emps == web_workloads == bot_members
    assert (str(other.id) in bot_members) is is_open
    assert str(inactive.id) not in bot_members

    # 2. find_people (Web vs Bot) including cross-dept department_id filter
    web_search = client.get(
        f"{url}/people-search",
        params={"capability_key": cap_key, "department_id": str(other.department_id)},
        headers=auth["manager"],
    )
    bot_search = tools.call(
        db,
        p,
        session,
        [],
        "find_people",
        {"capability_key": cap_key, "department_id": str(other.department_id)},
    )
    if is_open:
        assert web_search.status_code == 200
        assert isinstance(bot_search, dict) and "data" in bot_search
        web_search_ids = {r["employee_id"] for r in web_search.json()["data"]}
        bot_search_ids = {r["employee_id"] for r in bot_search["data"]}
        assert web_search_ids == bot_search_ids
        assert str(other.id) in bot_search_ids
        assert str(inactive.id) not in bot_search_ids
    else:
        assert web_search.status_code == 403
        assert isinstance(bot_search, dict) and "error" in bot_search

    # 3. get_member_profile & get_named_workload
    prof_res = tools.call(
        db, p, session, [], "get_member_profile", {"employee_id": str(other.id)}
    )
    wl_res = team_workload.read(
        db,
        p,
        team_workload.NamedWorkloadQuery(
            name=other.display_name, department_id=other.department_id
        ),
        None,
    )
    if is_open:
        assert isinstance(prof_res, dict) and prof_res.get("employee_id") == str(
            other.id
        )
        assert isinstance(wl_res, dict) and wl_res.get("employee_name") == (
            other.display_name
        )
    else:
        assert isinstance(prof_res, dict) and "error" in prof_res
        assert isinstance(wl_res, dict) and "error" in wl_res

    # Inactive employee always rejected by bot tools
    assert "error" in tools.call(
        db, p, session, [], "get_member_profile", {"employee_id": str(inactive.id)}
    )
    assert "error" in team_workload.read(
        db, p, team_workload.NamedWorkloadQuery(name=inactive.display_name), None
    )

    # 4. prepare_profile_edit MUST stay strictly blocked for cross-dept even in open mode
    cards: list[s.Message] = []
    edit_res = tools.call(
        db,
        p,
        session,
        cards,
        "prepare_profile_edit",
        {
            "employee_id": str(other.id),
            "base_revision": None,
            "items": [
                {
                    "op": "add",
                    "capability_key": cap_key,
                    "statement": "越权修改",
                }
            ],
        },
    )
    assert isinstance(edit_res, dict) and "error" in edit_res
    assert cards == []

    # 5. export_published_claims and read_stats remain strictly managed-department scoped
    exported = export_published_claims(db, p)
    assert other.employee_code not in {row.employee_code for row in exported}
    stats = read_stats(db, p)
    cap_stat = next(s for s in stats.data if s.capability_key == cap_key)
    managed_count = sum(
        1
        for row in exported
        if row.capability_key == cap_key and row.in_current_dictionary
    )
    assert cap_stat.employee_count == managed_count
