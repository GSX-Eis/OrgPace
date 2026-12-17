from dataclasses import replace
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.authz.deps import get_org_principal
from app.authz.principal import Principal
from app.domains.admin import overview
from app.domains.admin_assistant import core, store, tools
from app.domains.admin_assistant.models import (
    AdminAssistantMessage,
)
from app.domains.admin_assistant.schemas import AdminTurnInput
from app.domains.base import utc_now
from app.domains.bot import admission
from app.domains.bot import store as messages
from app.domains.bot.admission import BotBusy, BotRateLimited, begin_turn
from app.domains.bot.models import BotSetting
from app.domains.bot.presentation import DEADLINE_MESSAGE, LIMIT_EXCEEDED_MESSAGE
from app.domains.model.client import (
    ModelRateLimited,
    ModelServiceError,
    ModelUnavailable,
)
from app.domains.model.models import ModelSetting
from app.domains.model.pi_client import PiBusy, TurnResult
from app.domains.org.models import OrgMembership, Role, RoleGrant
from app.models import User
from app.worker.tasks import draft_initial
from tests.api.routes.test_employee_requests import principal_for
from tests.domains.test_bot_core import enable
from tests.utils.bot import final_response
from tests.utils.migrations import migrate


def admin(db: Session, org_id: UUID) -> Principal:
    user = db.exec(select(User).where(User.email == "admin@demo.example.com")).one()
    return get_org_principal(org_id, user, db)


def test_turn_and_private_sessions(
    demo: tuple, db: Session, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    base, people, auth = demo
    org_id = people["E02"].org_id
    p = admin(db, org_id)
    assert p.employee_id is None
    query = {"org_id": str(org_id)}
    endpoint = "/api/v1/admin-assistant"
    sid = client.post(
        endpoint + "/sessions", headers=auth["admin"], params=query
    ).json()["session_id"]
    url = f"{endpoint}/sessions/{sid}"
    body = {"text": "今天有什么要处理的", "page": "/admin"}
    for role in ("employee", "manager", "foreign"):
        assert (
            client.get(url + "/messages", headers=auth[role], params=query).status_code
            == 404
        )
        assert (
            client.post(
                url + "/turns", headers=auth[role], params=query, json=body
            ).status_code
            == 404
        )
    membership = db.exec(
        select(OrgMembership).where(
            OrgMembership.org_id == org_id,
            OrgMembership.employee_id == people["E01"].id,
        )
    ).one()
    db.add(
        RoleGrant(
            org_id=org_id,
            membership_id=membership.id,
            role=Role.ORG_ADMIN,
            granted_by_user_id=p.user_id,
        )
    )
    db.commit()
    assert (
        client.get(url + "/messages", headers=auth["manager"], params=query).status_code
        == 404
    )
    assert (
        client.post(
            url + "/turns", headers=auth["manager"], params=query, json=body
        ).status_code
        == 404
    )
    assert (
        client.get(
            url + "/messages", headers=auth["admin"], params={"org_id": str(uuid4())}
        ).status_code
        == 404
    )

    def unavailable(*_args: object, **_kwargs: object) -> TurnResult:
        pytest.fail("unconfigured model must not call Pi")

    monkeypatch.setattr(core.pi_client, "run_turn", unavailable)
    assert (
        client.get(
            endpoint + "/availability", headers=auth["admin"], params=query
        ).json()["available"]
        is False
    )
    assert (
        "配置模型"
        in final_response(
            client.post(url + "/turns", headers=auth["admin"], params=query, json=body)
        )["messages"][0]["text"]
    )
    enable(db, org_id)
    # Freeze overview time so any earlier worker heartbeat cannot tick a second between calls.
    now = utc_now()
    monkeypatch.setattr(overview, "utc_now", lambda: now)
    expected = client.get(base + "/admin/overview", headers=auth["admin"]).json()

    def reply(_config: object, **kwargs: object) -> TurnResult:
        assert body["page"] in kwargs["system_prompt"]
        assert [t.name for t in kwargs["tools"]] == [
            "read_attachment",
            "request_file",
            "request_secret_input",
            "get_today",
            "list_admin_functions",
            "admin_read",
            "propose_changes",
        ]
        assert kwargs["on_tool_call"]("get_today", {}) == {"data": expected}
        assert "error" in kwargs["on_tool_call"]("get_today", {"org_id": str(org_id)})
        assert "error" in kwargs["on_tool_call"]("write_settings", {})
        return TurnResult(
            text="请查看首页待办。", stop_reason="stop", model_calls=1, tool_calls=1
        )

    monkeypatch.setattr(core.pi_client, "run_turn", reply)
    for invalid in ({**body, "page": "/other"}, {**body, "org_id": str(uuid4())}):
        assert (
            client.post(
                url + "/turns", headers=auth["admin"], params=query, json=invalid
            ).status_code
            == 422
        )
    response = client.post(
        url + "/turns", headers=auth["admin"], params=query, json=body
    )
    assert response.status_code == 200
    assert final_response(response)["messages"][1] == {
        "type": "link",
        "title": "查看数据来源和同步",
        "page": "/admin/data-ai?tab=sources",
    }
    history = client.get(url + "/messages", headers=auth["admin"], params=query).json()
    assert history[0]["payload"] == body
    assert history[1]["payload"] == final_response(response)
    assert (
        body["text"]
        not in db.exec(
            select(AdminAssistantMessage.ciphertext).where(
                AdminAssistantMessage.session_id == UUID(sid)
            )
        ).first()
    )
    for wrong in (
        replace(p, user_id=uuid4()),
        replace(p, org_id=uuid4()),
        replace(p, is_org_admin=False),
    ):
        with pytest.raises(messages.BotSessionNotFound):
            store.get_session(db, wrong, UUID(sid))
    with pytest.raises(messages.BotSessionNotFound):
        store.create_session(db, replace(p, is_org_admin=False))


@pytest.mark.parametrize("days", [0, 7])
def test_retention_and_tenant_constraints(demo: tuple, db: Session, days: int) -> None:
    _, people, _ = demo
    p = admin(db, people["E02"].org_id)
    row = store.create_session(db, p)
    now = utc_now()
    db.add(BotSetting(org_id=p.org_id, retention_days=days))
    old = messages.append_message(db, row, "user", {"text": "过期内容"})
    old.created_at = now - timedelta(days=8)
    recent = messages.append_message(db, row, "assistant", {"text": "保留内容"})
    row.last_activity_at = now - timedelta(hours=3)
    db.add_all([old, row])
    db.commit()
    if not days:
        assert messages.messages_for(db, row) == []
        messages.append_message(db, row, "user", {"text": "新的内容"})
        db.commit()
        assert len(messages.messages_for(db, row)) == 1
        row.last_activity_at = now - timedelta(hours=3)
        db.add(row)
        db.commit()
    messages.cleanup_messages(db, now)
    remaining = db.exec(
        select(AdminAssistantMessage).where(AdminAssistantMessage.session_id == row.id)
    ).all()
    assert [m.id for m in remaining] == ([recent.id] if days else [])
    assert len(messages.messages_for(db, row)) == (1 if days else 0)
    db.add(
        AdminAssistantMessage(
            org_id=uuid4(), session_id=row.id, role="user", ciphertext="synthetic"
        )
    )
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    db.delete(row)
    db.commit()
    assert (
        db.exec(
            select(AdminAssistantMessage).where(
                AdminAssistantMessage.session_id == row.id
            )
        ).all()
        == []
    )


@pytest.mark.parametrize("admin_first", [True, False])
def test_shared_admission(demo: tuple, db: Session, admin_first: bool) -> None:
    _, people, _ = demo
    p = admin(db, people["E02"].org_id)
    employee = principal_for(db, p.org_id)
    a = store.create_session(db, p)
    b = messages.create_session(db, employee)
    c = (
        store.create_session(db, p)
        if admin_first
        else messages.create_session(db, employee)
    )
    first, second = ((p, a), (employee, b)) if admin_first else ((employee, b), (p, a))
    with begin_turn(db, *first, "第一轮"):
        with begin_turn(db, *second, "第二轮"):
            with pytest.raises(BotBusy):
                with begin_turn(db, first[0], c, "名额已满"):
                    pytest.fail("shared limit bypassed")
    db.refresh(a)
    db.refresh(b)
    assert a.lease_until is b.lease_until is None
    with begin_turn(db, p, a, "已恢复"):
        with pytest.raises(BotBusy):
            with begin_turn(db, p, a, "重复轮次"):
                pytest.fail("session lease bypassed")


def test_admin_hourly_limit_and_availability(demo: tuple, db: Session) -> None:
    _, people, _ = demo
    p = admin(db, people["E02"].org_id)
    a, b = store.create_session(db, p), store.create_session(db, p)
    for _ in range(admission.HOURLY_TURNS):
        messages.append_message(db, a, "user", {"text": "合成输入"})
    db.commit()
    with pytest.raises(BotRateLimited):
        with begin_turn(db, p, b, "超限"):
            pytest.fail("hourly limit bypassed")
    enable(db, p.org_id)
    setting = db.get(ModelSetting, p.org_id)
    setting.enabled = False
    db.add(setting)
    db.commit()
    assert "尚未启用" in core.availability(db, p).reason
    setting.enabled = True
    setting.paused_until = utc_now() + timedelta(minutes=5)
    db.add(setting)
    db.commit()
    assert "额度" in core.availability(db, p).reason


@pytest.mark.parametrize(
    "error,expected",
    [
        (ModelUnavailable(), "模型暂时不可用"),
        (admission.BotDraftingPriority(), "正在起草画像"),
        (PiBusy(), "系统正忙"),
        (ModelRateLimited(None), "暂时无法对话"),
        (ModelServiceError("model_not_found"), "这个模型不可用，请换一个模型"),
        (ModelServiceError("upstream_rejected"), "模型服务拒绝了请求，请检查模型设置"),
        (ModelServiceError("upstream_unavailable"), "模型服务暂时不可用，请稍后重试"),
        (None, "模型暂时不可用"),
    ],
)
def test_failed_turn_releases_lease(
    demo: tuple,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception | None,
    expected: str,
) -> None:
    _, people, _ = demo
    p = admin(db, people["E02"].org_id)
    enable(db, p.org_id)
    row = store.create_session(db, p)

    def fail(*_args: object, **_kwargs: object) -> TurnResult:
        if error:
            raise error
        return TurnResult(
            text="未完成", stop_reason="length", model_calls=1, tool_calls=0
        )

    monkeypatch.setattr(core.pi_client, "run_turn", fail)
    response = core.turn(
        db,
        p,
        row.id,
        AdminTurnInput(text="查看员工", page="/employees/$employeeId"),
    )
    assert (
        response.messages[0].type == "text"
        and "未完成" not in response.messages[0].text
    )
    assert expected in response.messages[0].text
    assert response.messages[1].type == "link"
    assert response.messages[1].page == "/employees"
    db.refresh(row)
    assert row.lease_until is None
    assert len(messages.messages_for(db, row)) == 2


@pytest.mark.parametrize("code", ["deadline", "limit_exceeded", "upstream_unavailable"])
def test_model_failure_logs_only_metadata(
    demo: tuple,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    code: str,
) -> None:
    _, people, _ = demo
    p = admin(db, people["E02"].org_id)
    enable(db, p.org_id)
    row = store.create_session(db, p)

    def fail(*_args: object, **_kwargs: object) -> None:
        core.pi_client._error({"code": code, "text": "synthetic-reply-secret"})

    monkeypatch.setattr(core.pi_client, "run_turn", fail)
    response = core.turn(
        db, p, row.id, AdminTurnInput(text="synthetic-input-secret", page="/admin")
    )
    assert response.messages[0].type == "text"
    assert response.messages[0].text == (
        DEADLINE_MESSAGE
        if code == "deadline"
        else LIMIT_EXCEEDED_MESSAGE
        if code == "limit_exceeded"
        else "模型服务暂时不可用，请稍后重试"
    )
    records = [r for r in caplog.records if r.name == core.__name__]
    assert len(records) == 1
    record = records[0]
    assert record.levelname == "WARNING"
    assert record.msg == "session_id=%s code=%s elapsed_ms=%d"
    assert record.args[0:2] == (row.id, code)
    assert record.args[2] >= 0
    assert record.exc_info is None
    assert "synthetic-input-secret" not in record.getMessage()
    assert "synthetic-reply-secret" not in record.getMessage()
    assert "synthetic-api-key" not in record.getMessage()


def test_migration_roundtrip(migration_engine: Engine) -> None:
    migrate(migration_engine, "downgrade", "b129001bc001")
    assert "admin_assistant_session" not in inspect(migration_engine).get_table_names()
    migrate(migration_engine, "upgrade", "head")
    assert (
        len(inspect(migration_engine).get_foreign_keys("admin_assistant_session")) == 2
    )
    assert (
        len(inspect(migration_engine).get_foreign_keys("admin_assistant_message")) == 2
    )


@pytest.mark.parametrize(
    "function", ["get_progress", "list_accounts", "update_update_settings", "missing"]
)
def test_registry_wired_to_turn(
    demo: tuple, db: Session, monkeypatch: pytest.MonkeyPatch, function: str
) -> None:
    _, people, _ = demo
    p = admin(db, people["E02"].org_id)
    enable(db, p.org_id)
    row = store.create_session(db, p)

    def reply(_config: object, **kwargs: object) -> TurnResult:
        assert "list_accounts" in kwargs["system_prompt"]
        callback = kwargs["on_tool_call"]
        assert callback("list_admin_functions", {"area": "people"})["data"]
        data = callback("admin_read", {"function": function, "args": {}})
        assert set(data) == {"data"}
        if function in {"missing", "update_update_settings"}:
            assert "只读" in data["data"]["error"]
        return TurnResult(
            text="查询完成", stop_reason="stop", model_calls=1, tool_calls=2
        )

    monkeypatch.setattr(core.pi_client, "run_turn", reply)
    response = core.turn(
        db, p, row.id, AdminTurnInput(text="同步怎么样了", page="/admin")
    )
    cards = response.messages[1:]
    if function in {"get_progress", "list_accounts"}:
        assert cards[0].type == "link"
        assert cards[0].page == (
            "/admin/data-ai?tab=sources" if function == "get_progress" else "/employees"
        )
        assert cards[1].type == "table" and len(cards[1].rows) <= 20
    else:
        assert cards == []


def test_failed_proposal_links_to_manual_topic(
    demo: tuple, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = admin(db, demo[1]["E02"].org_id)
    enable(db, p.org_id)
    row = store.create_session(db, p)

    def fail(_config: object, **kwargs: object) -> TurnResult:
        kwargs["on_tool_call"](
            "propose_changes",
            {
                "items": [
                    {
                        "function": "update_update_settings",
                        "args": {"reminder_schedule": "yearly"},
                    }
                ]
            },
        )
        raise ModelUnavailable()

    monkeypatch.setattr(core.pi_client, "run_turn", fail)
    response = core.turn(
        db, p, row.id, AdminTurnInput(text="修改提醒周期", page="/admin")
    )
    assert response.messages[1].type == "link"
    assert response.messages[1].page == "/admin/rules?tab=reminders"


@pytest.mark.parametrize(
    "kind,status,available",
    [
        ("cloud_api", "doing", True),
        ("chatgpt_subscription", "doing", False),
        ("cloud_api", "todo", False),
    ],
)
def test_drafting_unavailable(
    demo: tuple,
    db: Session,
    client: TestClient,
    kind: str,
    status: str,
    available: bool,
) -> None:
    _, people, auth = demo
    p = admin(db, people["E02"].org_id)
    enable(db, p.org_id)
    setting = db.get(ModelSetting, p.org_id)
    setting.kind = kind
    db.add(setting)
    job_id = draft_initial.configure(
        connection=db.connection().connection.driver_connection
    ).defer(org_id=str(p.org_id))
    db.execute(
        text("UPDATE procrastinate_jobs SET status=:status WHERE id=:id"),
        {"status": status, "id": job_id},
    )
    db.commit()
    try:
        result = client.get(
            "/api/v1/admin-assistant/availability",
            params={"org_id": str(p.org_id)},
            headers=auth["admin"],
        ).json()
        assert result["available"] is available
        if not available:
            assert "正在起草画像" in result["reason"]
            row = store.create_session(db, p)
            response = core.turn(
                db,
                p,
                row.id,
                AdminTurnInput(text="你好", page="/admin/data-ai?tab=sources"),
            )
            assert response.messages[1].type == "link"
            assert response.messages[1].page == "/admin/data-ai?tab=sources"
    finally:
        db.rollback()
        db.execute(text("DELETE FROM procrastinate_jobs WHERE id=:id"), {"id": job_id})
        db.commit()


def test_historical_page_links_redirect_without_rewriting_messages() -> None:
    from typing import get_args

    from app.domains.admin_assistant.schemas import AdminPage

    targets = {
        "accounts": "/employees",
        "roster": "/admin/assistant",
        "roles": "/employees?filter=roles",
        "identities": "/employees?filter=identities",
        "appeals": "/employees?filter=appeals",
    }
    for page in get_args(AdminPage):
        if "people" not in page:
            continue
        body = AdminTurnInput(text="恢复历史消息", page=page)
        link = core._fallback("暂时不可用", body.page).messages[1]
        assert link.type == "link"
        assert link.page == targets.get(page.partition("?tab=")[2], "/employees")
        assert body.page == page


@pytest.mark.parametrize(
    "name,args,status,expected",
    [
        ("request_file", {"kind": "roster"}, 404, "会话不存在"),
        (
            "request_secret_input",
            {"function": "missing", "field": "missing"},
            404,
            "请先起草改动，并选择允许安全输入的字段",
        ),
        (
            "admin_read",
            {"function": "get_progress", "args": {}},
            403,
            "需要企业管理员权限",
        ),
        ("admin_read", {"function": "get_progress", "args": {}}, 404, "找不到该记录"),
        (
            "admin_read",
            {"function": "get_progress", "args": {}},
            500,
            "查询失败，请在对应页面检查设置",
        ),
    ],
)
def test_tool_http_errors_are_action_specific(
    demo: tuple,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    args: dict,
    status: int,
    expected: str,
) -> None:
    p = admin(db, demo[1]["E02"].org_id)
    session_id = uuid4()

    async def fail(*_args: object) -> None:
        raise HTTPException(status, "synthetic private detail")

    monkeypatch.setattr(tools.registry, "admin_read", fail)
    cards = []
    assert tools.call(db, p, cards, name, args, session_id=session_id) == {
        "data": {"error": expected}
    }
    assert not cards


@pytest.mark.parametrize(
    "read_fn,expected_types",
    [
        ("get_capability_dictionary", []),
        ("get_model_setting", ["link"]),
        ("list_accounts", ["link", "table"]),
        ("list_capability_templates", ["link", "table"]),
    ],
)
def test_admin_read_only_emits_link_card_when_table_or_model_page_needed(
    demo: tuple,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    read_fn: str,
    expected_types: list[str],
) -> None:
    p = admin(db, demo[1]["E02"].org_id)
    enable(db, p.org_id)
    row = store.create_session(db, p)

    def reply(_config: object, **kwargs: object) -> TurnResult:
        res = kwargs["on_tool_call"]("admin_read", {"function": read_fn, "args": {}})
        assert "error" not in res["data"]
        return TurnResult(
            text="已查看", stop_reason="stop", model_calls=1, tool_calls=1
        )

    monkeypatch.setattr(core.pi_client, "run_turn", reply)
    response = core.turn(db, p, row.id, AdminTurnInput(text="查看", page="/admin"))
    assert [m.type for m in response.messages] == ["text", *expected_types]


@pytest.mark.parametrize(
    "draft_fn",
    [
        "draft_dictionary_from_material",
        "apply_capability_template",
        "update_capability_dictionary",
    ],
)
def test_dictionary_change_set_suppresses_prior_link_and_table_cards(
    demo: tuple,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    draft_fn: str,
) -> None:
    from app.domains.capability.service import read_editor

    p = admin(db, demo[1]["E02"].org_id)
    enable(db, p.org_id)
    row = store.create_session(db, p)
    editor = read_editor(db, p)
    definitions = [d.model_dump(mode="json") for d in editor.definitions]
    definitions[0]["name"] = "合成调整能力"
    draft_args = (
        {
            "materials": [{"attachment_id": None, "label": "能力说明"}],
            "mode": "merge",
            "capabilities": [
                {
                    "key": "sys_design",
                    "name": "系统设计",
                    "category": "工程",
                    "description": "负责核心系统架构",
                    "levels": [
                        {
                            "key": "basic",
                            "label": "基础",
                            "description": "独立完成模块设计",
                        }
                    ],
                }
            ],
        }
        if draft_fn == "draft_dictionary_from_material"
        else {"template_id": "tech-rnd"}
        if draft_fn == "apply_capability_template"
        else {"definitions": definitions, "expected_version": editor.expected_version}
    )

    def reply(_config: object, **kwargs: object) -> TurnResult:
        cb = kwargs["on_tool_call"]
        cb("admin_read", {"function": "get_capability_dictionary", "args": {}})
        cb("admin_read", {"function": "list_capability_templates", "args": {}})
        cb("admin_read", {"function": "get_model_setting", "args": {}})
        cb("propose_changes", {"items": [{"function": draft_fn, "args": draft_args}]})
        return TurnResult(
            text="已为你起草能力词典确认卡。",
            stop_reason="stop",
            model_calls=1,
            tool_calls=4,
        )

    monkeypatch.setattr(core.pi_client, "run_turn", reply)
    response = core.turn(
        db,
        p,
        row.id,
        AdminTurnInput(text="起草词典", page="/admin/rules?tab=dictionary"),
    )
    assert [m.type for m in response.messages] == ["text", "admin_change_set"]
    assert response.messages[1].change_set.items[0].function == draft_fn
